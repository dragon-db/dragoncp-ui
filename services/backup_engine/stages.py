#!/usr/bin/env python3
"""
The backup flow, written down once.

Every run of the Backup Engine passes the same seven stages, whatever asked
for it. A kind of run may do a stage differently or skip it, and when it does
it says why in a sentence a person can read. That sentence is what the screen
shows under the stage, so it lives here, next to the decision.

This module is data. The engine reads it to decide what to do; the API serves
it so the screen draws the same flow the engine runs.
"""

from dataclasses import dataclass, field
from typing import Dict, Tuple

from services.records import Catalogue, Event

# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------

RECEIVE = 'receive'
IDENTIFY = 'identify'
GUARD = 'guard'
MOVE = 'move'
FILE = 'file'
VERIFY = 'verify'
FINISH = 'finish'


@dataclass(frozen=True)
class Stage:
    id: str
    label: str
    tagline: str
    description: str

    def as_dict(self) -> Dict[str, str]:
        return {'id': self.id, 'label': self.label, 'tagline': self.tagline,
                'description': self.description}


STAGES: Tuple[Stage, ...] = (
    Stage(RECEIVE, 'Receive', 'Who or what asked',
          'Records the request before anything is touched: which part of '
          'DragonCP asked, for whom, and why a file is leaving or coming back.'),
    Stage(IDENTIFY, 'Identify', 'Which file, which media',
          'Works out, for every file, the library it belongs to, its exact '
          'place inside it, and what it is: a movie, or a series, its season '
          'and its episode. A path outside the library folders is refused.'),
    Stage(GUARD, 'Guard', 'Safe to touch now?',
          'Keeps syncs out of the folder, asks Jellyfin whether someone is '
          'watching, and for an upgrade checks that the new file really '
          'arrived. Nothing has moved yet, so a "no" here changes nothing.'),
    Stage(MOVE, 'Move', 'Move the files',
          'Moves each file between the library and Backups. On the same disk '
          'that is a rename: instant, no second copy. If a step fails, what '
          'already moved is put back.'),
    Stage(FILE, 'File', 'Write it down',
          'Writes a small manifest beside the kept files (what each one is and '
          'where it came from), updates the index, and adds the line to the '
          "file's history."),
    Stage(VERIFY, 'Verify', 'Planned vs done',
          'Looks at the disk again and compares it with the plan: every file '
          'is either where it should be, or listed with the reason it is not.'),
    Stage(FINISH, 'Finish', 'Tidy up and tell',
          'Frees the folder, applies the auto-delete rule when it is due, asks '
          'Jellyfin to scan, and writes the result to Activity.'),
)

STAGE_IDS: Tuple[str, ...] = tuple(s.id for s in STAGES)
BY_ID: Dict[str, Stage] = {s.id: s for s in STAGES}

# ---------------------------------------------------------------------------
# Stage outcomes (the same words the Sync Engine uses)
# ---------------------------------------------------------------------------

PENDING = 'pending'
RUNNING = 'running'
WAITING = 'waiting'
PASSED = 'passed'
SKIPPED = 'skipped'
FAILED = 'failed'
REFUSED = 'refused'

STAGE_STATUSES = (PENDING, RUNNING, WAITING, PASSED, SKIPPED, FAILED, REFUSED)
STAGE_DONE = (PASSED, SKIPPED, FAILED, REFUSED)

# ---------------------------------------------------------------------------
# Run states
# ---------------------------------------------------------------------------

#: Opened for a copy that has not ended yet. Nothing has moved.
WAITING_STATE = 'waiting'
RUNNING_STATE = 'running'
#: Done.
COMPLETED = 'completed'
#: Some files were done and some were not; each one says why.
PARTIAL = 'partial'
FAILED_STATE = 'failed'
#: Stopped on purpose before anything moved (busy folder, someone watching).
REFUSED_STATE = 'refused'
#: Test mode: every check ran, no file moved.
REHEARSED = 'rehearsed'
INTERRUPTED = 'interrupted'

LIVE_STATES = (WAITING_STATE, RUNNING_STATE)
TERMINAL_STATES = (COMPLETED, PARTIAL, FAILED_STATE, REFUSED_STATE, REHEARSED, INTERRUPTED)

STATE_LABELS = {
    WAITING_STATE: 'Waiting for the copy',
    RUNNING_STATE: 'Working',
    COMPLETED: 'Done',
    PARTIAL: 'Partly done',
    FAILED_STATE: 'Failed',
    REFUSED_STATE: 'Stopped, nothing changed',
    REHEARSED: 'Rehearsed (test mode)',
    INTERRUPTED: 'Interrupted by a restart',
}

