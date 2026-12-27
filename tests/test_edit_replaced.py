#!/usr/bin/env python3
"""
A sync that replaces an edited file says so (2.4.5).

Edit tracks changes a file on the media server. When a newer file for that
episode arrives, the sync replaces the edited copy and keeps it in Backups.
Until 2.4.5 only the file's history showed it. Now:

- the history can be asked which edited files one transfer replaced;
- the sync's own "finished" message lists them, as a warning for a sync that
  started by itself, which is what makes it ping;
- an alert offers to re-apply the edit.
"""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from services.connectors import events as catalogue
from services.connectors import routing
from services.connectors.events import SUCCESS, WARNING
from services.media_files import replaced_edits
from services.sync_engine import stages as S
from services.sync_engine.engine import SETTLE_SECONDS, SyncRequest
from tests.test_media_files import ADMIN, EP1, EP1_NEW, EP2, _Base
from tests.test_sync_engine import REMOTE_TV, EngineTestCase

EDIT = 'Names tidied, 2 subtitle tracks removed'


def item(**over):
    base = {'media_type': 'tvshows', 'rel_path': EP1_NEW, 'name': os.path.basename(EP1_NEW),
            'old_name': os.path.basename(EP1), 'title_folder': 'Example Show (2020)',
            'folder': 'Example Show (2020)/Season 01', 'in_backups': True,
            'edited_at': '2026-11-15T10:00:00+00:00', 'edited_by': 'admin',
            'edit_summary': EDIT, 'edit_job_id': 'job1'}
    base.update(over)
    return base


class HistoryTests(_Base):
    """Which edited files a transfer replaced, read from the file history."""

    def edited(self, rel=EP1, job='job1'):
        path = self.put('tvshows', rel)
        file_id = self.service.arrived(path, actor=ADMIN)
        self.put('tvshows', rel, b'edited', when=time.time() + 5)
        self.service.edited(path, actor=ADMIN, edit_job_id=job, summary=EDIT,
                            recipe={'names': {'audio': 'clean'}})
        return path, file_id

    def test_an_upgrade_of_an_edited_file_is_found(self):
        path, _ = self.edited()
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        self.capture('t3', path)
        self.service.folder_synced(self.season(), transfer_id='t3',
                                   deleted=[os.path.basename(EP1)],
                                   captures=self.service._captures_of('t3'))
        found = self.service.edits_replaced_by('t3')
        self.assertEqual(len(found), 1)
        one = found[0]
        self.assertEqual(one['name'], os.path.basename(EP1_NEW))
        self.assertEqual(one['old_name'], os.path.basename(EP1))
        self.assertEqual(one['rel_path'], EP1_NEW)
        self.assertEqual(one['folder'], 'Example Show (2020)/Season 01')
        self.assertEqual(one['title_folder'], 'Example Show (2020)')
        self.assertEqual(one['media_type'], 'tvshows')
        self.assertEqual(one['edited_by'], 'admin')
        self.assertEqual(one['edit_summary'], EDIT)
        self.assertEqual(one['edit_job_id'], 'job1')
        self.assertTrue(one['in_backups'])
        self.assertTrue(one['edited_at'])

    def test_a_same_name_replacement_of_an_edited_file_is_found(self):
        self.edited()
        self.put('tvshows', EP1, b'a repaired download, longer', when=time.time() + 50)
        self.service.folder_synced(self.season(), transfer_id='t4')
        found = self.service.edits_replaced_by('t4')
        self.assertEqual([one['name'] for one in found], [os.path.basename(EP1)])
        self.assertEqual(found[0]['old_name'], os.path.basename(EP1))
        self.assertFalse(found[0]['in_backups'], 'no Backups copy was linked')

    def test_an_edit_that_was_undone_is_not_the_one_that_was_lost(self):
        path, _ = self.edited()
        for step, job in enumerate(('job2', 'undo2'), 1):
            self.put('tvshows', EP1, b'edited again' * step, when=time.time() + 10 * step)
            self.service.edited(path, actor=ADMIN, edit_job_id=job, summary='A second edit',
                                recipe={}, undone=job == 'undo2',
                                undo_of='job2' if job == 'undo2' else None)
        self.put('tvshows', EP1, b'a repaired download, longer', when=time.time() + 50)
        self.service.folder_synced(self.season(), transfer_id='t4')
        self.assertEqual([one['edit_job_id'] for one in self.service.edits_replaced_by('t4')],
                         ['job1'])

    def test_the_new_file_keeps_the_choices_of_the_edit_it_lost(self):
        """What Re-apply fills the window in with."""
        path, file_id = self.edited()
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        self.service.folder_synced(self.season(), transfer_id='t3',
                                   deleted=[os.path.basename(EP1)])
        row = self.store.get(file_id)
        self.assertEqual(row['rel_path'], EP1_NEW)
        self.assertIn('clean', row['last_recipe'])

    def test_an_upgrade_of_a_file_nobody_edited_is_not(self):
        path = self.put('tvshows', EP1)
        self.service.arrived(path, actor=ADMIN)
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        self.service.folder_synced(self.season(), transfer_id='t3',
                                   deleted=[os.path.basename(EP1)])
        self.assertEqual(self.service.edits_replaced_by('t3'), [])

    def test_an_edit_that_was_undone_is_not(self):
        path, _ = self.edited()
        self.put('tvshows', EP1, b'video', when=time.time() + 9)
        self.service.edited(path, actor=ADMIN, edit_job_id='job2', undone=True,
                            undo_of='job1')
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        self.service.folder_synced(self.season(), transfer_id='t3',
                                   deleted=[os.path.basename(EP1)])
        self.assertEqual(self.service.edits_replaced_by('t3'), [])

    def test_only_that_transfers_files_are_listed(self):
        path, _ = self.edited()
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        self.service.folder_synced(self.season(), transfer_id='t3',
                                   deleted=[os.path.basename(EP1)])
        self.put('tvshows', EP2)
        self.service.folder_synced(self.season(), transfer_id='t9')
        self.assertEqual(self.service.edits_replaced_by('t9'), [])
        self.assertEqual(self.service.edits_replaced_by(''), [])
        self.assertEqual(self.service.edits_replaced_by(None), [])

    def test_the_last_edit_is_the_one_named(self):
        path, _ = self.edited(job='job1')
        self.put('tvshows', EP1, b'edited twice', when=time.time() + 20)
        self.service.edited(path, actor=ADMIN, edit_job_id='job2',
                            summary='1 subtitle track removed')
        os.remove(path)
        self.put('tvshows', EP1_NEW, b'better video')
        self.service.folder_synced(self.season(), transfer_id='t3',
                                   deleted=[os.path.basename(EP1)])
        found = self.service.edits_replaced_by('t3')[0]
        self.assertEqual((found['edit_job_id'], found['edit_summary']),
                         ('job2', '1 subtitle track removed'))

    def test_a_history_that_cannot_be_read_is_nothing_to_report(self):
        with patch.object(self.store, 'edits_replaced', side_effect=RuntimeError('locked')):
            self.assertEqual(self.service.edits_replaced_by('t3'), [])


