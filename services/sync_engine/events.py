#!/usr/bin/env python3
"""
The names of everything the Sync Engine writes down.

A name is fixed and says what happened; the sentence beside it is for a person
and may change. A record is ok, failed or skipped, with the reason. "Skipped" is
something left undone on purpose. `tests/test_sync_records.py` refuses a line
without a name from this list. Rules: `docs/areas/logs-and-records.md`.
"""

from services.records import Catalogue, Event
from services.sync_engine.stages import (
    BATCH, FINISH, IDENTIFY, QUEUE, READY, RECEIVE, SAFETY, TELL, TRANSFER)

EVENTS = Catalogue('sync', (
    Event('request.received', RECEIVE, 'Something asked for a sync: who, and for what.'),

    Event('identify.done', IDENTIFY, 'The title and both folders were worked out.'),
    Event('identify.failed', IDENTIFY, 'It was not clear what to sync, or the path was refused.',
          expected=False),

    Event('batch.opened', BATCH, 'A new batch was opened for a folder.'),
    Event('batch.joined', BATCH, 'A request joined a batch that was still open.'),
    Event('batch.alone', BATCH, 'This kind of sync never shares a batch.'),
    Event('batch.follow_up', BATCH, 'A batch waits behind a copy of the same folder.'),
    Event('batch.followed', BATCH, 'A follow-up batch was opened behind this copy.'),
    Event('batch.scanner_not_needed', BATCH,
          'The auto-scanner found a gap that a sync on its way already fills.'),
    Event('batch.webhooks_carried', BATCH,
          'Webhooks that came after the copy began went to the next batch.'),
    Event('batch.restart_joined', BATCH, 'A Retry joined a batch that was already waiting.'),
    Event('batch.transfer_deleted', BATCH, 'A waiting sync was closed: its transfer was deleted.'),

    Event('ready.held', READY, 'Automatic sync is off, so a person has to press Sync.'),
    Event('ready.released', READY, 'Automatic sync was switched on, so a held batch started.'),
    Event('ready.go_now', READY, 'A person asked for a waiting batch to go now.'),
    Event('ready.not_needed', READY, 'This sync has no download to wait for.'),
    Event('ready.started', READY, 'The ready check began.'),
    Event('ready.sonarr_reachable', READY, 'Sonarr answers, so it decides when to start.'),
    Event('ready.sonarr_lost', READY, 'Sonarr stopped answering during the ready check.',
          expected=False),
    Event('ready.fallback_wait', READY, 'Sonarr cannot decide, so the fixed wait does.'),
    Event('ready.downloading', READY, 'Sonarr still downloads for this season; asked again later.'),
    Event('ready.passed', READY, 'Sonarr has nothing left to download for this season.'),
    Event('ready.fallback_ended', READY, 'The fixed wait ended.'),
    Event('ready.stuck_download', READY, 'Went on without a download that is stuck in Sonarr.',
          expected=False),
    Event('ready.waited_long_enough', READY, 'Went on after 30 minutes with downloads still open.'),

    Event('safety.not_needed', SAFETY, 'This kind of sync has nothing for a dry run to check.'),
    Event('safety.approved_plan', SAFETY, 'A person approved the plan in Explore.'),
    Event('safety.dry_run_started', SAFETY, 'rsync was asked what the sync would change.'),
    Event('safety.passed', SAFETY, 'The dry run was fine. The facts say what it found.'),
    Event('safety.nothing_to_copy', SAFETY, 'Everything was already here, so no copy was made.'),
    Event('safety.refused', SAFETY, 'The dry run was not safe, so a person decides.'),
    Event('safety.overruled', SAFETY, 'A person went on although the safety check stopped it.'),
    Event('safety.answer_too_late', SAFETY, 'The dry run answered after the sync had stopped.',
          expected=False),

    Event('login.waiting', SAFETY, 'The remote server refuses our login, so the sync waits.'),
    Event('login.tried_again', SAFETY, 'The login is tried again and the sync goes on.'),

    Event('playback.not_asked', SAFETY, 'Jellyfin was not asked who is watching, with the reason.'),
    Event('playback.nobody', SAFETY, 'Jellyfin says nobody watches a file this sync replaces.'),
    Event('playback.waiting', SAFETY, 'Someone watches a file this sync replaces, so it waits.'),
    Event('playback.ended', SAFETY, 'Nobody watches any more, so the sync goes on.'),
    Event('playback.went_ahead', SAFETY, 'Jellyfin did not answer, so the sync went on without it.'),
    Event('playback.go_now', SAFETY, 'A person skipped the wait for a viewer.'),
    Event('playback.left_in_place', FINISH,
          'Old files stayed because someone watched them. A new sync replaces them later.'),
    Event('playback.follow_up_failed', FINISH, 'The sync that replaces those files did not start.',
          expected=False),

    Event('queue.handed_over', QUEUE, 'The sync was given to the transfer queue.'),
    Event('queue.waits_for_slot', QUEUE, 'Every transfer slot is in use.'),
    Event('queue.waits_for_folder', QUEUE, 'Another transfer writes to the same folder.'),
    Event('queue.waits_for_login', QUEUE, 'Queued while the remote server refuses our login.'),
    Event('queue.let_through', QUEUE, 'The queue let the sync start. The facts say how long it took.'),
    Event('queue.go_now', QUEUE, 'A person asked for a queued sync to go now.'),
    Event('queue.first_copy_ended', QUEUE, 'The copy this batch waited behind has ended.'),
    Event('queue.could_not_start', QUEUE, 'The queue could not start the copy.', expected=False),

    Event('transfer.starting', TRANSFER, 'rsync is about to start.'),
    Event('transfer.started', TRANSFER, 'rsync runs. The facts say over which route.'),
    Event('transfer.paused', TRANSFER, 'The copy was paused.'),
    Event('transfer.resumed', TRANSFER, 'The copy was resumed.'),
    Event('transfer.finished', TRANSFER, 'The copy finished. The facts hold its numbers.'),
    Event('transfer.cancelled', TRANSFER, 'The copy was cancelled.'),
    Event('transfer.failed', TRANSFER, 'The copy stopped without finishing.', expected=False),
    Event('replace.moved', TRANSFER, 'An old version was moved to Backups.'),
    Event('replace.left', TRANSFER, 'An old version stayed in the library, with the reason.'),
    Event('replace.failed', TRANSFER, 'An old version could not be moved to Backups.',
          expected=False),

    Event('finish.webhooks_closed', FINISH, 'The webhooks of this sync got its result.'),
    Event('finish.late_webhooks', FINISH, 'Webhooks came after the copy began and were moved on.'),
    Event('finish.jellyfin_told', FINISH, 'Whether Jellyfin will be asked to scan, and why not.'),
    Event('finish.jellyfin_scan', FINISH, 'Jellyfin was asked to scan, and its answer.'),
    Event('finish.marked_done', FINISH, 'A person marked the sync as done.'),
    Event('finish.done_again', FINISH, 'A person started this sync again as a new one.'),

    Event('tell.announced', TELL, 'The result was handed to the announcement service.'),
    Event('tell.edit_replaced', TELL, 'Announced that a file edited here was replaced.'),
    Event('tell.not_needed', TELL, 'Nothing was announced, with the reason.'),
    Event('tell.result_unknown', TELL, 'An alert was opened: a restart lost the result of the copy.',
          expected=False),
    Event('tell.failed', TELL, 'The result could not be announced.', expected=False),

    Event('restart.carries_on', QUEUE, 'A restart found this sync queued, and it carries on.'),
    Event('restart.watched_again', TRANSFER, 'A restart found the copy still running.'),
    Event('restart.still_paused', TRANSFER, 'A restart found the copy paused.'),
    Event('restart.waits_for_login', SAFETY, 'A restart found this sync waiting for a login.'),
    Event('restart.interrupted', FINISH, 'A restart cut this sync short. A person decides.',
          expected=False),

    Event('run.cancelled', FINISH, 'A person cancelled the sync before it copied.'),
    Event('run.broken', FINISH, 'Something went wrong inside the Sync Engine.', expected=False),
))