# ---------------------------------------------------------------------------
# Kinds of run
# ---------------------------------------------------------------------------

SYNC = 'sync'
EXPLORE = 'explore'
REPAIR = 'repair'
TRACK_EDIT = 'track_edit'
TRACK_RENAME = 'track_rename'
FILE_DELETE = 'file_delete'
RESTORE = 'restore'
UNDO = 'undo'
AUTO_DELETE = 'auto_delete'
MANUAL_DELETE = 'manual_delete'
PICKUP = 'pickup'
REBUILD = 'rebuild'
CHECK = 'check'
LEFTOVERS = 'leftovers'
MANUAL_BACKUP = 'manual_backup'

RUN = 'run'
DIFFERENT = 'diff'
SKIP = 'skip'


@dataclass(frozen=True)
class KindPolicy:
    id: str
    label: str
    description: str
    #: stage id -> (mode, sentence). A stage not listed runs as standard.
    stages: Dict[str, Tuple[str, str]] = field(default_factory=dict)

    def mode(self, stage_id: str) -> str:
        return self.stages.get(stage_id, (RUN, ''))[0]

    def note(self, stage_id: str) -> str:
        return self.stages.get(stage_id, (RUN, ''))[1]

    def as_dict(self) -> Dict:
        return {
            'id': self.id, 'label': self.label, 'description': self.description,
            'stages': {stage.id: {'mode': self.mode(stage.id), 'note': self.note(stage.id)}
                       for stage in STAGES},
        }