class WordingTests(unittest.TestCase):
    def test_one_file(self):
        self.assertEqual(replaced_edits.lines([item()]), [
            f"{os.path.basename(EP1_NEW)}: tracks edited 2026-11-15 by admin ({EDIT}).",
            'The edited copy is in Backups.',
            replaced_edits.HOW_TO_REAPPLY])

    def test_an_edit_with_nothing_known_about_it_still_names_the_file(self):
        bare = item(edited_at=None, edited_by=None, edit_summary=None)
        self.assertEqual(replaced_edits.describe(bare),
                         f"{os.path.basename(EP1_NEW)}: tracks edited.")

    def test_system_is_not_named_as_a_person(self):
        self.assertNotIn('by system', replaced_edits.describe(item(edited_by='system')))

    def test_many_files_are_cut_short_and_counted(self):
        many = [item(name=f"Example Show - S01E{n:02d}.mkv") for n in range(1, 9)]
        lines = replaced_edits.lines(many)
        self.assertEqual(len(lines), replaced_edits.LISTED + 3)
        self.assertEqual(lines[replaced_edits.LISTED], '… and 3 more')
        self.assertIn('The edited copies are in Backups.', lines)

    def test_backups_is_only_claimed_for_what_it_holds(self):
        lines = replaced_edits.lines([item(), item(in_backups=False)])
        self.assertIn('1 of the edited copies are in Backups.', lines)
        none = replaced_edits.lines([item(in_backups=False)])
        self.assertFalse(any('Backups' in line for line in none))

    def test_no_file_history_running_means_nothing_to_report(self):
        with patch('services.media_files.recorder', return_value=None):
            self.assertEqual(replaced_edits.for_transfer('t1'), [])

    def test_a_reader_that_breaks_means_nothing_to_report(self):
        class Broken:
            def edits_replaced_by(self, transfer_id):
                raise RuntimeError('boom')
        with patch('services.media_files.recorder', return_value=Broken()):
            self.assertEqual(replaced_edits.for_transfer('t1'), [])


