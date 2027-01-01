#!/usr/bin/env python3
"""
The names of everything DragonCP writes a record of.

A name is fixed: the report counts by it, and "never ran" is only true when the
name was on this list. The Sync Engine's names are in
`services/sync_engine/events.py` and the Backup Engine's in
`services/backup_engine/stages.py`, because each keeps its records with its runs.
Everything else is here.

A name is "<what>.<what happened>". The first part is not always the service: the
service is written beside it.
"""

from dataclasses import dataclass
from typing import Dict, Iterable, List, Tuple


@dataclass(frozen=True)
class Kind:
    name: str
    service: str
    about: str
    #: False for what should not happen in a healthy week. "Never ran" is then
    #: good news, and the report says so instead of asking for a check.
    expected: bool = True


def _kinds(service: str, rows: Iterable[Tuple], expected: bool = True) -> List[Kind]:
    return [Kind(name, service, about, expected) for name, about in rows]


_LIST: List[Kind] = [
    *_kinds('app', [
        ('app.started', 'DragonCP started. The facts say how long it was away'),
        ('app.stopped', 'DragonCP stopped in the ordinary way'),
        ('records.cleaned', 'Old details were removed. The daily totals stay'),
    ]),
    *_kinds('app', [
        ('app.crashed', 'The run before this start ended without stopping'),
        ('app.job_cut_short', 'A start closed a job that the last stop had cut short'),
        ('records.lost', 'Records or log lines that could not be written'),
    ], expected=False),
    *_kinds('sync', [
        ('sync.closed', 'A sync ended. The facts compare what was planned with what came'),
        ('sync.after_restart', 'What a start found unfinished, and what became of it'),
    ]),
    *_kinds('queue', [
        ('queue.started', 'A copy got a slot and its folder without waiting'),
        ('queue.waits', 'A copy waits: for a folder, a slot, a login or a viewer'),
        ('queue.promoted', 'It was the turn of a waiting copy. The facts say how long it waited'),
        ('queue.limit_changed', 'The number of copies at once went up or down'),
        ('queue.folder_held', 'A folder was kept for other work, such as a track edit'),
        ('queue.folder_not_held', 'Other work wanted a folder that a copy writes to'),
        ('queue.rebuilt', 'A start read the queue back from the database'),
    ]),
    *_kinds('queue', [
        ('queue.not_started', 'A copy whose turn it was did not start'),
    ], expected=False),
    *_kinds('copy', [
        ('copy.started', 'rsync runs. The facts say over which route'),
        ('copy.pass', 'One rsync of a copy ended: route, bytes it brought, seconds, exit code'),
        ('copy.ended', 'A copy ended, whatever ended it. Passes that broke off are counted apart'),
        ('copy.dry_run', 'rsync was asked what a copy would change'),
        ('copy.second_pass', 'Half-copied files are done, and the rest follows'),
        ('copy.found_running', 'A copy went on while DragonCP restarted'),
    ]),
    *_kinds('copy', [
        ('copy.could_not_start', 'rsync was not started, with the reason'),
        ('copy.moved_to_ssh', 'The fast route failed in the middle of a copy'),
        ('copy.not_moved_to_ssh', 'The fast route failed and SSH was not tried'),
        ('copy.still_stopping', 'A new copy had to wait for the one before it, and gave up'),
        ('copy.lost_in_restart', 'A restart lost how a copy ended'),
    ], expected=False),
    *_kinds('remote_login', [
        ('login.opened', 'The session to the remote server was opened'),
        ('login.hold_ended', 'A person connected, so logins are allowed again'),
    ]),
    *_kinds('remote_login', [
        ('login.failed', 'The session to the remote server could not be opened'),
        ('login.refused', 'The login of a sync or of the fast server set-up was refused'),
        ('login.hold_started', 'After a refused login nothing logs in until a person connects'),
    ], expected=False),
    *_kinds('fast_transfer', [
        ('route.chosen', 'Which way a copy goes, and why not the fast one'),
        ('fast_server.started', 'The transfer server was started'),
        ('fast_server.stopped', 'The transfer server was stopped'),
        ('fast_server.restarted', 'The transfer server was restarted'),
        ('fast_server.answer', 'What the transfer server answers changed'),
        ('fast_server.installed', 'The transfer server was installed'),
        ('fast_server.removed', 'The transfer server was removed'),
    ]),
    *_kinds('app', [
        ('activity.recorded', 'Something the Activity page lists, by a person or by itself'),
    ]),
    *_kinds('media_tools', [
        ('track_edit.file', 'One file of a track edit or its undo'),
        ('track_edit.finished', 'A track edit or its undo ended'),
        ('media_tools.checked', 'Which tools are here or on the remote server'),
        ('media_tools.read', 'The tracks of a video file were read. Only counted'),
    ]),
    *_kinds('media_tools', [
        ('media_tools.not_read', 'A tool could not read a video file'),
    ], expected=False),
    *_kinds('file_manager', [
        ('files.step', 'One item of a file manager run'),
        ('files.finished', 'A file manager run ended'),
    ]),
    *_kinds('remote_space', [
        ('remote_space.item', 'One season or film of a remote clean-up'),
        ('remote_space.finished', 'A remote clean-up ended'),
    ]),
    *_kinds('downloads', [
        ('downloads.item', 'One leftover download that was to be removed'),
        ('downloads.finished', 'Removing leftover downloads ended'),
        ('downloads.measured', 'The remote folders were measured'),
        ('downloads.client_changed', 'A download client is in trouble, or well again'),
    ]),
    *_kinds('file_history', [
        ('history.indexed', 'Every video file was listed or checked'),
        ('history.fixed', 'What the file check found was recorded'),
    ]),
    *_kinds('titles', [
        ('titles.scanned', 'The title folders were matched with Sonarr, Radarr and TMDB'),
    ]),
    *_kinds('renames', [
        ('rename.webhook', 'Sonarr renamed files, and what was done with ours'),
        ('rename.finished', 'Episodes got their real titles here'),
        ('rename.undone', 'Old names were put back'),
        ('titles.checked', 'Episodes without a title were looked up'),
    ]),
    *_kinds('explore', [
        ('explore.remote_read', 'A library folder on the remote server was listed'),
        ('explore.dry_run', 'A plan was rehearsed'),
        ('explore.plan_run', 'An approved plan became syncs'),
        ('explore.repaired', 'Misplaced files were moved back'),
    ]),
    *_kinds('storage', [
        ('storage.read', 'How full a disk is was asked, and how: here, the disk API or SSH. '
                         'Only counted'),
        ('storage.level_changed', 'A disk went to another level: ok, warning or critical'),
        ('storage.reader_changed', 'The disk API stopped answering, or answers again'),
        ('storage.api_restarted', 'The disk API was restarted'),
    ]),
    *_kinds('storage', [
        ('storage.not_read', 'How full a disk is could not be read'),
    ], expected=False),
    *_kinds('live', [
        ('live.opened', 'Live connections of open pages. Only counted'),
        ('live.closed', 'A live connection ended: after how long, and why. Only counted'),
        ('live.refused', 'Live connections without a good sign-in. Only counted'),
    ]),
    *_kinds('web', [
        ('web.refused', 'A change that was refused, with the sentence the person saw'),
    ]),
    *_kinds('web', [
        ('web.failed', 'A request ended in a server error'),
        ('browser.error', 'Something broke in an open page'),
    ], expected=False),
    *_kinds('integrations', [
        ('integration.recovered', 'A service answers again. The facts say how long it did not'),
    ]),
    *_kinds('integrations', [
        ('integration.failed', 'A service stopped answering, or refused the key'),
    ], expected=False),
    *_kinds('prowlarr', [
        ('prowlarr.searched', 'A search on the Prowlarr page ended: how many indexers answered'),
    ]),
    *_kinds('discord', [
        ('notification.sent', 'A message went to Discord'),
        ('notification.not_sent', 'A message was not sent: switched off, or no webhook for it'),
    ]),
    *_kinds('notifications', [
        ('notification.dropped', 'Too many messages waited, and one was thrown away'),
    ], expected=False),
    *_kinds('notifications', [
        ('alert.opened', 'Something needs a person'),
        ('alert.repeated', 'The same thing happened while its alert was open'),
        ('alert.kept_quiet', 'It happened again, but a person closed the alert today'),
        ('alert.answered', 'A person pressed a button on an alert'),
        ('alert.cause_ended', 'An alert closed by itself: what it said is over'),
    ]),
    *_kinds('jellyfin', [
        ('jellyfin.told', 'Files arrived: whether Jellyfin will be asked to scan, and why not'),
        ('jellyfin.scan_asked', 'Jellyfin was asked to scan a library'),
    ]),
    *_kinds('webhooks', [
        ('webhook.received', 'Sonarr or Radarr sent something, and what became of it'),
    ]),
    *_kinds('auto_scanner', [
        ('scanner.scan', 'One look at a service: what it had, and what was done'),
        ('scanner.decided', 'One title that was not synced, and what was done about it'),
        ('scanner.title_asked', 'A person pressed Sync on a title in the Library tab'),
    ]),
    *_kinds('scheduler', [
        ('job.finished', 'A job on the clock ran'),
        ('job.skipped', 'A job was due while its last run was still going'),
    ]),
]

KINDS: Dict[str, Kind] = {kind.name: kind for kind in _LIST}