KINDS: Dict[str, KindPolicy] = {
    SYNC: KindPolicy(
        SYNC, 'After a sync',
        'A sync brought in a new file for an episode or movie. The old file is '
        'kept, never thrown away.',
        stages={
            RECEIVE: (DIFFERENT, 'Opened by the Sync Engine when the copy ends. The '
                                 'Sync Engine says which old file each new file replaces.'),
            GUARD: (DIFFERENT, 'An old file leaves only when its new file is proven on '
                               'disk. A copy that failed or was cancelled moves nothing.'),
        }),
    EXPLORE: KindPolicy(
        EXPLORE, 'After an Explore download',
        'An admin pressed Sync, Download or Replace in Explore. The same rule as '
        'any sync: download first, then keep the old file.',
        stages={
            RECEIVE: (DIFFERENT, 'Opened when the queue takes the download, with the '
                                 'list the admin approved. It waits until the copy ends.'),
            GUARD: (DIFFERENT, 'An old file leaves only when its new file is proven on '
                               'disk. One exception is set aside first: a file sitting in '
                               'a folder named like the new file, which would block it. '
                               'It is put back if the copy does not finish.'),
        }),
    REPAIR: KindPolicy(
        REPAIR, 'Explore repair',
        'A repair removes a duplicate so the right copy can take its place. The '
        'copy that leaves is kept.',
        stages={
            GUARD: (DIFFERENT, 'Explore already refused if a sync is writing to this '
                               'title. The file is checked again just before it moves.'),
            FINISH: (DIFFERENT, 'The auto-delete rule is not run: removing one file '
                                'must never remove an older version of another.'),
        }),
    TRACK_EDIT: KindPolicy(
        TRACK_EDIT, 'Edit tracks (rewrite)',
        'Removing a track writes a new file. The original is kept so the edit '
        'can be undone.',
        stages={
            MOVE: (DIFFERENT, 'The original moves to Backups and the rewritten file '
                              'takes its name, as one step. If the new file cannot be '
                              'placed, the original goes straight back.'),
            FINISH: (DIFFERENT, 'The auto-delete rule is not run for an edit.'),
        }),
    TRACK_RENAME: KindPolicy(
        TRACK_RENAME, 'Edit tracks (rename only)',
        'Renaming a track changes a few words inside the file. No copy is kept: '
        'the old and new names are stored with the edit and in the file history.',
        stages={
            GUARD: (DIFFERENT, 'Only for a file that shares its data with no other '
                               'file. One that does is rewritten instead, and its '
                               'original kept.'),
            MOVE: (SKIP, 'Skipped: nothing leaves the library. Undo writes the old '
                         'names back from the edit record.'),
            FILE: (SKIP, 'Skipped: the edit table and the file history already hold '
                         'it. The Backup Engine does not store it a second time.'),
            VERIFY: (SKIP, 'Skipped: no file moved.'),
        }),
    FILE_DELETE: KindPolicy(
        FILE_DELETE, 'File manager delete',
        'An admin deleted something in Explore\'s Local view. It moves to '
        'Backups, where it can be put back.',
        stages={
            FINISH: (DIFFERENT, 'The auto-delete rule is not run: a delete must never '
                                'remove an older version of something else.'),
        }),
    RESTORE: KindPolicy(
        RESTORE, 'Restore',
        'An admin put a kept version back. The file it replaces is kept in its '
        'place, so the two simply swap.',
        stages={
            IDENTIFY: (DIFFERENT, 'Finds the real folder in the library today: a '
                                  'renamed title is followed, and the season folder '
                                  'is used as it is spelled on disk.'),
            GUARD: (DIFFERENT, 'Refuses, and does not wait, when the folder is busy or '
                               'someone is watching the file it would replace.'),
            MOVE: (DIFFERENT, 'A swap: the current file moves to Backups and the kept '
                              'version moves into the library. No second copy is made.'),
            FINISH: (DIFFERENT, 'No auto-delete: one version went in and one came out, '
                                'so the count did not change. Jellyfin is asked to scan.'),
        }),
    UNDO: KindPolicy(
        UNDO, 'Undo restore',
        'Swaps a restore back: every file returns to where it was before it.',
        stages={
            RECEIVE: (DIFFERENT, 'Reads the restore it undoes and its list of swaps.'),
            GUARD: (DIFFERENT, 'Offered only while the library still holds exactly the '
                               'file the restore put there. A later sync ends the offer.'),
            MOVE: (DIFFERENT, 'The same swap, the other way round. The version that '
                              'returns to Backups gets its old place, date and pin back.'),
            FINISH: (DIFFERENT, 'No auto-delete. Jellyfin is asked to scan.'),
        }),
    AUTO_DELETE: KindPolicy(
        AUTO_DELETE, 'Auto-delete',
        'The saved rule removed old versions to free space. Each removal names '
        'the rule that chose it.',
        stages={
            RECEIVE: (DIFFERENT, 'Started by a sync that kept something, or by the '
                                 'daily clock. It names itself, not the person who '
                                 'started the sync.'),
            IDENTIFY: (DIFFERENT, 'Lists the versions the rule selects. Pinned versions '
                                  'and versions an Undo still needs are never listed.'),
            GUARD: (DIFFERENT, 'Does nothing in test mode, or when the rule is off.'),
            MOVE: (DIFFERENT, 'Deletes the selected versions from Backups. The library '
                              'is not touched.'),
        }),
    MANUAL_DELETE: KindPolicy(
        MANUAL_DELETE, 'Delete from Backups',
        'An admin deleted kept versions on the Backups page.',
        stages={
            GUARD: (DIFFERENT, 'Pinned versions are held back unless the admin '
                               'included them.'),
            MOVE: (DIFFERENT, 'Deletes the chosen versions from Backups. The library '
                              'is not touched.'),
        }),
    PICKUP: KindPolicy(
        PICKUP, 'Pickup after a restart',
        'Files a restart or a cancelled copy left half-way are found and '
        'finished: filed as a kept version, or put back where they were.',
        stages={
            RECEIVE: (DIFFERENT, 'Started by DragonCP itself when it starts.'),
            GUARD: (DIFFERENT, 'Only touches leftovers of a copy this DragonCP knows '
                               'has ended. Never in test mode, because the Backups '
                               'folder is shared.'),
            MOVE: (DIFFERENT, 'A file whose copy did not finish and whose place is still '
                              'empty goes back there. Anything else is filed as a kept '
                              'version.'),
        }),
    REBUILD: KindPolicy(
        REBUILD, 'Rebuild the index',
        'Reads the whole Backups folder again and rewrites the index from it.',
        stages={
            GUARD: (SKIP, 'Skipped: no library file is touched.'),
            MOVE: (SKIP, 'Skipped: nothing moves.'),
        }),
    CHECK: KindPolicy(
        CHECK, 'Index check',
        'Compares the Backups folder with the index: a version folder the index '
        'does not list is added, an entry with no folder is dropped, and missing '
        'links are filled in. Listed only when an admin asked or something changed.',
        stages={
            RECEIVE: (DIFFERENT, 'Started by DragonCP when it starts, every six hours, '
                                 'when the Backups page opens, or by an admin.'),
            IDENTIFY: (DIFFERENT, 'Reads every version folder and compares it with the '
                                  'index. A folder that cannot be read stops the check '
                                  'and leaves the index as it is.'),
            GUARD: (SKIP, 'Skipped: no library file and no kept file is touched.'),
            MOVE: (SKIP, 'Skipped: nothing moves and nothing is deleted.'),
            FILE: (DIFFERENT, 'Fills in what a version does not know yet: its title, each '
                              "file's place in the library, the media file it stands "
                              'behind. Outside test mode a missing manifest is written.'),
        }),
    LEFTOVERS: KindPolicy(
        LEFTOVERS, 'Remove leftovers',
        'An admin removed things in the Backups folder that belong to no kept '
        'version: empty folders, half-copied pieces of old copies, old plan files.',
        stages={
            IDENTIFY: (DIFFERENT, 'The folder is read again: only something that is '
                                  'still a leftover, and that nothing is writing to, '
                                  'can be removed. A kept version never can.'),
            MOVE: (DIFFERENT, 'Deletes the chosen leftovers. No kept version and no '
                              'library file is touched.'),
            FILE: (SKIP, 'Skipped: leftovers are not in the index.'),
        }),
    MANUAL_BACKUP: KindPolicy(
        MANUAL_BACKUP, 'Back up now',
        'An admin asked for a copy of a library file. The file in the library '
        'stays exactly as it is.',
        stages={
            GUARD: (DIFFERENT, 'Checks the free space and that the file is still the one '
                               'the admin saw. Who is watching is not asked: the file is '
                               'only read.'),
            MOVE: (DIFFERENT, 'Copies: nothing leaves the library. Each copy is read back '
                              'and compared before it counts, and one of a file that '
                              'changed meanwhile is thrown away.'),
            FINISH: (DIFFERENT, 'The auto-delete rule is not run, and Jellyfin has nothing '
                                'to scan: the library did not change.'),
        }),
}