class MessageTests(unittest.TestCase):
    """The sync's own "finished" message."""

    def announce(self, edits, status='completed', **kwargs):
        from services.notification_service import NotificationService

        class Transfers:
            def get(self, transfer_id):
                return {'parsed_title': 'Example Show', 'season_name': 'Season 01',
                        'dest_path': '/library/Example Show/Season 01',
                        'media_type': 'tvshows', 'transport': 'ssh',
                        'progress': 'stopped',
                        'logs': [os.path.basename(EP1_NEW)]}

        class Webhooks:
            def get_all(self):
                return []

        service = NotificationService(None, None, Transfers(), Webhooks(), Webhooks())
        sent = []
        with patch('services.notification_service.notify', side_effect=sent.append), \
                patch('services.notification_service.replaced_edits.for_transfer',
                      return_value=edits) as asked:
            service.send_discord_notification('t1', status, **kwargs)
        self.asked = asked
        self.assertEqual(len(sent), 1)
        return sent[0], {field.name: field.value for field in sent[0].fields}

    def test_an_automatic_sync_that_replaced_an_edit_is_a_warning(self):
        event, fields = self.announce([item()], sync_mode='AUTO', sync_source='SONARR')
        self.assertEqual(event.key, 'transfer.completed', 'one message, not a second one')
        self.assertEqual(event.severity, WARNING)
        self.assertIn('Edited copy replaced (1)', fields)
        self.assertIn(EDIT, fields['Edited copy replaced (1)'])
        self.assertIn('The edited copy is in Backups.', fields['Edited copy replaced (1)'])
        self.assertIn('Re-apply', fields['Edited copy replaced (1)'])
        self.assertIn('Synced (1)', fields, 'the usual list is still there')

    def test_one_started_by_hand_lists_it_and_stays_a_plain_finished(self):
        event, fields = self.announce([item()], sync_mode='MANUAL', sync_source='EXPLORE')
        self.assertEqual(event.severity, SUCCESS)
        self.assertIn('Edited copy replaced (1)', fields)

    def test_a_sync_that_replaced_no_edit_is_as_before(self):
        event, fields = self.announce([], sync_mode='AUTO', sync_source='SONARR')
        self.assertEqual(event.severity, SUCCESS)
        self.assertFalse(any(name.startswith('Edited copy') for name in fields))

    def test_a_failed_sync_does_not_ask(self):
        event, fields = self.announce([item()], status='failed', sync_mode='AUTO')
        self.assertEqual(event.key, 'transfer.failed')
        self.asked.assert_not_called()
        self.assertFalse(any(name.startswith('Edited copy') for name in fields))


class PingTests(unittest.TestCase):
    """The warning pings; a plain "finished" still does not."""

    def test_sync_finished_now_pings_on_a_warning_only(self):
        rule = routing.ping_rule(None, 'transfer.completed')
        self.assertEqual(rule, catalogue.PING_ATTENTION)
        self.assertFalse(catalogue.should_ping(rule, SUCCESS))
        self.assertTrue(catalogue.should_ping(rule, WARNING))

    def test_a_route_set_to_never_stays_never(self):
        rule = routing.ping_rule({'ping_when': 'never'}, 'transfer.completed')
        self.assertEqual(rule, catalogue.PING_NEVER)
        self.assertFalse(catalogue.should_ping(rule, WARNING))


