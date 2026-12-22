"""
Telling Jellyfin to scan a library when files have arrived in it.

The library paths below are the shape that matters: Jellyfin in a container
sees `/data/tvshows` where DragonCP writes `/srv/library/tv_shows`.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.connectors import transport
from services.connectors.adapters.jellyfin import JellyfinConnector
from services.jellyfin import refresh as refresh_module
from services.jellyfin.refresh import (MAX_WAIT_SECONDS, QUIET_SECONDS, LibraryRefresher,
                                       match_library)
from services.sync_engine import stages as S
from services.sync_engine.engine import SyncRequest
from tests.test_sync_engine import EngineTestCase, SETTLE_SECONDS

MOVIES = '/srv/library/movies'
SERIES = '/srv/library/tv_shows'
ANIME = '/srv/library/anime'
ROOTS = [MOVIES, SERIES, ANIME]

LIBRARIES = [
    {'id': 'lib-movies', 'name': 'Films', 'kind': 'movies', 'folders': ['/data/movies']},
    {'id': 'lib-anime', 'name': 'Anime', 'kind': 'tvshows', 'folders': ['/data/anime']},
    {'id': 'lib-series', 'name': 'Shows', 'kind': 'tvshows', 'folders': ['/data/tvshows']},
]


class FakeJellyfin:
    """The adapter, as much of it as the refresher uses."""

    def __init__(self, libraries=None, on=True):
        self.listing = (True, list(LIBRARIES if libraries is None else libraries), '')
        self.on = on
        self.listed = 0
        self.scanned = []
        self.scan_answer = (True, '')

    def refresh_after_sync(self):
        return self.on

    def libraries(self):
        self.listed += 1
        return self.listing

    def refresh_library(self, library_id):
        self.scanned.append(library_id)
        return self.scan_answer


class Timer:
    def __init__(self, delay, function, args):
        self.delay, self.function, self.args = delay, function, args
        self.cancelled = False
        self.done = False
        self.daemon = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.done = True
        self.function(*self.args)


class Timers:
    """Stands in for threading.Timer: nothing fires until the test says so."""

    def __init__(self):
        self.made = []

    def __call__(self, delay, function, args=()):
        self.made.append(Timer(delay, function, args))
        return self.made[-1]

    @property
    def live(self):
        return [t for t in self.made if not t.cancelled and not t.done]


class RefresherCase(unittest.TestCase):
    def setUp(self):
        self.jellyfin = FakeJellyfin()
        self.connected = True
        self.test_mode = False
        self.now = 1000.0
        self.timers = Timers()
        self.refresher = LibraryRefresher(
            lambda: self.jellyfin if self.connected else None, lambda: ROOTS,
            test_mode=lambda: self.test_mode, clock=lambda: self.now, timer=self.timers)

    def fire(self):
        """Let every waiting timer go off."""
        for timer in self.timers.live:
            timer.fire()

    def season(self, show='Example Show', season='Season 01'):
        return os.path.join(SERIES, show, season)


class MatchingTests(unittest.TestCase):
    def test_a_folder_with_the_same_path_is_the_library(self):
        libraries = [{'id': 'a', 'name': 'Films', 'folders': [MOVIES]},
                     {'id': 'b', 'name': 'Other', 'folders': ['/data/movies']}]
        library, why = match_library(MOVIES, libraries)
        self.assertEqual((library['id'], why), ('a', ''))

    def test_a_container_path_is_matched_by_its_last_folder_name(self):
        library, _ = match_library(MOVIES, LIBRARIES)
        self.assertEqual(library['name'], 'Films')

    def test_case_and_punctuation_in_the_folder_name_are_set_aside(self):
        library, _ = match_library(SERIES, LIBRARIES)
        self.assertEqual(library['name'], 'Shows', '"tv_shows" is "tvshows"')
        library, _ = match_library('/srv/library/TV Shows/', LIBRARIES)
        self.assertEqual(library['name'], 'Shows')

    def test_the_kind_of_library_is_never_used_to_guess(self):
        # Series and Anime are both "tvshows" to Jellyfin.
        library, why = match_library('/srv/library/cartoons', LIBRARIES)
        self.assertIsNone(library)
        self.assertIn('no Jellyfin library has a folder named like "cartoons"', why)

    def test_two_libraries_on_one_folder_name_are_not_guessed_between(self):
        libraries = LIBRARIES + [{'id': 'x', 'name': 'Kids', 'folders': ['/kids/anime']}]
        library, why = match_library(ANIME, libraries)
        self.assertIsNone(library)
        self.assertIn('more than one', why)
        self.assertIn('"Anime"', why)
        self.assertIn('"Kids"', why)

    def test_a_library_with_several_folders_matches_on_any_of_them(self):
        libraries = [{'id': 'a', 'name': 'Everything',
                      'folders': ['/data/old', '/data/anime']}]
        library, _ = match_library(ANIME, libraries)
        self.assertEqual(library['id'], 'a')


class RequestTests(RefresherCase):
    def test_a_sync_into_a_season_scans_the_series_library(self):
        answer = self.refresher.request(self.season())
        self.assertTrue(answer.asked)
        self.assertEqual(answer.library, 'Shows')
        self.assertIn('"Shows"', answer.message)
        self.assertEqual(self.jellyfin.scanned, [], 'not yet: it waits for the rest')
        self.fire()
        self.assertEqual(self.jellyfin.scanned, ['lib-series'])

    def test_a_single_file_scans_the_library_it_is_in(self):
        self.refresher.request(os.path.join(MOVIES, 'Example Film (2024)', 'Example Film.mkv'))
        self.fire()
        self.assertEqual(self.jellyfin.scanned, ['lib-movies'])

    def test_whoever_asked_is_told_when_the_scan_was_taken(self):
        told = []
        self.refresher.request(self.season(), on_result=lambda ok, text: told.append((ok, text)))
        self.fire()
        self.assertEqual(told, [(True, 'Jellyfin is scanning "Shows" for new files.')])

    def test_nothing_is_asked_while_jellyfin_is_off(self):
        self.connected = False
        answer = self.refresher.request(self.season())
        self.assertFalse(answer.asked)
        self.assertIn('switched off or not set up', answer.message)
        self.assertEqual(self.timers.made, [])

    def test_nothing_is_asked_while_the_switch_is_off(self):
        self.jellyfin.on = False
        answer = self.refresher.request(self.season())
        self.assertFalse(answer.asked)
        self.assertIn('switched off', answer.message)
        self.assertEqual(self.jellyfin.listed, 0, 'Jellyfin is not even asked for its libraries')

    def test_a_folder_outside_the_libraries_asks_nothing(self):
        for path in ('/srv/elsewhere/Example Show', '/srv/library/moviesque/x', ''):
            answer = self.refresher.request(path)
            self.assertFalse(answer.asked, path)
            self.assertIn('not inside Movies, Series or Anime', answer.message)
        self.assertEqual(self.jellyfin.listed, 0)

    def test_a_library_jellyfin_does_not_have_asks_nothing_and_says_why(self):
        self.jellyfin.listing = (True, LIBRARIES[:2], '')
        answer = self.refresher.request(self.season())
        self.assertFalse(answer.asked)
        self.assertIn('no Jellyfin library has a folder named like "tv_shows"', answer.message)
        self.assertEqual(self.timers.made, [])

    def test_jellyfin_being_down_asks_nothing_and_says_so(self):
        self.jellyfin.listing = (False, [], 'Could not reach Jellyfin')
        answer = self.refresher.request(self.season())
        self.assertFalse(answer.asked)
        self.assertEqual(answer.message, 'Jellyfin was not told: Could not reach Jellyfin.')

    def test_test_mode_says_what_it_would_do_and_asks_nothing(self):
        self.test_mode = True
        answer = self.refresher.request(self.season())
        self.assertFalse(answer.asked)
        self.assertEqual(answer.message, 'Test mode: Jellyfin would be asked to scan "Shows".')
        self.assertEqual(self.timers.made, [])
        self.assertEqual(self.jellyfin.scanned, [])

    def test_a_scan_jellyfin_refuses_is_reported_not_raised(self):
        told = []
        self.jellyfin.scan_answer = (False, 'Jellyfin rejected the API key')
        self.refresher.request(self.season(), on_result=lambda ok, text: told.append((ok, text)))
        self.fire()
        self.assertEqual(told, [(False, 'Jellyfin did not start scanning "Shows": '
                                        'Jellyfin rejected the API key.')])

    def test_a_scan_that_blows_up_is_reported_not_raised(self):
        told = []
        self.jellyfin.refresh_library = MagicMock(side_effect=RuntimeError('boom'))
        self.refresher.request(self.season(), on_result=lambda ok, text: told.append(ok))
        self.fire()
        self.assertEqual(told, [False])

    def test_a_listener_that_fails_does_not_stop_the_others(self):
        told = []
        self.refresher.request(self.season(), on_result=MagicMock(side_effect=RuntimeError))
        self.refresher.request(self.season(), on_result=lambda ok, text: told.append(ok))
        self.fire()
        self.assertEqual(told, [True])

    def test_jellyfin_switched_off_before_the_scan_goes_out(self):
        told = []
        self.refresher.request(self.season(), on_result=lambda ok, text: told.append((ok, text)))
        self.connected = False
        self.fire()
        self.assertEqual(self.jellyfin.scanned, [])
        self.assertFalse(told[0][0])


class OneScanForManyTests(RefresherCase):
    def test_six_syncs_of_one_season_ask_for_one_scan(self):
        told = []
        for episode in range(6):
            self.now += 1
            self.refresher.request(self.season(), on_result=lambda ok, text: told.append(ok))
        self.assertEqual(len(self.timers.live), 1, 'each request restarts the same wait')
        self.fire()
        self.assertEqual(self.jellyfin.scanned, ['lib-series'])
        self.assertEqual(told, [True] * 6, 'every sync that asked is told')

    def test_the_wait_starts_over_with_each_request(self):
        self.refresher.request(self.season())
        self.assertEqual(self.timers.made[-1].delay, QUIET_SECONDS)
        self.now += 4
        self.refresher.request(self.season())
        self.assertTrue(self.timers.made[0].cancelled)
        self.assertEqual(self.timers.made[-1].delay, QUIET_SECONDS)

    def test_a_steady_stream_of_syncs_cannot_hold_the_scan_back_for_ever(self):
        self.refresher.request(self.season())
        self.now += MAX_WAIT_SECONDS - 3
        self.refresher.request(self.season())
        self.assertEqual(self.timers.made[-1].delay, 3)
        self.now += 10
        self.refresher.request(self.season())
        self.assertEqual(self.timers.made[-1].delay, 0, 'overdue: goes at once')

    def test_two_libraries_get_a_scan_each(self):
        self.refresher.request(self.season())
        self.refresher.request(os.path.join(ANIME, 'Example Anime', 'Season 01'))
        self.assertEqual(len(self.timers.live), 2)
        self.fire()
        self.assertEqual(sorted(self.jellyfin.scanned), ['lib-anime', 'lib-series'])

    def test_a_sync_after_the_scan_went_out_asks_for_another(self):
        self.refresher.request(self.season())
        self.fire()
        self.now += 30
        self.refresher.request(self.season())
        self.fire()
        self.assertEqual(self.jellyfin.scanned, ['lib-series', 'lib-series'])


class LibraryListTests(RefresherCase):
    def test_the_list_of_libraries_is_read_once_for_many_syncs(self):
        for _ in range(5):
            self.refresher.request(self.season())
        self.assertEqual(self.jellyfin.listed, 1)

    def test_it_is_read_again_after_ten_minutes(self):
        self.refresher.request(self.season())
        self.now += refresh_module.LIBRARIES_FRESH_SECONDS + 1
        self.refresher.request(self.season())
        self.assertEqual(self.jellyfin.listed, 2)

    def test_a_library_added_since_is_found_by_reading_again(self):
        self.jellyfin.listing = (True, LIBRARIES[:2], '')
        self.assertFalse(self.refresher.request(self.season()).asked)
        self.jellyfin.listing = (True, LIBRARIES, '')
        self.assertTrue(self.refresher.request(self.season()).asked)

    def test_a_failed_scan_forgets_the_list(self):
        # The library may have been made again under a new id.
        self.refresher.request(self.season())
        self.jellyfin.scan_answer = (False, 'Jellyfin no longer has that library')
        self.fire()
        self.refresher.request(self.season())
        self.assertEqual(self.jellyfin.listed, 2)

    def test_the_pairing_can_be_read_for_every_folder(self):
        self.jellyfin.listing = (True, LIBRARIES[:2], '')
        state = self.refresher.matches()
        self.assertTrue(state['connected'] and state['on'])
        self.assertEqual([(f['folder'], f['library']) for f in state['folders']],
                         [('movies', 'Films'), ('tv_shows', None), ('anime', 'Anime')])
        self.assertIn('tv_shows', state['folders'][1]['why_not'])

    def test_the_pairing_says_when_jellyfin_is_off(self):
        self.connected = False
        state = self.refresher.matches()
        self.assertFalse(state['connected'])
        self.assertEqual(state['folders'], [])


class AdapterTests(unittest.TestCase):
    def adapter(self, config=None):
        values = {'base_url': 'http://jellyfin.example:8096/'}
        values.update(config or {})
        return JellyfinConnector(config=values, secrets=lambda name: 'k' * 32)

    def answer(self, status=200, payload=None, error=None):
        return transport.TransportResult(ok=200 <= status < 300, status_code=status,
                                         parsed=payload, error=error)

    def test_the_switch_is_on_until_someone_turns_it_off(self):
        self.assertTrue(self.adapter().refresh_after_sync())
        self.assertTrue(self.adapter({'refresh_after_sync': 'true'}).refresh_after_sync())
        self.assertFalse(self.adapter({'refresh_after_sync': 'false'}).refresh_after_sync())
        field = next(f for f in JellyfinConnector.config_fields
                     if f.name == 'refresh_after_sync')
        self.assertEqual(field.as_dict()['default'], 'true', 'the form shows it on')

    def test_libraries_are_read_with_their_folders(self):
        payload = [
            {'Name': 'Shows', 'CollectionType': 'tvshows', 'ItemId': 'abc',
             'Locations': ['/data/tvshows']},
            {'Name': 'No id yet', 'Locations': ['/data/new']},
        ]
        with patch.object(transport, 'send', return_value=self.answer(payload=payload)) as send:
            ok, libraries, error = self.adapter().libraries()
        self.assertTrue(ok, error)
        self.assertEqual(libraries, [{'id': 'abc', 'name': 'Shows', 'kind': 'tvshows',
                                      'folders': ['/data/tvshows']}])
        method, url = send.call_args.args[:2]
        self.assertEqual((method, url),
                         ('GET', 'http://jellyfin.example:8096/Library/VirtualFolders'))

    def test_a_rejected_key_is_said_as_that(self):
        with patch.object(transport, 'send', return_value=self.answer(401)):
            self.assertEqual(self.adapter().libraries(),
                             (False, [], 'Jellyfin rejected the API key'))
        with patch.object(transport, 'send', return_value=self.answer(403)):
            self.assertEqual(self.adapter().refresh_library('abc'),
                             (False, 'Jellyfin rejected the API key'))

    def test_a_scan_is_one_post_that_replaces_nothing(self):
        with patch.object(transport, 'send', return_value=self.answer(204)) as send:
            self.assertEqual(self.adapter().refresh_library('abc'), (True, ''))
        method, url = send.call_args.args[:2]
        self.assertEqual(method, 'POST')
        self.assertTrue(url.startswith('http://jellyfin.example:8096/Items/abc/Refresh?'))
        self.assertIn('Recursive=true', url)
        self.assertIn('ReplaceAllMetadata=false', url)
        self.assertIn('ReplaceAllImages=false', url)
        self.assertEqual(send.call_args.kwargs['max_retries'], 0, 'asked once, never retried')
        self.assertIn('MediaBrowser Token=', send.call_args.kwargs['headers']['Authorization'])

    def test_a_library_that_is_gone_is_said_as_that(self):
        with patch.object(transport, 'send', return_value=self.answer(404)):
            self.assertEqual(self.adapter().refresh_library('abc'),
                             (False, 'Jellyfin no longer has that library'))


class NotASyncTests(unittest.TestCase):
    """`files_arrived`, for an upload or an edit: the same refresher, never an error."""

    def tearDown(self):
        refresh_module.configure(None)

    def test_with_no_refresher_nothing_happens(self):
        refresh_module.configure(None)
        self.assertIsNone(refresh_module.files_arrived('/srv/library/movies/x'))

    def test_it_asks_the_refresher_the_app_runs(self):
        recorder = Recorder()
        refresh_module.configure(recorder)
        answer = refresh_module.files_arrived('/srv/library/tv_shows/Example Show')
        self.assertTrue(answer.asked)
        self.assertEqual(recorder.asked, ['/srv/library/tv_shows/Example Show'])

    def test_trouble_is_swallowed(self):
        refresh_module.configure(Recorder(error=RuntimeError('boom')))
        self.assertIsNone(refresh_module.files_arrived('/srv/library/movies/x'))

    def test_switched_off_is_not_worth_telling_anyone(self):
        case = RefresherCase('setUp')
        case.setUp()
        case.jellyfin.on = False
        self.assertFalse(case.refresher.request(case.season()).wanted)
        case.connected = False
        self.assertFalse(case.refresher.request(case.season()).wanted)
        case.connected, case.jellyfin.on = True, True
        case.jellyfin.listing = (False, [], 'Could not reach Jellyfin')
        self.assertTrue(case.refresher.request(case.season()).wanted,
                        'wanted, and it did not happen: that is worth saying')


class Recorder:
    """Stands in for the refresher: notes what a sync asked for."""

    def __init__(self, answer=None, error=None):
        self.asked = []
        self.answer = answer or refresh_module.Answer(
            True, 'Jellyfin will be asked to scan "Shows" in a moment.', 'Shows')
        self.error = error
        self.listeners = []

    def request(self, local_path, on_result=None):
        if self.error:
            raise self.error
        self.asked.append(local_path)
        self.listeners.append(on_result)
        return self.answer


class AfterASyncTests(EngineTestCase):
    """The sync engine asks once a copy has completed, and says so on Finish."""

    def setUp(self):
        super().setUp()
        self.recorder = Recorder()
        self.engine.jellyfin_refresh = self.recorder

    def copying(self):
        run = self.sonarr(self.series_webhook('e1', 1))
        self.clock.advance(SETTLE_SECONDS)
        self.tick()
        return self.get_run(run.run_id)

    def finish_lines(self, run_id):
        return [e['message'] for e in self.store.events(run_id) if e['stage'] == S.FINISH]

    def test_a_completed_sync_asks_for_its_folder(self):
        run = self.copying()
        self.coordinator.finish(run['transfer_id'], 'completed')
        self.assertEqual(self.recorder.asked, [run['dest_path']])
        self.assertIn('Jellyfin will be asked to scan "Shows" in a moment.',
                      self.finish_lines(run['run_id']))

    def test_the_result_arrives_later_as_a_line_on_the_same_stage(self):
        run = self.copying()
        self.coordinator.finish(run['transfer_id'], 'completed')
        self.recorder.listeners[0](True, 'Jellyfin is scanning "Shows" for new files.')
        self.assertIn('Jellyfin is scanning "Shows" for new files.',
                      self.finish_lines(run['run_id']))
        self.assertEqual(self.get_run(run['run_id'])['state'], S.COMPLETED)

    def test_a_failed_or_cancelled_sync_asks_nothing(self):
        for status in ('failed', 'cancelled'):
            self.setUp()
            run = self.copying()
            self.coordinator.finish(run['transfer_id'], status)
            self.assertEqual(self.recorder.asked, [], status)

    def test_a_simulation_asks_nothing(self):
        result = self.engine.submit(SyncRequest(
            kind=S.SIMULATION, media_type='tvshows',
            source_path=os.path.join(self.tmp.name, 'sandbox', 'Season 01'),
            dest_path=os.path.join(self.tmp.name, 'sandbox-out', 'Season 01'),
            folder_name='sandbox', season_name='Season 01', is_simulation=True))
        run = self.get_run(result.run_id)
        self.coordinator.finish(run['transfer_id'], 'completed')
        self.assertEqual(self.get_run(result.run_id)['state'], S.COMPLETED)
        self.assertEqual(self.recorder.asked, [])

    def test_a_sync_with_nothing_to_copy_asks_nothing(self):
        self.coordinator.transfer_service.result.update(
            incoming_count=0, incoming_files=[], change_count=0, rsync_exit_code=0)
        run = self.copying()
        self.assertEqual(run['state'], S.COMPLETED)
        self.assertEqual(self.recorder.asked, [])

    def test_trouble_asking_never_touches_the_sync(self):
        self.recorder.error = RuntimeError('settings unreadable')
        run = self.copying()
        self.coordinator.finish(run['transfer_id'], 'completed')
        self.assertEqual(self.get_run(run['run_id'])['state'], S.COMPLETED)
        self.assertEqual(self.webhook('e1')['status'], 'completed')
        self.assertTrue(any('Jellyfin was not told' in line
                            for line in self.finish_lines(run['run_id'])))

    def test_a_decision_not_to_ask_is_still_a_line_on_the_stage(self):
        self.recorder.answer = refresh_module.Answer(
            False, 'Test mode: Jellyfin would be asked to scan "Shows".', 'Shows')
        run = self.copying()
        self.coordinator.finish(run['transfer_id'], 'completed')
        self.assertIn('Test mode: Jellyfin would be asked to scan "Shows".',
                      self.finish_lines(run['run_id']))

    def test_with_no_jellyfin_wired_in_a_sync_finishes_as_before(self):
        self.engine.jellyfin_refresh = None
        run = self.copying()
        self.coordinator.finish(run['transfer_id'], 'completed')
        self.assertEqual(self.get_run(run['run_id'])['state'], S.COMPLETED)



if __name__ == '__main__':
    unittest.main()