def policy(kind: str) -> KindPolicy:
    found = KINDS.get(kind)
    if found is None:
        raise ValueError(f"Unknown backup run kind {kind!r}")
    return found


def kind_label(kind: str) -> str:
    found = KINDS.get(kind)
    return found.label if found else kind


# ---------------------------------------------------------------------------
# Why a version exists (stored on the version, shown on the screen)
# ---------------------------------------------------------------------------

REASON_SYNC = 'sync_replace'
REASON_EXPLORE = 'explore_replace'
REASON_REPAIR = 'explore_repair'
REASON_TRACK_EDIT = 'track_edit'
REASON_FILE_DELETE = 'file_manager_delete'
REASON_RESTORE = 'restore_swap'
REASON_MANUAL = 'manual_backup'

REASON_FOR_KIND = {
    SYNC: REASON_SYNC,
    EXPLORE: REASON_EXPLORE,
    REPAIR: REASON_REPAIR,
    TRACK_EDIT: REASON_TRACK_EDIT,
    FILE_DELETE: REASON_FILE_DELETE,
    RESTORE: REASON_RESTORE,
    UNDO: REASON_RESTORE,
    MANUAL_BACKUP: REASON_MANUAL,
}

REASON_LABELS = {
    REASON_SYNC: 'Replaced by a sync',
    REASON_EXPLORE: 'Replaced from Explore',
    REASON_REPAIR: 'Removed by an Explore repair',
    REASON_TRACK_EDIT: 'Original of an edited file',
    REASON_FILE_DELETE: 'Deleted in the file manager',
    REASON_RESTORE: 'Swapped out by a restore',
    REASON_MANUAL: 'Backed up by hand',
}

#: The short tag each kind writes into the id of the versions it makes. The
#: folder name carries it, so the reason survives even without a manifest.
REF_FOR_KIND = {
    REPAIR: 'repair',
    TRACK_EDIT: 'tracks',
    FILE_DELETE: 'fmremove',
    RESTORE: 'restore',
    UNDO: 'restore',
    # Not "manual": a version whose cause is unknown gets that one.
    MANUAL_BACKUP: 'byhand',
}

# ---------------------------------------------------------------------------
# Event names. Fixed: reports count them, so a name is never reworded.
# ---------------------------------------------------------------------------