class TellTests(EngineTestCase):
    """The Tell stage opens the alert and says what it announced."""

    def finished(self, edits, by_hand=False):
        if by_hand:
            dest = f"{self.config.get('TVSHOW_DEST_PATH')}/Example Show (2020)/Season 01"
            run = self.engine.submit(SyncRequest(
                kind=S.MANUAL, source='manual', media_type='tvshows',
                source_path=f"{REMOTE_TV}/Example Show (2020)/Season 01", dest_path=dest,
                folder_name='Example Show (2020)', season_name='Season 01',
                title='Example Show'), wait=True)
        else:
            run = self.sonarr(self.series_webhook('e1', 1))
            self.clock.advance(SETTLE_SECONDS)
            self.tick()
        run = self.get_run(run.run_id)
        self.assertEqual(run['state'], S.TRANSFERRING)
        with patch('services.sync_engine.engine.replaced_edits.for_transfer',
                   return_value=edits):
            self.coordinator.finish(run['transfer_id'], 'completed', 'Transfer completed.')
        return self.get_run(run['run_id'])

    def test_an_alert_offers_to_re_apply_the_edit(self):
        run = self.finished([item()])
        alerts = self.open_alerts('edit_replaced')
        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert['title'], 'A sync replaced 1 edited file: Example Show — Season 01')
        self.assertEqual(alert['severity'], 'warning')
        self.assertIn(EDIT, alert['message'])
        self.assertEqual(alert['run_id'], run['run_id'])
        self.assertEqual(alert['data']['reapply'], [{
            'media_type': 'tvshows', 'path': 'Example Show (2020)/Season 01',
            'files': [os.path.basename(EP1_NEW)], 'job': 'job1'}])
        self.assertEqual(self.alerts.present(alert)['kind_label'], 'Edited file replaced')
        self.assertEqual(alert['actions'], ['dismiss'])

    def test_every_replaced_file_can_be_re_applied_each_with_its_own_edit(self):
        # Episodes 1 and 2 were edited together; episode 3 on its own, with
        # other choices. One link per edit, each naming exactly its files.
        season = 'Example Show (2020)/Season 01'
        e2, e3 = 'Example Show - S01E02.mkv', 'Example Show - S01E03.mkv'
        self.finished([item(), item(name=e2, rel_path=f'{season}/{e2}'),
                       item(name=e3, rel_path=f'{season}/{e3}', edit_job_id='job2')])
        alert = self.open_alerts('edit_replaced')[0]
        self.assertEqual(alert['title'],
                         'A sync replaced 3 edited files: Example Show — Season 01')
        self.assertEqual(alert['data']['reapply'], [
            {'media_type': 'tvshows', 'path': season,
             'files': [os.path.basename(EP1_NEW), e2], 'job': 'job1'},
            {'media_type': 'tvshows', 'path': season, 'files': [e3], 'job': 'job2'}])
        self.assertEqual(len(alert['data']['files']), 3)

    def test_the_tell_stage_says_it_went_out_as_a_warning(self):
        run = self.finished([item(), item(name='Example Show - S01E02.mkv')])
        stage = self.stage(run['run_id'], S.TELL)
        self.assertEqual(stage['status'], S.PASSED)
        self.assertIn('Announced “Sync finished” on Discord as a warning: it replaced '
                      '2 edited files (kept in Backups; see Notifications).', stage['summary'])
        self.assertEqual(self.open_alerts('edit_replaced')[0]['title'],
                         'A sync replaced 2 edited files: Example Show — Season 01')

    def test_one_started_by_hand_is_listed_quietly(self):
        run = self.finished([item()], by_hand=True)
        self.assertIn('listing the 1 edited file it replaced',
                      self.stage(run['run_id'], S.TELL)['summary'])
        self.assertEqual(self.open_alerts('edit_replaced')[0]['severity'], 'info')

    def test_a_sync_that_replaced_no_edit_opens_nothing(self):
        run = self.finished([])
        self.assertEqual(self.open_alerts('edit_replaced'), [])
        self.assertEqual(self.stage(run['run_id'], S.TELL)['summary'],
                         'Announced “Sync finished” on Discord. Delivery is listed under '
                         'Integrations → Discord → Activity.')

    # -- the stage says what really happened to the message (2.4.5) --

    def off(self, reason=routing.SKIP_CONNECTOR_OFF):
        return patch('services.connectors.service.announcement', return_value=[
            {'connector_id': 'discord', 'name': 'Discord', 'deliver': False,
             'reason': reason}])

    def test_a_switched_off_connection_is_not_called_announced(self):
        with self.off():
            run = self.finished([])
        stage = self.stage(run['run_id'], S.TELL)
        self.assertEqual(stage['summary'],
                         'Not announced: the Discord connection is switched off.')
        self.assertEqual(stage['status'], S.SKIPPED)
        self.assertEqual(run['state'], S.COMPLETED)

    def test_a_switched_off_notification_names_itself(self):
        with self.off(routing.SKIP_EVENT_OFF):
            run = self.finished([])
        self.assertEqual(self.stage(run['run_id'], S.TELL)['summary'],
                         'Not announced: “Sync finished” is switched off for Discord.')

    def test_an_edited_file_still_opens_its_alert_when_nothing_is_announced(self):
        with self.off():
            run = self.finished([item()])
        stage = self.stage(run['run_id'], S.TELL)
        self.assertEqual(stage['summary'],
                         'Not announced: the Discord connection is switched off. This sync '
                         'replaced 1 edited file (kept in Backups; see Notifications).')
        self.assertEqual(stage['status'], S.PASSED)
        self.assertEqual(len(self.open_alerts('edit_replaced')), 1)

    def test_the_sync_itself_is_still_completed(self):
        run = self.finished([item()])
        self.assertEqual(run['state'], S.COMPLETED)


if __name__ == '__main__':
    unittest.main()