EVENTS = Catalogue('backup', (
    Event('request.received', RECEIVE, 'A run was opened: who asked and for what.'),
    Event('request.waiting', RECEIVE, 'Opened for a copy that has not ended yet.'),

    Event('identify.files', IDENTIFY, 'Each file was matched to its library, path and media.'),
    Event('identify.refused', IDENTIFY, 'A path outside the library folders was refused.',
          expected=False),
    Event('identify.unidentified', IDENTIFY, 'A file could not be matched to a movie or episode.',
          expected=False),
    Event('identify.target', IDENTIFY, 'A restore found the folder to put a version back into.'),
    Event('identify.episodes', IDENTIFY, 'A version and the files it swaps with hold different episodes.'),
    Event('identify.nothing', IDENTIFY, 'There was nothing to do.'),

    Event('guard.folder', GUARD, 'The folder was locked against syncs, or was busy.'),
    Event('guard.playback', GUARD, 'Jellyfin was asked whether someone is watching.'),
    Event('guard.arrival', GUARD, 'Whether the new file of an upgrade really arrived.'),
    Event('guard.disk', GUARD, 'Same disk (rename) or another disk (checked copy).'),
    Event('guard.backups_folder', GUARD, 'A rebuild was held: the Backups folder looks unmounted.',
          expected=False),
    Event('guard.rule', GUARD, 'Whether the auto-delete rule may run now.'),
    Event('guard.undo', GUARD, 'Whether a restore can still be undone.'),
    Event('guard.test_mode', GUARD, 'Test mode: rehearsed, nothing moved.'),

    Event('guard.space', GUARD, 'Whether the Backups disk has room for the copies.'),
    Event('guard.unchanged', GUARD, 'Whether a file is still the one the admin saw.',
          expected=False),
    Event('guard.already_kept', GUARD, 'A copy made by hand of this same file is in Backups.'),
    Event('guard.one_at_a_time', GUARD, 'Another "Back up now" is copying: only one at a time.',
          expected=False),

    Event('move.copied', MOVE, 'A library file was copied into Backups and read back.'),
    Event('move.stopped', MOVE, 'An admin stopped the copying.'),
    Event('move.kept', MOVE, 'A library file was moved into Backups.'),
    Event('move.placed', MOVE, 'A kept version was moved into the library.'),
    Event('move.set_aside', MOVE, 'A file blocking a download was set aside until it ends.'),
    Event('move.put_back', MOVE, 'A file was returned to the library after a failed step.',
          expected=False),
    Event('move.left', MOVE, 'A file was left where it was, with the reason.'),
    Event('move.removed', MOVE, 'A kept version was deleted from Backups.'),
    Event('move.leftover', MOVE, 'A leftover that is no kept version was removed.'),
    Event('move.failed', MOVE, 'A file could not be moved.', expected=False),

    Event('file.version', FILE, 'A kept version was written down: manifest and index.'),
    Event('file.version_gone', FILE, 'A version left Backups because it was restored.'),
    Event('file.unidentified', FILE, 'Files were kept in the Unidentified area.', expected=False),
    Event('file.history', FILE, "The file's history was updated."),
    Event('file.index', FILE, 'The index was rebuilt from the Backups folder.'),
    Event('check.folder', IDENTIFY, 'The Backups folder was compared with the index.'),
    Event('check.links', FILE, 'Missing links and manifests were filled in.'),

    Event('verify.result', VERIFY, 'Planned files compared with what is on disk.'),

    Event('finish.auto_delete', FINISH, 'Whether the auto-delete rule ran after this.'),
    Event('finish.jellyfin_scan', FINISH, 'Jellyfin was asked to scan the folder.'),
    Event('finish.told', FINISH, 'The result was written to Activity or announced.'),

    Event('pickup.interrupted', RECEIVE, 'A run cut short by a restart was closed.',
          expected=False),
    Event('pickup.put_off', GUARD, 'A run cut short by a restart cannot be finished yet.',
          expected=False),
    Event('pickup.leftover', IDENTIFY, 'Leftover files of an ended copy were found.',
          expected=False),
    Event('pickup.not_ours', GUARD, 'Leftovers of a copy this DragonCP does not know were left alone.',
          expected=False),

    Event('run.closed', FINISH, 'The run ended: expected vs actual.'),
))


def catalogue() -> Dict:
    """Everything the screen needs to draw the flow the engine runs."""
    return {
        'stages': [s.as_dict() for s in STAGES],
        'kinds': [k.as_dict() for k in KINDS.values()],
        'stage_statuses': list(STAGE_STATUSES),
        'states': {'live': list(LIVE_STATES), 'terminal': list(TERMINAL_STATES),
                   'labels': dict(STATE_LABELS)},
        'reasons': dict(REASON_LABELS),
        'events': EVENTS.as_list(),
    }
