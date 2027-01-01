#!/usr/bin/env python3
"""
Housekeeping: deleting kept versions, and finishing what a restart cut short.

    delete()            an admin deletes versions on the Backups page
    auto_delete()       the saved rule removes old versions
    pickup()            leftovers of an ended copy are filed or put back
    rebuild_index()     the index is rewritten from the Backups folder
    start()             what the engine does when DragonCP starts

Deleting is the one thing here with no way back, so every deletion says which
rule or which admin chose it, version by version.

Nothing in this file acts in test mode. The test server and production share
one Backups folder, and the test server must never tidy, delete or file
anything in it.
"""

import logging
import os
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from activity_log import record as activity
from actor import AUTO_BACKUP, AUTO_RETENTION, Actor, acting_as, current_actor
from env_flags import test_mode_enabled
from models.backup_run import ITEM_DONE
from security import validate_relative_path
from services import records
from services.backups import files as file_facts
from services.backups.identity import episodes_in_name, is_media
from services.backups.indexer import GONE, HOLDS, UNKNOWN
from services.backups.layout import BackupPathNotConfigured, recently_touched, utc_now
from services.backups.reporting import summarise, summary_line
from services.backups.retention import MAX_KEEP, MIN_KEEP

from services.explore.identity import EpisodeKey
from services.sizes import size_words

from . import stages as S
from services.sync_engine.replacements import _EXTRA_FOLDERS, _is_extra
from telemetry import carry

from .index import LINK_OFFLINE
from .intake import _MOVIE_EXTRA, ASIDE, KEEP, _move_name
from .swap import ALL_MOVED, NotYet

logger = logging.getLogger(__name__)

REMOVE = 'remove'
PUT_BACK = 'put_back'

RULE_KEEP = 'keep'
RULE_MAX_AGE = 'max_age'
RULE_EXTRAS = 'extras_age'
RULE_UNSORTED = 'unidentified_age'
RULE_CAP = 'storage_cap'

#: What a version counts as when "keep the N newest" counts the newer ones.
HOLDS_VIDEO = 'video'

#: How far ahead the auto-delete queue looks, at most.
QUEUE_MAX_DAYS = 90


def _counts_as(names: Sequence[str], movie: bool = False, empty: Sequence[str] = ()) -> str:
    """
    What a version is a copy of, from the files in its folder.

    A version with the movie or the episode itself is a copy of it. A
    trailer, a sample or another extra is a video too, and is not: kept on
    its own it counts only against the same kind of extra. A version with no
    video is a copy of its side files, told apart by what those are: a kept
    English subtitle is not a newer copy of a kept info file. An `empty`
    video has nothing to play in it and is counted as a side file.
    """
    videos = [name for name in names
              if is_media(os.path.basename(name)) and name not in empty]
    if any(not _extra_video(name, movie) for name in videos):
        return HOLDS_VIDEO
    if videos:
        return 'extras:' + '|'.join(sorted({_extra_tag(name) for name in videos}))
    return 'files:' + '|'.join(sorted({_tail(os.path.basename(name)) for name in names}))


def _extra_video(name: str, movie: bool) -> bool:
    """
    Whether a video is an extra and not the movie or the episode: by the
    names Jellyfin uses (the Sync Engine's own test), and for a movie also by
    the looser test the engine uses to tell a movie from what sits beside it.
    An episode's title may end in such a word, so there only the strict test.
    """
    if _is_extra(name):
        return True
    stem = os.path.splitext(os.path.basename(name))[0]
    return movie and bool(_MOVIE_EXTRA.search(stem))


def _extra_tag(name: str) -> str:
    """Which kind of extra a video is: `trailer`, `sample`, or its folder."""
    folders = [part.lower() for part in name.split('/')[:-1] if part.lower() in _EXTRA_FOLDERS]
    if folders:
        return folders[-1]
    stem = os.path.splitext(os.path.basename(name))[0].lower()
    found = _MOVIE_EXTRA.search(stem)
    return found.group(1).lower() if found else stem.rsplit('-', 1)[-1]


def _tail(name: str) -> str:
    """
    The end of a side file's name that says what it is: `en.forced.srt`,
    `nfo`, `jpg`. The part before it changes with the video it sits beside.
    """
    kept: List[str] = []
    for part in reversed(name.lower().split('.')[1:]):
        if len(kept) == 4 or len(part) > 8 or not part.replace('-', '').isalpha():
            break
        kept.append(part)
    return '.'.join(reversed(kept)) or name.lower()

#: The settings of the auto-delete rule beyond "keep N" and the grace period.
#: 0 means "off" for every one of them, which is how they start.
RULE_SETTINGS = {
    'keep_movies': ('BACKUP_RETENTION_KEEP_MOVIES', 0, MAX_KEEP),
    'keep_shows': ('BACKUP_RETENTION_KEEP_SHOWS', 0, MAX_KEEP),
    'keep_anime': ('BACKUP_RETENTION_KEEP_ANIME', 0, MAX_KEEP),
    'max_age_days': ('BACKUP_RETENTION_MAX_AGE_DAYS', 0, 3650),
    'extras_days': ('BACKUP_RETENTION_EXTRAS_DAYS', 0, 3650),
    'unidentified_days': ('BACKUP_RETENTION_UNSORTED_DAYS', 0, 3650),
    'max_gb': ('BACKUP_RETENTION_MAX_GB', 0, 1_000_000),
}
DAILY_SETTING = 'BACKUP_RETENTION_DAILY'

PICKUP_JOB = 'backup_pickup'
CHECK_JOB = 'backup_index_check'
DAILY_JOB = 'backup_auto_delete'


def _when(text: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat((text or '').replace('Z', '+00:00'))
    except ValueError:
        return None


class HousekeepingMixin:
    """Deleting and tidying."""

    # --------------------------------------------------------------- the rule

    def auto_delete_rule(self, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The saved auto-delete rule, with each part explained in a sentence."""
        policy = self.retention
        rule: Dict[str, Any] = {'enabled': policy.enabled(), 'keep': policy.keep(),
                                'grace_hours': policy.grace_hours()}
        for name, (key, low, high) in RULE_SETTINGS.items():
            try:
                rule[name] = max(low, min(high, int(str(self.setting(key, 0)).strip())))
            except (TypeError, ValueError):
                rule[name] = 0
        rule['daily'] = str(self.setting(DAILY_SETTING, 'false')).strip().lower() in (
            '1', 'true', 'yes', 'on')
        for name, value in (overrides or {}).items():
            if value is None or name not in rule:
                continue
            if name in ('enabled', 'daily'):
                rule[name] = bool(value)
            elif name == 'keep':
                rule[name] = max(MIN_KEEP, min(MAX_KEEP, int(value)))
            elif name == 'grace_hours':
                rule[name] = max(0, min(24 * 30, int(value)))
            else:
                _key, low, high = RULE_SETTINGS[name]
                rule[name] = max(low, min(high, int(value)))
        rule['editable'] = self.settings is not None and hasattr(self.settings, 'set_many')
        rule['in_words'] = self._rule_in_words(rule)
        return rule

    @staticmethod
    def _rule_in_words(rule: Dict[str, Any]) -> List[str]:
        keep, grace = rule['keep'], rule['grace_hours']
        if not rule['enabled']:
            return ['Auto-delete is off. Nothing is ever removed on its own.']
        if grace and grace % 24 == 0:
            days = grace // 24
            grace_text = f"{days} day{'' if days == 1 else 's'} ({grace} hours)"
        else:
            grace_text = f"{grace} hour{'' if grace == 1 else 's'}"
        lines = [
            f"Keeps the {keep} newest backup{'' if keep == 1 else 's'} per movie "
            f"and episode. Example: once an item has {keep + 1} backups, the oldest "
            f"is removed.",
            (f"Never removes a backup younger than {grace_text}, "
             f"protecting recent upgrades from premature cleanup."
             if grace else 'No grace period: excess backups can be removed immediately.'),
            'Never removes a pinned backup, or one an active Undo still needs.',
        ]
        for library, word in (('movies', 'movies'), ('shows', 'TV shows'), ('anime', 'anime')):
            if rule[f"keep_{library}"]:
                lines.append(f"For {word} it keeps {rule[f'keep_{library}']} instead of {keep}.")
        if rule['max_age_days']:
            lines.append(f"Removes any version older than {rule['max_age_days']} days, even "
                         f"the last one kept of a file.")
        if rule['extras_days']:
            lines.append(f"Removes kept artwork and info files older than "
                         f"{rule['extras_days']} days.")
        if rule['unidentified_days']:
            lines.append(f"Removes unidentified files older than "
                         f"{rule['unidentified_days']} days.")
        if rule['max_gb']:
            lines.append(f"Keeps Backups under {rule['max_gb']} GB: when it is over, the "
                         f"oldest versions go first, but never the newest one of a file, "
                         f"and never artwork, info or unidentified files.")
        lines.append('Runs after a sync or Explore backup'
                     + (', and once every 24 hours.' if rule['daily'] else ' (daily run is off).'))
        return lines

    def save_auto_delete(self, **values) -> Dict[str, Any]:
        """Save the rule. Unknown names are ignored; numbers are clamped by the settings."""
        if self.settings is None or not hasattr(self.settings, 'set_many'):
            raise RuntimeError('No settings store is available, so the rule can only be '
                               'changed in the environment file')
        payload: Dict[str, Any] = {}
        if values.get('keep') is not None:
            payload['BACKUP_RETENTION_KEEP'] = values['keep']
        if values.get('grace_hours') is not None:
            payload['BACKUP_RETENTION_GRACE_HOURS'] = values['grace_hours']
        if values.get('enabled') is not None:
            payload['BACKUP_RETENTION_ENABLED'] = bool(values['enabled'])
        if values.get('daily') is not None:
            payload[DAILY_SETTING] = bool(values['daily'])
        for name, (key, _low, _high) in RULE_SETTINGS.items():
            if values.get(name) is not None:
                payload[key] = values[name]
        if payload:
            _saved, refused, errors = self.settings.set_many(payload)
            if errors:
                raise ValueError('; '.join(errors))
            if refused:
                raise RuntimeError(f"Not writable here: {', '.join(sorted(refused))}")
        return self.auto_delete_rule()

    def _select_by_rule(self, rule: Dict[str, Any], at: Optional[datetime] = None,
                        held: Optional[Dict[str, Tuple[str, Optional[str]]]] = None,
                        only: Optional[Sequence[str]] = None,
                        coming: Optional[Dict[Tuple[str, str], int]] = None,
                        coming_bytes: int = 0
                        ) -> List[Dict[str, Any]]:
        """
        The versions the rule removes, each with the part of the rule that chose it.

        Reads only. A version is never chosen when it is pinned, when an Undo
        still needs it, or (for the count and the size limit) when it is
        younger than the grace period.

        "Newer versions" are counted like for like, by what each folder holds
        on disk now (`_held`). A video is pushed out only by newer versions
        that hold a video for the same movie or episode; a subtitle, an info
        file or a picture kept on its own never counts against a video, and
        is itself pushed out only by newer versions of the same kind of file.

        `at` asks what the rule would choose at a later moment if nothing in
        Backups changed until then (the queue on the Backups page). `held`
        carries what each folder holds from one such question to the next, so
        the disk is read once. Each choice says since when it holds (`since`).

        `coming` asks "and if these arrived": how many newer versions to count
        on top, per movie or episode and what they hold. `coming_bytes` is
        their size, for the size limit.

        `only` names the versions that may be chosen (an admin's selection).
        Every version is still counted, so "N newer ones exist" means the
        same thing whether or not the newer ones were selected.
        """
        allowed = None if only is None else set(only)
        coming = coming or {}
        now = at or utc_now()
        young = now - timedelta(hours=rule['grace_hours'])
        # The disk has the last word. Only a version whose folder was read
        # and holds a file counts: an index entry with no folder, or with an
        # emptied one, holds nothing, and letting it fill one of the "keep N"
        # places would push out a version that does exist.
        rows, unread = [], []
        like: Dict[str, str] = {}
        kept_files = self.captures.all_files()
        for row in self.captures.recent(limit=1_000_000):
            if (row.get('status') or 'present') != 'present':
                continue
            if held is not None and row['capture_id'] in held:
                state, holds = held[row['capture_id']]
            else:
                state, holds = self._held(row, kept_files.get(row['capture_id'], []))
                if held is not None:
                    held[row['capture_id']] = (state, holds)
            if state == HOLDS:
                rows.append(row)
                like[row['capture_id']] = holds
            elif state == UNKNOWN:
                unread.append(row)
        slot_keys = self.captures.all_slot_keys()
        # A version that could not be read may be the newest one or the only
        # good one. Nothing of its movie or episode is removed until it can
        # be read again.
        unsure = {key for row in unread
                  for key in self._count_keys(
                      row, [key for key in [*(slot_keys.get(row['capture_id']) or []),
                                            row.get('slot_key')] if key])}
        # Counted per title and episode, by the title table's id when the
        # version has one. The slot key is built from the folder name, so a
        # title that was renamed has its older versions under another key;
        # counted by name, each half would keep its own N.
        keys = {row['capture_id']: self._count_keys(row, slot_keys.get(row['capture_id']))
                for row in rows}
        # Ranked among its own kind only: (movie or episode, what it holds).
        ranked = {capture_id: [(key, like[capture_id]) for key in mine]
                  for capture_id, mine in keys.items()}
        by_slot: Dict[Tuple[str, str], List[str]] = {}
        for row in rows:                               # newest first
            if row.get('kind') == 'slot':
                for key in ranked.get(row['capture_id']) or []:
                    by_slot.setdefault(key, []).append(row['capture_id'])
        rank = {key: {capture_id: index for index, capture_id in enumerate(ids)}
                for key, ids in by_slot.items()}

        chosen: Dict[str, Dict[str, Any]] = {}

        def may_go(row: Dict[str, Any]) -> bool:
            return (not row.get('pinned') and row['capture_id'] not in chosen
                    and (allowed is None or row['capture_id'] in allowed)
                    and not unsure.intersection(keys.get(row['capture_id']) or ())
                    and not self._undo_needs(row))

        def age_days(row: Dict[str, Any]) -> float:
            when = _when(row.get('captured_at'))
            return (now - when).total_seconds() / 86400 if when else 0.0

        def older_than_grace(row: Dict[str, Any]) -> bool:
            when = _when(row.get('captured_at'))
            return when is not None and when < young

        def past(row: Dict[str, Any], days: float = 0) -> Optional[datetime]:
            """When the grace period (and an age of `days`) is over for a version."""
            when = _when(row.get('captured_at'))
            return when and when + max(timedelta(hours=rule['grace_hours']),
                                       timedelta(days=days))

        def choose(row: Dict[str, Any], rule_id: str, why: str, need: int = 0,
                   since: Optional[datetime] = None) -> None:
            # What the choice rests on: the newer versions of the same movie
            # or episode, per key, and how many of them must still be there
            # when its turn to be removed comes (`_newer_gone`).
            mine = ranked.get(row['capture_id']) or []
            chosen[row['capture_id']] = {
                'capture': row, 'rule': rule_id, 'why': why, 'need': need if mine else 0,
                'like': like.get(row['capture_id']), 'since': since,
                'newer': [by_slot[key][:rank[key][row['capture_id']]] for key in mine
                          if row['capture_id'] in rank.get(key, {})]}

        for row in rows:
            if row.get('kind') != 'slot' or not older_than_grace(row):
                continue
            mine = ranked.get(row['capture_id']) or []
            keep = rule.get(f"keep_{row.get('library')}") or rule['keep']
            # A double episode sits in two slots. It goes only when it has
            # fallen out of the newest N in every one of them.
            if mine and all(rank[key][row['capture_id']] + coming.get(key, 0) >= keep
                            for key in mine) and may_go(row):
                thing = 'movie' if row.get('library') == 'movies' else 'episode'
                what = ('of this one' if like[row['capture_id']] == HOLDS_VIDEO
                        else 'holding the same kind of file')
                choose(row, RULE_KEEP,
                       f"Keep the {keep} newest versions of each {thing}: {keep} newer "
                       f"version{'' if keep == 1 else 's'} {what} exist.", need=keep,
                       since=past(row))

        for days, kinds, rule_id, what in (
                (rule['max_age_days'], ('slot', 'extras', 'unsorted'), RULE_MAX_AGE, 'versions'),
                (rule['extras_days'], ('extras',), RULE_EXTRAS, 'artwork and info files'),
                (rule['unidentified_days'], ('unsorted',), RULE_UNSORTED, 'unidentified files')):
            if not days:
                continue
            for row in rows:
                # The grace period holds for every part of the rule: nothing
                # younger than it is removed, whatever the age limit says.
                if row.get('kind') in kinds and age_days(row) > days \
                        and older_than_grace(row) and may_go(row):
                    choose(row, rule_id, f"Remove {what} older than {days} days: this one "
                                         f"is {int(age_days(row))} days old.",
                           since=past(row, days))

        if rule['max_gb']:
            limit = rule['max_gb'] * 1024 ** 3
            total = sum(row.get('total_size') or 0 for row in rows
                        if row['capture_id'] not in chosen) + coming_bytes
            for row in reversed(rows):                 # oldest first
                if total <= limit:
                    break
                if not older_than_grace(row) or not may_go(row):
                    continue
                mine = ranked.get(row['capture_id']) or []
                # Artwork, info files and unidentified files belong to no
                # episode, so each one is the only copy of itself: the size
                # limit never takes them. Their own age rules do.
                if not mine or any(rank[key][row['capture_id']] + coming.get(key, 0) == 0
                                   for key in mine):
                    continue                           # the newest version of a file stays
                choose(row, RULE_CAP, f"Keep Backups under {rule['max_gb']} GB: this is the "
                                      f"oldest version that is not the newest of its file.",
                       need=1, since=past(row))
                total -= row.get('total_size') or 0

        return sorted(chosen.values(), key=lambda entry: entry['capture'].get('captured_at') or '')

    def _held(self, row: Dict[str, Any],
              files: Optional[Sequence[Dict[str, Any]]] = None) -> Tuple[str, Optional[str]]:
        """
        What a version's folder holds on disk right now: the folder's state,
        and what the version counts as for "keep the N newest".

        Read from the disk, not from the index: a version whose video is gone
        and whose subtitle is still there is no longer a copy of the video,
        whatever its index row says.

        A video counts as the video only when it is the file that was kept:
        under the name the index has for it, with the size the index has for
        it, and not empty. A video that was renamed, cut short or swapped
        inside the folder is something nobody has looked at, so the version is
        not read (`UNKNOWN`): it pushes nothing out, and nothing of its movie
        or episode is removed until "Check now" has put the list right.
        """
        state = self.indexer.folder_state(row.get('capture_path'))
        if state != HOLDS:
            return state, None
        names, readable = file_facts.read_version(self._folder_of(row))
        if not readable or not names:
            return UNKNOWN, None            # it changed between the two looks
        if files is None:
            files = self.captures.files(row['capture_id'])
        listed = {entry['relative_path']: entry.get('file_size') for entry in files}
        movie = row.get('library') == 'movies'
        season, episode = row.get('season_number'), row.get('episode_number')
        empty = set()
        for name, full in names:
            if not is_media(os.path.basename(name)) or _extra_video(name, movie):
                continue
            if not movie and row.get('kind') == 'slot' and episode is not None:
                # Filed under one episode and named as another: somebody
                # renamed it in here, and nobody can tell which one it is.
                # It is a copy of neither until an admin has looked.
                named = episodes_in_name(os.path.basename(name), season)
                if named and not any((key.season, key.episode) == (season, episode)
                                     for key in named):
                    return UNKNOWN, None
            try:
                size = os.path.getsize(full)
            except OSError:
                return UNKNOWN, None
            if name not in listed or listed[name] != size:
                return UNKNOWN, None        # not the file that was kept
            if not size:
                empty.add(name)             # nothing to play in it
        return HOLDS, _counts_as([name for name, _full in names], movie=movie, empty=empty)

    def _folder_of(self, row: Dict[str, Any]) -> str:
        try:
            return self.layout.absolute(row.get('capture_path') or '')
        except Exception:  # noqa: BLE001 - outside the Backups folder: not there
            return ''

    @staticmethod
    def _count_keys(row: Dict[str, Any], slot_keys: Optional[Sequence[str]]) -> List[str]:
        """The keys a version is counted under for "keep the N newest"."""
        from models.backup_capture import _episode_from_slot_key
        title_id = row.get('media_title_id')
        if title_id is None:
            return list(slot_keys or [])
        counted = []
        for key in slot_keys or []:
            season, episode = _episode_from_slot_key(key)
            where = 'movie' if episode is None else f"S{season:02d}E{episode:02d}"
            counted.append(f"title:{title_id}|{where}")
        return list(dict.fromkeys(counted))

    def _undo_needs(self, row: Dict[str, Any]) -> bool:
        """Whether an Undo that is still on offer would need this version."""
        if row.get('reason') != S.REASON_RESTORE or not row.get('run_id'):
            return False
        run = self.store.get(row['run_id'])
        return bool(run) and run.get('kind') == S.RESTORE and \
            bool(self.undo_state(run).get('available'))

    def auto_delete_preview(self, only: Optional[Sequence[str]] = None,
                            **overrides) -> Dict[str, Any]:
        """What the rule (as saved, or as given) would remove right now."""
        rule = self.auto_delete_rule(overrides)
        chosen = self._select_by_rule(dict(rule, enabled=True), only=only)
        candidates = [dict(self._describe_choice(entry), rule=entry['rule'], why=entry['why'])
                      for entry in chosen]
        by_rule: Dict[str, Dict[str, int]] = {}
        for entry in candidates:
            tally = by_rule.setdefault(entry['rule'], {'count': 0, 'size': 0})
            tally['count'] += 1
            tally['size'] += entry['total_size']
        return {'rule': rule, 'keep': rule['keep'], 'grace_hours': rule['grace_hours'],
                'applied': False, 'candidates': candidates,
                'candidate_count': len(candidates),
                'candidate_size': sum(c['total_size'] for c in candidates),
                'by_rule': by_rule, 'test_mode': test_mode_enabled()}

    # ------------------------------------------- keep the newest N, by hand

    @staticmethod
    def _keep_newest_rule(keep: int) -> Dict[str, int]:
        """The rule an admin's "keep the newest N" runs: that count and nothing else."""
        return {'keep': keep, 'grace_hours': 0, 'keep_movies': 0, 'keep_shows': 0,
                'keep_anime': 0, 'max_age_days': 0, 'extras_days': 0, 'unidentified_days': 0,
                'max_gb': 0}

    def keep_newest_preview(self, capture_ids: Sequence[str], keep: int) -> Dict[str, Any]:
        """
        What "keep the newest N" would delete out of an admin's selection.

        It is the auto-delete count run once, by hand, over the chosen
        versions only, so every protection of the rule holds: a pinned
        version and one an Undo still needs stay; versions are counted per
        movie and episode by the title itself, like for like, from what each
        folder holds on disk; a file with several episodes goes only when
        every one of them has N newer copies. The grace period does not
        apply: the admin chose these. Reads only.
        """
        ids = [i for i in dict.fromkeys(capture_ids or []) if isinstance(i, str) and i]
        preview = self.auto_delete_preview(only=ids, **self._keep_newest_rule(keep))
        going = {entry['capture_id'] for entry in preview['candidates']}
        return {'keep': preview['keep'], 'selected': len(ids),
                'candidates': preview['candidates'],
                'candidate_count': preview['candidate_count'],
                'candidate_size': preview['candidate_size'],
                'staying': len([i for i in ids if i not in going]),
                'test_mode': test_mode_enabled()}

    def keep_newest(self, capture_ids: Sequence[str], keep: int, approved: Sequence[str],
                    actor: Optional[Actor] = None) -> Dict[str, Any]:
        """
        Delete what `keep_newest_preview` listed. `approved` is that list:
        only a version that is in it, in the selection, and still chosen now
        is removed, and each is counted again on disk as its turn comes.
        """
        ids = [i for i in dict.fromkeys(capture_ids or []) if isinstance(i, str) and i]
        return self.auto_delete(
            trigger=f"by an admin: keep the newest {int(keep)} of a selection", by_hand=True,
            actor=actor, approved=list(approved or []), only=ids,
            **self._keep_newest_rule(keep))

    def auto_delete_queue(self, days: int = 7) -> Dict[str, Any]:
        """
        What the saved rule removes on its next run, and what it would remove
        within `days` if nothing in Backups changed until then.

        Reads only, and is the rule's own answer: the same choice the run
        makes (pins, an Undo still on offer, what each folder holds on disk,
        like for like, every episode of a double episode, the size limit).
        The screen shows this list; it does not work one out for itself.
        """
        rule = self.auto_delete_rule()
        days = max(0, min(int(days or 0), QUEUE_MAX_DAYS))
        now = utc_now()
        held: Dict[str, Tuple[str, Optional[str]]] = {}
        asked = dict(rule, enabled=True)
        due = self._select_by_rule(asked, at=now, held=held)
        due_ids = {entry['capture']['capture_id'] for entry in due}
        later = [entry for entry in
                 (self._select_by_rule(asked, at=now + timedelta(days=days), held=held)
                  if days else [])
                 if entry['capture']['capture_id'] not in due_ids]
        rows = {row['capture_id']: self._index_row(row, files, link)
                for row, files, link in self._linked_versions()}

        def line(entry: Dict[str, Any], due_now: bool) -> Optional[Dict[str, Any]]:
            version = rows.get(entry['capture']['capture_id'])
            if version is None:
                return None
            since = entry.get('since')
            if not due_now and (since is None or since <= now):
                since = now + timedelta(minutes=1)     # not yet, whatever the sum says
            return {'version': version, 'rule': entry['rule'], 'why': entry['why'],
                    'due_now': due_now,
                    'eligible_at': since.isoformat().replace('+00:00', 'Z') if since else None}

        items = [found for found in
                 [line(entry, True) for entry in due] + [line(entry, False) for entry in later]
                 if found]
        items.sort(key=lambda item: (not item['due_now'], item['eligible_at'] or '',
                                     item['version'].get('captured_at') or ''))
        due_count = sum(1 for item in items if item['due_now'])
        return {'rule': rule, 'days': days, 'items': items, 'due_now_count': due_count,
                'soon_count': len(items) - due_count,
                'total_size': sum(item['version'].get('total_size') or 0 for item in items),
                'test_mode': test_mode_enabled()}

    def _describe_choice(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        row = entry['capture']
        return {'capture_id': row['capture_id'], 'slot_key': row.get('slot_key') or '',
                'display': self.version_display(row), 'captured_at': row.get('captured_at') or '',
                'total_size': row.get('total_size') or 0, 'kind': row.get('kind'),
                'capture_path': row.get('capture_path') or ''}

    # ------------------------------------------------------------ auto-delete

    def auto_delete(self, trigger: str = 'after a sync', parent_run_id: Optional[str] = None,
                    actor: Optional[Actor] = None, by_hand: bool = False,
                    approved: Optional[Sequence[str]] = None,
                    only: Optional[Sequence[str]] = None,
                    **overrides) -> Dict[str, Any]:
        """
        Apply the auto-delete rule.

        Started by a sync that kept something, by the daily clock, or by an
        admin pressing "Run now" (`by_hand`, which runs it even when the rule
        is switched off). It names itself in Activity, not the person whose
        sync happened to start it.

        `approved` is the list an admin saw in the preview. The rule is
        worked out again, and only a version that is both in that list and
        still chosen is removed. What the rule chooses now and the admin did
        not see comes back in `not_previewed`, untouched: a version that
        arrived or aged between the preview and the click is never deleted
        on the strength of a list that did not show it.
        """
        out: Dict[str, Any] = {'ran': False, 'why': '', 'run_id': None, 'deleted': [],
                               'deleted_items': [], 'deleted_count': 0, 'reclaimed': 0,
                               'errors': [], 'applied': False, 'not_previewed': [],
                               'no_longer_chosen': []}
        if not self.is_configured():
            out['why'] = 'Backups has no folder set'
            return out
        if test_mode_enabled():
            out['why'] = 'test mode: the Backups folder is shared, so nothing is deleted'
            return out
        base = self.layout.base_or_none()
        if not base or not os.path.isdir(base):
            # Offline is not empty. With no folder to look at, nothing can be
            # judged and nothing is "deleted" from the index either.
            out['why'] = 'the Backups folder cannot be read right now'
            return out
        rule = self.auto_delete_rule(overrides)
        out.update(rule=rule, keep=rule['keep'], grace_hours=rule['grace_hours'])
        if not rule['enabled'] and not by_hand:
            out['why'] = 'auto-delete is switched off'
            return out
        chosen = self._select_by_rule(dict(rule, enabled=True), only=only)
        out.update(ran=True, applied=True)
        if approved is not None:
            seen = set(approved)
            now = {entry['capture']['capture_id'] for entry in chosen}
            out['not_previewed'] = sorted(now - seen)
            out['no_longer_chosen'] = sorted(seen - now)
            chosen = [entry for entry in chosen if entry['capture']['capture_id'] in seen]
            if not chosen:
                out['why'] = ('nothing in the list you saw is chosen by the rule any more'
                              if seen else 'the list to remove was empty')
                return out
        if not chosen:
            out['why'] = 'nothing is old enough to remove'
            return out

        who = actor if (by_hand and actor is not None) else AUTO_RETENTION
        handle = self._open(
            S.AUTO_DELETE, f"Auto-delete ({trigger})",
            f"Auto-delete started {trigger}. The rule selects "
            f"{self._plural(len(chosen), 'version')}.",
            actor=who, parent_run_id=parent_run_id,
            options={'trigger': trigger, 'rule': {k: v for k, v in rule.items()
                                                  if k != 'in_words'}})
        result = self._remove_versions(
            handle, chosen, 'guard.rule',
            'The rule is on' + ('' if rule['enabled'] else ' for this one run, by an admin')
            + f": {rule['in_words'][0]}")
        out.update(result, run_id=handle.id)
        if result['deleted']:
            named = summary_line(result['deleted_items'])
            freed = size_words(result['reclaimed'])
            with acting_as(who):
                activity('backup.retention_apply',
                         f"Auto-delete removed {len(result['deleted'])} old version(s) "
                         f"({named}), freeing {freed}",
                         target_type='backup_capture',
                         detail=summarise(result['deleted_items'], automatic=not by_hand,
                                          reclaimed=result['reclaimed'],
                                          extra={'keep': rule['keep'],
                                                 'grace_hours': rule['grace_hours'],
                                                 'trigger': trigger, 'backup_run': handle.id}))
            logger.info(f"Auto-delete removed {len(result['deleted'])} old version(s) "
                  f"({named}), freeing {freed}")
            self._socket('backup_retention', {
                'deleted': len(result['deleted']), 'reclaimed': result['reclaimed'],
                'items': result['deleted_items'][:10], 'summary': named, 'run_id': handle.id})
            if not by_hand:
                self.backups._notify_deleted(result['deleted_items'], result['reclaimed'])
        return out

    def _socket(self, event: str, payload: Dict[str, Any]) -> None:
        if self.socketio is None:
            return
        try:
            self.socketio.emit(event, payload)
        except Exception:  # noqa: BLE001 - a missed socket event is not a failure
            pass

    # ---------------------------------------------------------- manual delete

    def delete(self, capture_ids: Optional[Sequence[str]] = None,
               include_pinned: bool = False,
               actor: Optional[Actor] = None,
               seen_links: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """
        Delete kept versions because an admin chose them.

        A version whose library cannot be read right now is held back,
        whoever asks (`_remove_versions`).

        `seen_links` is what the screen said about each version when the
        admin chose it (`{version id: link state}`). A version whose link has
        changed since, say from "same as the library file" to "the library
        has no file", is held back: the reason it was offered is gone. Every
        delete an admin makes by id from a screen carries it (the routes
        insist).

        Versions are named by id, always: there is no "everything of a
        kind" here, so nothing is deleted that no screen showed. Unidentified
        files are versions like any other and go the same way. Pinned
        versions are held back unless `include_pinned`, and how many were
        held back is reported. Clearing episodes down to their newest N is
        not done here: that is `keep_newest`, which counts as auto-delete
        counts and has its protections.
        """
        ids = list(capture_ids or [])
        selected, skipped_pinned = self.backups._select_for_delete(ids or None, include_pinned)
        out: Dict[str, Any] = {'deleted': [], 'deleted_items': [], 'deleted_count': 0,
                               'reclaimed': 0, 'skipped_pinned': skipped_pinned,
                               'errors': [], 'held_back': [], 'run_id': None,
                               'rehearsed': False}
        if not selected:
            return out
        label = (self.version_display(selected[0]) if len(selected) == 1
                 else f"{len(selected)} versions")
        handle = self._open(
            S.MANUAL_DELETE, label,
            f"An admin asked to delete {self._plural(len(selected), 'version')} from Backups.",
            actor=actor or current_actor(),
            options={'include_pinned': bool(include_pinned),
                     'skipped_pinned': skipped_pinned})
        out['run_id'] = handle.id
        chosen = [{'capture': row, 'rule': 'admin', 'why': 'Chosen by an admin.'}
                  for row in selected]
        said = ('An admin chose these versions.'
                + (f" {skipped_pinned} pinned version(s) were held back."
                   if skipped_pinned else ''))
        if handle.rehearsal:
            items = handle.plan(self._removal_items(chosen))
            for item in items:
                handle.left(item, 'test mode: rehearsed, not deleted')
            handle.stage(S.IDENTIFY, S.PASSED, f"{self._plural(len(items), 'version')} chosen.")
            handle.record('guard.test_mode', 'Test mode: nothing is deleted.', records.SKIPPED,
                          'test mode', planned=len(items))
            self._close(handle, S.REHEARSED,
                        'Test mode: nothing was deleted. The Backups folder is shared with '
                        'the live server.')
            out['rehearsed'] = True
            return out
        out.update(self._remove_versions(handle, chosen, 'guard.rule', said, seen_links))
        return out

    def _not_as_listed(self, row: Dict[str, Any]) -> Optional[str]:
        """
        Why a version must not be deleted on the strength of its index row, or
        None. The row is what the admin (or the rule) judged; the folder is
        what would be removed. They have to be the same thing.
        """
        state = self.indexer.folder_state(row.get('capture_path'))
        if state == UNKNOWN:
            return ('Its folder cannot be read in full right now, so it was left alone. '
                    'Try again when the Backups folder is healthy.')
        on_disk = {name for name, _full in file_facts.version_files(self._folder_of(row))}
        if state == HOLDS and on_disk != {
                entry['relative_path'] for entry in self.captures.files(row['capture_id'])}:
            return ('Its folder holds other files than the list shows. Press "Check now" '
                    'on the Backups page, then look at it again.')
        return None

    def _newer_gone(self, entry: Dict[str, Any], run_id: str) -> Optional[str]:
        """
        Why a version the rule chose must stay after all, or None.

        "Keep the N newest" chose it because N newer versions existed. An
        admin's delete, a restore or another sweep may have taken some of them
        since. Counted again here, on the disk, at the moment of removal: a
        newer version that is gone, being deleted or being restored right now
        does not count.
        """
        need = entry.get('need') or 0
        if not need:
            return None
        for newer in entry.get('newer') or []:
            there = 0
            for capture_id in newer:
                with self._swap_lock:
                    busy = self._swapping.get(capture_id, run_id) != run_id
                kept = None if busy else self.captures.get(capture_id)
                # Still there, and still the same kind of thing: a newer
                # version whose video has gone is no copy of the video.
                if kept and self._held(kept) == (HOLDS, entry.get('like')):
                    there += 1
                    if there >= need:
                        break
            if there < need:
                return ('A newer version of it left Backups since it was chosen. The rule '
                        'looks at it again next time.')
        return None

    def _removal_items(self, chosen: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        lines = []
        for entry in chosen:
            row = entry['capture']
            try:
                path = self.layout.absolute(row.get('capture_path') or '')
            except Exception:  # noqa: BLE001 - refused again, with the reason, when deleting
                path = row.get('capture_path') or ''
            lines.append({
                'action': REMOVE, 'from_path': path, 'capture_id': row['capture_id'],
                'library': row.get('library'), 'title': row.get('title'),
                'season_number': row.get('season_number'),
                'episode_number': row.get('episode_number'), 'role': 'version',
                'size': row.get('total_size') or 0,
                'data': {'display': self.version_display(row), 'rule': entry['rule'],
                         'why': entry['why'], 'files': row.get('file_count') or 0,
                         'pinned': bool(row.get('pinned')),
                         'captured_at': row.get('captured_at'), 'reason': row.get('reason')}})
        return lines

    def _remove_versions(self, handle, chosen: Sequence[Dict[str, Any]], guard_event: str,
                         guard_text: str,
                         seen_links: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """
        Identify, Guard, Move, Verify and Finish of a delete, by rule or by hand.

        A version a restore or an undo is working on is never removed: it can
        be the only whole copy while it travels between disks. Nor is one
        whose library cannot be read. Each is listed in `held_back` with the
        reason.
        """
        out: Dict[str, Any] = {'deleted': [], 'deleted_items': [], 'deleted_count': 0,
                               'reclaimed': 0, 'errors': [], 'held_back': []}
        seen_links = dict(seen_links or {})
        handle.stage(S.IDENTIFY, S.RUNNING)
        items = handle.plan(self._removal_items(chosen))
        text = f"{self._plural(len(items), 'version')} selected."
        handle.stage(S.IDENTIFY, S.PASSED, text)
        handle.record('identify.files', text, count=len(items), versions=[
            {'version': i['capture_id'], 'what': i['data']['display'], 'rule': i['data']['rule'],
             'size': i['size']} for i in items][:100])
        handle.stage(S.GUARD, S.PASSED, guard_text)
        handle.record(guard_event, guard_text)

        handle.stage(S.MOVE, S.RUNNING)
        rows = {entry['capture']['capture_id']: entry['capture'] for entry in chosen}
        rests_on = {entry['capture']['capture_id']: entry for entry in chosen}
        for item in items:
            row = rows[item['capture_id']]
            display = item['data']['display']
            why = self._claim([item['capture_id']], handle.id)
            if why is None:
                # Read again now that it is claimed: the choice was made a
                # moment ago, and a pin or a restore since then wins.
                fresh = self.captures.get(item['capture_id'])
                if fresh is None:
                    why = 'It left Backups before its turn came.'
                elif fresh.get('pinned') and not row.get('pinned'):
                    why = 'It was pinned after it was chosen.'
                else:
                    why = self._not_as_listed(fresh) \
                        or self._newer_gone(rests_on[item['capture_id']], handle.id)
                if why is None:
                    # Looked at now, not a few seconds ago: the library may have
                    # gone away since the list was drawn.
                    self.forget_links()
                    now = self.link_of(fresh)
                    if now['state'] == LINK_OFFLINE:
                        # Whatever the list said: with the library unreadable
                        # nobody can tell whether it still has this file, and
                        # this version may be the only copy left.
                        why = ('The library cannot be read right now, so it cannot be '
                               'told whether this is the last copy. Try again when the '
                               'library is back.')
                    elif now['state'] != seen_links.get(item['capture_id'], now['state']):
                        why = (f"It changed since the list was shown. It is now: "
                               f"{now['label'].lower()}. Look at it again before deleting.")
                if why:
                    self._unclaim(handle.id)
            if why:
                out['held_back'].append({'capture_id': item['capture_id'], 'display': display,
                                         'reason': why})
                handle.left(item, why)
                handle.record('move.left', f"Not deleted: {display}. {why}", records.SKIPPED,
                              why, version=item['capture_id'], rule=item['data']['rule'])
                continue
            try:
                # Described first: once the files and the row are gone there is
                # nothing left to read.
                described = self.backups.describe_capture_for_removal(row)
                ok, error, freed_disk = self.backups._remove_capture_files(row)
                if not ok:
                    out['errors'].append(f"{display}: {error}")
                    handle.failed(item, error)
                    handle.record('move.failed', f"Could not delete {display}: {error}",
                                  records.FAILED, error, version=item['capture_id'])
                    continue
                self.captures.delete(item['capture_id'])
            finally:
                self._unclaim(handle.id)
            handle.done(item)
            out['deleted'].append(item['capture_id'])
            out['deleted_items'].append(described)
            if freed_disk:
                out['reclaimed'] += item['size']
            handle.record('move.removed', f"Deleted {display}. {item['data']['why']}",
                          version=item['capture_id'], rule=item['data']['rule'],
                          bytes=item['size'] if freed_disk else 0,
                          captured_at=item['data'].get('captured_at'))
        out['deleted_count'] = len(out['deleted'])
        held = out['held_back']
        held_words = (f"; {len(held)} left alone: {held[0]['reason'].rstrip('.')}"
                      if held else '')
        handle.stage(S.MOVE, S.FAILED if out['errors'] and not out['deleted'] else S.PASSED,
                     f"Deleted {self._plural(len(out['deleted']), 'version')}"
                     + (f", {len(out['errors'])} could not be deleted" if out['errors'] else '')
                     + held_words + '.')
        handle.stage(S.FILE, S.PASSED, 'The index no longer lists them.')
        self._verify(handle, ((item, not os.path.lexists(item['from_path']),
                               'the version is still in the Backups folder')
                              for item in items if item['state'] == ITEM_DONE))
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        if out['errors'] and not out['deleted']:
            state = S.FAILED_STATE
        elif held and not out['deleted']:
            state = S.REFUSED_STATE            # nothing was changed, on purpose
        elif out['errors'] or held:
            state = S.PARTIAL
        else:
            state = S.COMPLETED
        self._close(handle, state,
                    f"Deleted {self._plural(len(out['deleted']), 'version')}, freeing "
                    f"{size_words(out['reclaimed'])}"
                    + (f"; {len(out['errors'])} could not be deleted" if out['errors'] else '')
                    + held_words + '.', out['reclaimed'])
        return out

    # ------------------------------------------------------------------- pins

    def set_pinned(self, capture_id: str, pinned: bool) -> Tuple[bool, str]:
        """
        Pin or unpin a version. A pinned version is never auto-deleted.

        Written into the version's manifest as well as the index, so the pin
        survives a rebuild of the index. Not in test mode: the manifest lives
        in the shared Backups folder.
        """
        row = self.captures.get(capture_id)
        if not row:
            return False, 'This version is no longer in Backups'
        self.captures.update(capture_id, {'pinned': 1 if pinned else 0})
        # The Index tab lists and filters by the pin, and keeps its answer for
        # a few seconds.
        self.forget_links()
        if not test_mode_enabled():
            try:
                path = self.layout.absolute(row['capture_path'])
                manifest = file_facts.read_manifest(path)
                if manifest is not None:
                    manifest['pinned'] = 1 if pinned else 0
                    file_facts.write_manifest(path, manifest)
            except Exception as error:  # noqa: BLE001 - the index holds the pin
                logger.warning(f"Could not write the pin of {capture_id} into its manifest: {error}")
        if test_mode_enabled():
            # Said plainly, because a pin is a promise: this one is kept in the
            # test server's own index and the live server never hears of it.
            return True, ('Pinned on this test server only. The live server does not '
                          'see this pin.' if pinned else 'Unpinned on this test server.')
        return True, 'Pinned' if pinned else 'Unpinned'

    # ---------------------------------------------------------------- rebuild

    def rebuild_index(self, actor: Optional[Actor] = None,
                      accept_empty: bool = False) -> Dict[str, Any]:
        """
        Read the whole Backups folder again and rewrite the index from it.

        A folder that holds none of its own folders while versions are listed
        looks like a disk that is not mounted. Then nothing is done and the
        answer carries `needs_confirm` (how many versions are listed), until
        an admin says the folder really is empty (`accept_empty`).
        """
        handle = self._open(S.REBUILD, 'Backups index',
                            'Asked to rebuild the index from the Backups folder.', actor=actor)
        handle.stage(S.IDENTIFY, S.RUNNING, 'Reading every version folder.')
        try:
            # Test mode changes nothing in the shared folder, so a folder that
            # shares its id with another is reported, not renamed.
            result = self.indexer.rebuild(repair=not test_mode_enabled(),
                                          accept_empty=accept_empty).as_dict()
        except Exception as error:  # noqa: BLE001
            handle.record('file.index', f"The index could not be rebuilt: {error}",
                          records.FAILED, str(error))
            self._close(handle, S.FAILED_STATE, f"The index could not be rebuilt: {error}")
            raise
        if result.get('needs_confirm'):
            why = result['errors'][0]
            handle.stage(S.IDENTIFY, S.PASSED, 'The Backups folder holds none of its folders.')
            handle.stage(S.GUARD, S.FAILED, why)
            handle.record('guard.backups_folder', why, records.SKIPPED, 'looks unmounted',
                          listed=result['needs_confirm'])
            self._close(handle, S.REFUSED_STATE, why)
            return dict(result, run_id=handle.id)
        text = (f"Found {result['indexed']} version(s) holding {result['files']} file(s)"
                + (f"; {result['removed']} stale entr{'y' if result['removed'] == 1 else 'ies'} "
                   f"dropped" if result.get('removed') else '') + '.')
        handle.stage(S.IDENTIFY, S.PASSED, text)
        handle.stage(S.FILE, S.PASSED if not result['errors'] else S.FAILED, text)
        handle.record('file.index', text,
                      records.OK if not result['errors'] else records.FAILED,
                      None if not result['errors'] else result['errors'][0],
                      versions=result['indexed'], files=result['files'],
                      bytes=result['total_size'], removed=result.get('removed'),
                      unidentified=result.get('unsorted'), errors=result['errors'][:20] or None)
        # A version with no manifest comes back without its files' library
        # paths and links; they are worked out again from what the version is.
        self._fill_links(deep=True)
        self.captures.mark_checked(utc_now().isoformat().replace('+00:00', 'Z'))
        handle.stage(S.VERIFY, S.PASSED if not result['errors'] else S.FAILED,
                     'The index now matches the Backups folder.' if not result['errors']
                     else result['errors'][0])
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        self._close(handle, S.COMPLETED if not result['errors'] else S.PARTIAL, text)
        return dict(result, run_id=handle.id)

    # ----------------------------------------------------------------- pickup

    def start(self) -> None:
        """
        What the engine does when DragonCP starts: close the runs the restart
        cut short, check the index against the Backups folder (which also fills
        in the links and, outside test mode, the manifests of older versions),
        and pick up leftovers. The slow parts run on their own thread.

        The folders of a restore or an undo that was cut short are locked here,
        before this returns: the queue starts right after it, and a copy into
        such a folder would be in the way of putting its files back.
        """
        if self._started:
            return
        self._started = True
        self.clear_copy_work()
        # Read now, before any new run can be opened, so a restore asked for
        # in the first second is not mistaken for one the restart interrupted.
        cut_short = self.store.live()
        held = self._hold_interrupted(cut_short)

        def close_runs():
            try:
                self._close_interrupted(cut_short, held)
            finally:
                for handle in held.values():
                    self._release(handle)

        def work():
            for step, name in ((close_runs, 'close runs'),
                               (lambda: self._settle_cut_short(cut_short), 'settle again'),
                               (lambda: self.check(deep=True), 'check the index'),
                               (self.pickup, 'pick up leftovers')):
                try:
                    step()
                except Exception as error:  # noqa: BLE001 - start-up must survive this
                    logger.warning(f"Backup Engine start-up step failed ({name}): {error}")

        threading.Thread(target=carry(work), daemon=True, name='backup-engine-start').start()

    @staticmethod
    def _was_swapping(run: Dict[str, Any]) -> bool:
        """A restore or an undo that may have moved files. Never in test mode."""
        return run['kind'] in (S.RESTORE, S.UNDO) and not run.get('rehearsal') \
            and not test_mode_enabled()

    def _hold_interrupted(self, runs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Lock the folders of every swap that was cut short, ahead of transfers
        that are only queued. Returns the runs that got theirs, by id; the
        others ask again when their turn comes.
        """
        held: Dict[str, Any] = {}
        for run in runs:
            if not self._was_swapping(run):
                continue
            self._put_off.setdefault(run['run_id'], '')
            if (run.get('options') or {}).get(ALL_MOVED):
                continue                       # nothing goes back
            try:
                folders = self._library_folders(self._swap_lines(run['run_id']))
                handle = self._handle_of(run)
                if folders and self._hold(handle, folders, before_queued=True) is None:
                    held[run['run_id']] = handle
            except Exception as error:  # noqa: BLE001 - start-up must survive this
                logger.warning(f"Could not lock the folders of {run['run_id']}: {error}")
        return held

    def _next_in_its_folders(self, run: Dict[str, Any], handle, runs: Sequence[Dict[str, Any]],
                             held: Dict[str, Any]):
        """
        The handle of another cut-short swap that has to work in the folders
        this one holds, or None. A folder has one holder, so the second swap
        could not lock it at the start. It takes the lock over when the first
        lets go; otherwise the queue would start a sync there in between.
        """
        mine = [os.path.normpath(folder) for _hold_id, folder in handle.holds]
        later = False
        for other in runs:
            if other['run_id'] == run['run_id']:
                later = True
                continue
            if not later or other['run_id'] in held or not self._was_swapping(other) \
                    or (other.get('options') or {}).get(ALL_MOVED):
                continue
            try:
                folders = [os.path.normpath(folder) for folder in
                           self._library_folders(self._swap_lines(other['run_id']))]
            except Exception:  # noqa: BLE001 - it asks for its own lock when its turn comes
                continue
            if folders and all(any(folder == top or folder.startswith(top + os.sep)
                                   for top in mine) for folder in folders):
                heir = self._handle_of(other)
                held[other['run_id']] = heir
                return heir
        return None

    def _settle_swap(self, run: Dict[str, Any], handle=None) -> bool:
        """
        Settle one restore or undo that was cut short, and close it. False when
        that is not possible yet: it stays open, keeps its versions from being
        deleted, and the next pickup or start tries again.
        """
        run_id = run['run_id']
        with self._put_off_lock:
            run = self.store.get(run_id) or run
            if run['state'] not in S.LIVE_STATES:
                self._put_off.pop(run_id, None)
                return False
            handle = handle or self._handle_of(run)
            before = self._put_off.setdefault(run_id, '')
            if not before:
                self._say_interrupted(handle, run)
            try:
                said = self.roll_back_interrupted(handle, run)
            except (NotYet, OSError, sqlite3.Error) as error:
                self._release(handle)
                why = str(error)
                if why != before:
                    self._put_off[run_id] = why
                    text = ('Interrupted by a restart, and it cannot be put right yet. '
                            f"{why} It is tried again every six hours and at every start.")
                    handle.record('pickup.put_off', text, records.SKIPPED, why)
                    try:
                        self.store.update(run_id, outcome_message=text)
                    except sqlite3.Error as problem:
                        logger.warning(f"Could not write down why {run_id} waits: {problem}")
                    self._emit(run_id)
                return False
            except Exception as error:  # noqa: BLE001 - the run is closed all the same
                said = (f"Interrupted by a restart, and putting its files back stopped: "
                        f"{error}. Each file below says where it is.")
            if said is not None:
                self._close_surely(handle, S.INTERRUPTED, said)
            self._put_off.pop(run_id, None)
            self._unclaim(run_id)
            return True

    def _settle_put_off(self) -> int:
        """Try again what could not be settled at the start. Returns how many were."""
        settled = 0
        for run_id in list(self._put_off):
            try:
                run = self.store.get(run_id)
                if run and self._settle_swap(run):
                    settled += 1
            except Exception as error:  # noqa: BLE001 - tried again next time
                logger.warning(f"Could not settle {run_id}: {error}")
        return settled

    @staticmethod
    def _say_interrupted(handle, run: Dict[str, Any]) -> None:
        handle.record('pickup.interrupted',
                      f"DragonCP restarted while this was at "
                      f"“{S.BY_ID.get(run.get('current_stage') or S.RECEIVE).label}”. "
                      f"The file list below says how far it got.",
                      records.FAILED, 'restart', stage=run.get('current_stage'))

    def _close_interrupted(self, runs: Sequence[Dict[str, Any]],
                           held: Optional[Dict[str, Any]] = None) -> int:
        """Close runs a restart cut short, and settle the ones waiting for a copy."""
        closed = 0
        held = held if held is not None else {}
        transfers = self.backups.transfer_model
        active = set(getattr(transfers, 'ACTIVE_STATUSES',
                             ('running', 'pending', 'queued', 'paused')))
        # Every version a cut-short swap was moving is taken before the first run
        # is looked at, so no delete can come in between.
        for run in runs:
            if run['kind'] in (S.RESTORE, S.UNDO):
                self._claim([run['run_id'], *{item['capture_id'] for item in
                                              self.store.items(run['run_id'])
                                              if item['capture_id']}], run['run_id'])
        for run in runs:
            if run['state'] == S.WAITING_STATE:
                transfer = transfers.get(run.get('transfer_id')) if transfers else None
                if transfer and transfer.get('status') in active:
                    continue                   # its copy is still to come
                # The copy ended while DragonCP was down. Anything set aside
                # for it goes back, or is filed, exactly as if it had ended now.
                self.settle_transfer(run.get('transfer_id') or '',
                                     (transfer or {}).get('status') or 'failed')
                if (self.store.get(run['run_id']) or {}).get('state') == S.WAITING_STATE:
                    handle = self._handle_of(run)
                    self._close(handle, S.INTERRUPTED,
                                'Its copy is not in the records any more, so nothing was moved.')
                closed += 1
                continue
            # A restore or an undo is whole or nothing: its files go back, or
            # what is missing of its records is written.
            if self._was_swapping(run):
                handle = held.get(run['run_id'])
                if handle is not None and handle.holds:
                    handle.heir = self._next_in_its_folders(run, handle, runs, held)
                closed += self._settle_swap(run, handle)
                if handle is not None and handle.holds:
                    self._release(handle)      # settled or put off: it holds nothing now
                continue
            handle = self._handle_of(run)
            self._say_interrupted(handle, run)
            self._close(handle, S.INTERRUPTED,
                        'Interrupted by a restart. The library was not touched. A file that '
                        'is not listed as done has to be backed up again.'
                        if run['kind'] == S.MANUAL_BACKUP else
                        'Interrupted by a restart. Each file below says whether it moved.')
            self._unclaim(run['run_id'])
            closed += 1
        return closed

    def _settle_cut_short(self, runs: Sequence[Dict[str, Any]]) -> int:
        """
        Finish the keeping a restart stopped half-way.

        Closing such a run says how far it got. It does not move the files it
        had not come to, and no later sync names them again, so without this
        they would stay in the library beside their replacements for good.
        """
        if test_mode_enabled() or not self.is_configured():
            return 0
        for run in runs:
            if run['kind'] == S.TRACK_EDIT and not run.get('rehearsal'):
                try:
                    self._finish_cut_short_edit(run)
                except Exception as error:  # noqa: BLE001 - one edit never stops the rest
                    logger.warning(f"Could not tidy up after the edit {run['run_id']}: {error}")
        return self.finish_cut_short()

    def _finish_cut_short_edit(self, run: Dict[str, Any]) -> None:
        """
        An edit a restart stopped between keeping the original and placing the
        new file. The original is in the library in every case but one: a disk
        without hard links, where it goes back from Backups.
        """
        for item in self.store.items(run['run_id']):
            path = item.get('from_path') or ''
            spare = f"{path}.{run['run_id']}{file_facts.PART_SUFFIX}"
            if os.path.isfile(spare):
                if os.path.lexists(path):
                    os.unlink(spare)            # a second name of the original
                else:
                    os.rename(spare, path)
            if not path or os.path.lexists(path):
                continue
            identity = file_facts.describe(item.get('library') or '',
                                           item.get('library_path') or '')
            if identity.slot is None:
                continue
            parent = self.layout.slot_dir(identity.slot)
            for name in sorted(os.listdir(parent), reverse=True) if os.path.isdir(parent) else ():
                folder = os.path.join(parent, name)
                if (file_facts.read_manifest(folder) or {}).get('run_id') != run['run_id']:
                    continue
                for _relative, kept in file_facts.version_files(folder)[:1]:
                    self._put_original_back(run, item, kept, path)
                break

    def _put_original_back(self, run: Dict[str, Any], item: Dict[str, Any], kept: str,
                           path: str) -> None:
        """Return the original of a cut-short edit, in a run of its own."""
        name = os.path.basename(path)
        handle = self._open(
            S.PICKUP, name, f"A restart stopped an edit of {name} before the new file was in "
                            f"place. Putting the original back.",
            actor=AUTO_BACKUP, parent_run_id=run['run_id'])
        line = self._keep_item(path, PUT_BACK)
        line.update(from_path=kept, to_path=path, size=file_facts.stat_facts(kept)[0])
        planned, = handle.plan([line])
        handle.moving = True
        try:
            file_facts.move_file(kept, path)
        except OSError as error:
            handle.failed(planned, str(error))
            handle.record('move.failed', f"Could not put {name} back: {error}. It is kept at "
                                         f"{kept}.", records.FAILED, str(error))
            self._close_surely(handle, S.FAILED_STATE,
                               f"The original could not be put back. It is kept at {kept}.")
            return
        handle.done(planned)
        handle.record('move.put_back', f"Put the original back: {name}",
                      file=item.get('library_path'))
        folder = os.path.dirname(kept)
        if self._folder_state_of(folder) == GONE:
            shutil.rmtree(folder, ignore_errors=True)       # only its manifest is left
            self.layout.prune_empty_dirs(folder)
        self._close_surely(handle, S.COMPLETED, f"The original of {name} is back.")

    def _copy_from_own_runs(self, transfer_id: str) -> Optional[Dict[str, Any]]:
        """
        The copy a tray belongs to when the transfer table does not know it.

        A download that never reached the queue has no transfer, but the
        engine wrote down what it set aside for it. Only this DragonCP's own
        runs are asked, so a tray of the other one stays unknown.
        """
        run = self.store.latest_for_transfer(transfer_id, [S.EXPLORE, S.SYNC])
        if not run or run['state'] in S.LIVE_STATES or run.get('rehearsal'):
            return None
        options = run.get('options') or {}
        if not options.get('dest_root'):
            return None
        return {'transfer_id': transfer_id, 'dest_path': options['dest_root'],
                'media_type': options.get('media_type')
                or file_facts.media_type_for_library(run.get('library')),
                # Without a transfer nothing says the copy finished.
                'status': options.get('status') or 'failed',
                'folder_name': run.get('label'),
                'explore_files_from': 'its own run' if run['kind'] == S.EXPLORE else None}

    def pickup(self, scheduled: bool = False) -> Dict[str, Any]:
        """
        Find what an ended copy left in its tray, and finish the job.

        First every settle that was cut short is done again, and what an
        Explore download left for a viewer is moved. What is still in a tray
        after that goes back into the library when its copy did not finish and
        its place is still empty. Anything else is filed as a kept version,
        like every other replaced file.

        Never in test mode, and never for a copy this DragonCP does not know
        or one that has not ended.
        """
        out: Dict[str, Any] = {'ok': True, 'trays': 0, 'put_back': 0, 'filed': 0,
                               'not_ours': 0, 'unfinished': 0, 'finished': 0,
                               'summary': 'Nothing was left over.'}
        if test_mode_enabled() or not self.is_configured():
            out['summary'] = ('Test mode: the Backups folder is shared, so nothing is picked up.'
                              if test_mode_enabled() else 'Backups has no folder set.')
            return out
        self._close_late()
        swaps = self._settle_put_off()
        out['finished'] = self.finish_cut_short() + self.finish_left_watched()
        if swaps:
            out['summary'] = f"Settled {self._plural(swaps, 'interrupted restore')}."
        if out['finished']:
            out['summary'] = (f"Finished keeping the old files of {out['finished']} "
                              f"cop{'y' if out['finished'] == 1 else 'ies'}.")
        try:
            root = self.layout.staging_root()
            names = sorted(os.listdir(root))
        except (OSError, BackupPathNotConfigured) as error:
            if isinstance(error, BackupPathNotConfigured):
                out.update(ok=False, summary=str(error))
            return out
        transfers = self.backups.transfer_model
        active = set(getattr(transfers, 'ACTIVE_STATUSES',
                             ('running', 'pending', 'queued', 'paused')))
        ours: List[Tuple[Dict[str, Any], List[str]]] = []
        halves: List[Tuple[Dict[str, Any], List[str]]] = []
        unknown: List[str] = []
        for name in names:
            tray = os.path.join(root, name)
            if not os.path.isdir(tray) or name in self._settling:
                continue
            links, unfinished = self._tray_oddments(name)
            files = self._tray_files(name) + links
            if not files and not unfinished:
                continue
            transfer = (transfers.get(name) if transfers else None) \
                or self._copy_from_own_runs(name)
            if not transfer:
                if files:
                    unknown.append(name)
                continue
            if transfer.get('status') in active or transfer.get('is_simulation'):
                continue
            if scheduled and recently_touched(tray):
                continue
            # Named once, not every six hours: they stay where they are.
            fresh = [rel for rel in unfinished if (name, rel) not in self._told_unfinished]
            if fresh:
                halves.append((transfer, fresh))
            if files:
                ours.append((transfer, files))
        if not ours and not unknown and not halves:
            return out

        handle = self._open(
            S.PICKUP, 'Leftovers of ended copies',
            f"Found leftovers of {len(ours)} ended cop{'y' if len(ours) == 1 else 'ies'}"
            + (f" and {len(unknown)} tray(s) this DragonCP does not know" if unknown else '')
            + '.', actor=AUTO_BACKUP)
        out['run_id'] = handle.id
        try:
            self._pick_up(handle, ours, halves, unknown, out)
        except Exception as error:  # noqa: BLE001 - what is left is found again next time
            out.update(ok=False, summary=f"Stopped by an error: {error}")
            handle.moving = True
            handle.record('move.failed', out['summary'], records.FAILED, str(error))
            self._close_surely(handle, S.FAILED_STATE,
                               f"{out['summary']}. {out['put_back']} file(s) were put back "
                               f"before it; the rest are in the tray or in Backups, and the "
                               f"next pickup goes on from there.")
        return out

    def _pick_up(self, handle, ours: Sequence[Tuple[Dict[str, Any], List[str]]],
                 halves: Sequence[Tuple[Dict[str, Any], List[str]]],
                 unknown: Sequence[str], out: Dict[str, Any]) -> None:
        """The work of one pickup run: name what was found, then finish each tray."""
        for transfer, unfinished in halves:
            out['unfinished'] += len(unfinished)
            handle.record('pickup.leftover',
                          f"Left in the tray, only part of a file: "
                          f"{', '.join(os.path.basename(rel) for rel in unfinished[:5])}",
                          records.SKIPPED, 'only part of a file: never filed, never put back',
                          transfer=transfer['transfer_id'], files=list(unfinished)[:50])
            self._told_unfinished.update((transfer['transfer_id'], rel) for rel in unfinished)
        if unknown:
            out['not_ours'] = len(unknown)
            handle.record('pickup.not_ours',
                          f"Left alone: {len(unknown)} tray(s) of copies not in this "
                          f"DragonCP's records.", records.SKIPPED,
                          'not a copy this DragonCP knows', trays=unknown[:50])
        handle.stage(S.IDENTIFY, S.RUNNING)
        handle.moving = True
        versions: List[Any] = []
        problems: List[str] = []
        total = 0
        for transfer, files in ours:
            out['trays'] += 1
            handle.record('pickup.leftover',
                          f"{self._plural(len(files), 'file')} left by the copy of "
                          f"{transfer.get('folder_name') or transfer['transfer_id']} "
                          f"({transfer.get('status')}).", transfer=transfer['transfer_id'],
                          status=transfer.get('status'), files=files[:50])
            put_back, filed, size, errors = self._pickup_tray(handle, transfer, files)
            out['put_back'] += put_back
            versions.extend(filed)
            total += size
            problems.extend(errors)
        handle.stage(S.IDENTIFY, S.PASSED, f"{out['trays']} tray(s) looked at.")
        handle.stage(S.GUARD, S.PASSED, 'Only copies that have ended, and only ones in the records.')
        handle.stage(S.MOVE, S.FAILED if problems else S.PASSED,
                     f"{out['put_back']} file(s) put back, "
                     f"{sum(len(v.files) for v in versions)} filed as kept versions.")
        tally = {'errors': [], 'files': 0, 'versions': 0, 'bytes': 0, 'unsorted': 0}
        self._index_versions(handle, versions, tally)
        problems.extend(tally['errors'])
        out['filed'] = tally['files']
        self._verify(handle, self._pickup_checks(self.store.items(handle.id)))
        self._tell_kept(handle, versions,
                        f"Files left by a copy that had ended were kept: "
                        f"{self._plural(tally['files'], 'file')}, now restorable", handle.id)
        handle.stage(S.FINISH, S.PASSED, 'Done.')
        out['summary'] = (f"{out['put_back']} file(s) put back, {out['filed']} kept as versions"
                          + (f", {out['unfinished']} unfinished file(s) left in the tray"
                             if out['unfinished'] else '')
                          + (f", {len(problems)} problem(s)" if problems else '') + '.')
        out['ok'] = not problems
        self._close_surely(handle, S.PARTIAL if problems else S.COMPLETED, out['summary'], total)

    def _pickup_tray(self, handle, transfer: Dict[str, Any],
                     files: Sequence[str]) -> Tuple[int, List[Any], int, List[str]]:
        """One tray: put back what has no replacement, file the rest."""
        transfer_id = transfer['transfer_id']
        dest = transfer.get('dest_path') or ''
        tray = self.tray(transfer_id)
        errors: List[str] = []
        # What the run of that copy wrote down about each file it moved itself.
        known: Dict[str, Dict[str, Any]] = {}
        last = self.store.latest_for_transfer(transfer_id, [S.SYNC, S.EXPLORE])
        if last:
            for item in self.store.items(last['run_id']):
                if item.get('to_path'):
                    known[os.path.normpath(item['to_path'])] = item
        put_back = 0
        returned: List[str] = []
        links = set(self._tray_oddments(transfer_id)[0])
        # The copy brought its files in, so what it moved aside is replaced,
        # also when the new file has another name and the old place is empty.
        finished = transfer.get('status') == 'completed'
        lines: Dict[str, Dict[str, Any]] = {}
        for rel in files:
            full = os.path.join(tray, rel)
            home = os.path.join(dest, rel) if dest else ''
            before = known.get(os.path.normpath(full))
            # A file the engine moved after its replacement was proven is a
            # kept version in waiting, wherever its old place stands now.
            replaced = before is not None and before['action'] == KEEP
            if home and not finished and not replaced and not os.path.lexists(home) and (
                    before is None or before['action'] == ASIDE):
                other = self._another_copy(home)
                try:
                    if other is None:
                        _move_name(full, home)
                except OSError:
                    pass                        # its place cannot take it: file it instead
                if other is not None:
                    handle.record('move.left',
                                  f"Not put back: the library already has another file for it, "
                                  f"{os.path.basename(other)}. Kept as a version instead: "
                                  f"{os.path.basename(rel)}", records.SKIPPED,
                                  'the library already has another file for it',
                                  file=rel, transfer=transfer_id)
                elif os.path.lexists(home) and not os.path.lexists(full):
                    put_back += 1
                    returned.append(rel)
                    if before is not None:
                        # The run that set it aside says where it is now.
                        self._handle_of(last).left(
                            before, 'put back later, by the pickup', to_path=None)
                    line = self._keep_item(home, PUT_BACK, data={'rel': rel})
                    line.update(state=ITEM_DONE, from_path=full, to_path=home)
                    handle.plan([line])
                    handle.record('move.put_back',
                                  f"Put back where it was, its replacement never came: "
                                  f"{os.path.basename(rel)}", file=line.get('library_path'),
                                  transfer=transfer_id)
                    continue
            if rel in links:
                self._drop_link(handle, tray, rel)
                continue
            if home:
                lines[os.path.normpath(full)] = self._keep_item(home, KEEP, data={'rel': rel})
        if returned and last and last['state'] not in S.LIVE_STATES:
            self.store.update(last['run_id'], outcome_message=(
                f"{(last.get('outcome_message') or '').rstrip()} Put back later, by the "
                f"pickup: {', '.join(os.path.basename(rel) for rel in returned[:5])}.").strip())
        planned = handle.plan(list(lines.values()))
        by_source = dict(zip(lines.keys(), planned))
        explore = bool(transfer.get('explore_files_from'))
        with self._filing():
            result = self.sorter.sort_transfer(
                transfer, reason=S.REASON_EXPLORE if explore else S.REASON_SYNC,
                keep_fragments=transfer.get('status') in ('failed', 'cancelled'),
                context={'run_id': handle.id, 'origin': S.PICKUP,
                         'title_ref': None, 'actor': AUTO_BACKUP.name},
                keep_unfinished=True)
        errors.extend(result.errors)
        size = 0
        for version in result.captures:
            for kept in version.files:
                size += kept.get('file_size') or 0
                item = by_source.get(os.path.normpath(kept['source']))
                if item is not None:
                    handle.done(item, from_path=kept['source'], to_path=kept['kept_at'],
                                capture_id=version.capture_id, method=kept.get('method'),
                                size=kept.get('file_size'))
            handle.record('move.kept',
                          f"Kept {self._plural(len(version.files), 'file')} left by the copy.",
                          version=version.capture_id, files=len(version.files),
                          bytes=version.total_size, transfer=transfer_id)
        for problem in result.unmoved:
            errors.append(f"{os.path.basename(problem['source'])}: {problem['error']}")
            item = by_source.get(os.path.normpath(problem['source']))
            if item is not None:
                handle.failed(item, problem['error'])
            handle.record('move.failed',
                          f"Could not file {os.path.basename(problem['source'])}: "
                          f"{problem['error']}", records.FAILED, problem['error'])
        return put_back, list(result.captures), size, errors

    @staticmethod
    def _pickup_checks(items: Sequence[Dict[str, Any]]):
        for item in items:
            if item['state'] == ITEM_DONE and item.get('to_path'):
                yield (item, os.path.isfile(item['to_path']),
                       'the file is not where the pickup put it')

    # ------------------------------------------------ what older versions lack

    def _derive_file_paths(self) -> int:
        """
        Work out the library path of files whose version never recorded one.

        A version made before 2.4.6 knows what it is (its library, its title,
        its season and episode) from the folder it sits in, but not the path
        each file had. That path is put together from those facts: the title's
        folder as it is named today, the season's folder as it is spelled on
        disk, and the file's own name. It is the place a restore would put the
        file, written down so the screen can show it beforehand.

        A worked-out path is saved for good, so none is saved on a guess: not
        while the library cannot be read, and not for a file that could have
        come from more than one place. Those wait for the next check.
        """
        derived = 0
        season_folders: Dict[Tuple[str, int, Optional[int]], List[str]] = {}
        title_folders: Dict[str, str] = {}
        online: Dict[str, bool] = {}
        for row in self.captures.files_missing_library_path():
            library, name = row['library'], row['relative_path'].strip('/')
            if not validate_relative_path(name):
                continue
            if library not in online:
                root = self.library_root(library)
                online[library] = bool(root) and self._library_online(root)
            if not online[library]:
                continue
            root = self.library_root(library)
            key = f"{library}/{row.get('media_title_id')}/{row['title']}"
            if key not in title_folders:
                title_folders[key] = self.title_folder(row)
            folder = title_folders[key]
            if not folder:
                continue
            season = row.get('season_number')
            parts = [folder]
            if row['kind'] == 'slot' and library != 'movies' and season is not None:
                spot = (f"{library}/{folder}", int(season), row.get('episode_number'))
                if spot not in season_folders:
                    season_folders[spot] = self._season_place(
                        os.path.join(root, folder), int(season), row.get('episode_number'))
                parts += season_folders[spot]
            is_slot = row['kind'] == 'slot'
            if not is_slot:
                # Artwork and info files sit at the title or inside a season
                # folder, and the version does not say which. When the library
                # holds a file of that name in exactly one place today, that is
                # where this one came from. In two places, nothing says which.
                # With the title's folder away there is no such place to
                # find, and a path saved now would stay wrong when it is back.
                if not os.path.isdir(os.path.join(root, folder)):
                    continue
                holding = self._folder_holding(library, folder, name)
                if holding is None:
                    continue
                parts = [folder] + holding
            self.captures.set_file_facts(
                row['capture_id'], row['relative_path'], '/'.join(parts + [name]),
                file_facts.role_of(name), season if is_slot else None,
                row.get('episode_number') if is_slot else None, path_source='derived')
            derived += 1
        return derived

    def _season_place(self, title_dir: str, season: int,
                      episode: Optional[int]) -> List[str]:
        """
        The folder inside a title where an episode's file belongs: ['Season 01'],
        or [] for a title that keeps its episodes in the title folder itself.

        The season's folder as it is spelled on disk comes first. A library
        that names it another way ("S01"), or has no season folders at all, is
        followed too: the folder that holds a video of this very episode today
        is the place. Only when nothing is found is the usual name used.
        """
        usual = self._season_folder(title_dir, season, None)
        if os.path.isdir(os.path.join(title_dir, usual)) or episode is None:
            return [usual]
        wanted = EpisodeKey(season, int(episode))
        try:
            names = sorted(os.listdir(title_dir))
        except OSError:
            return [usual]
        for below in [''] + [n for n in names if os.path.isdir(os.path.join(title_dir, n))]:
            try:
                inside = os.listdir(os.path.join(title_dir, below))
            except OSError:
                continue
            if any(is_media(n) and wanted in episodes_in_name(n) for n in inside):
                return [below] if below else []
        return [usual]

    def _folder_holding(self, library: str, title_folder: str,
                        name: str) -> Optional[List[str]]:
        """
        The folder inside a title that holds a file of this name today: [] for
        the title folder itself, ['Season 01'] for a season, and None when
        nothing points to one place (two folders hold it, or the title could
        not be read). A file the library holds nowhere is a title-level file:
        that is where artwork and info files of a title live.
        """
        root = self.library_root(library)
        if not root or '/' in name:
            return []
        title_dir = os.path.join(root, title_folder)
        if os.path.isfile(os.path.join(title_dir, name)):
            return []
        if not os.path.isdir(title_dir):
            return []
        try:
            below = sorted(entry for entry in os.listdir(title_dir)
                           if os.path.isdir(os.path.join(title_dir, entry)))
        except OSError:
            return None
        holding = [entry for entry in below
                   if os.path.isfile(os.path.join(title_dir, entry, name))]
        if len(holding) > 1:
            return None
        return holding

    def _manifest_from_index(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """A manifest for a version that has none, from what the index knows."""
        return {
            'version_id': row['capture_id'], 'kind': row.get('kind'),
            'captured_at': row.get('captured_at'), 'reason': row.get('reason'),
            'origin': row.get('origin'), 'run_id': row.get('run_id'),
            'source_ref': row.get('source_transfer_id'), 'library': row.get('library'),
            'title': row.get('title'), 'season': row.get('season_number'),
            'episode': row.get('episode_number'), 'year': row.get('release_year'),
            'title_ref': self.title_ref(row.get('media_title_id')),
            'swap': row.get('swap'), 'pinned': 1 if row.get('pinned') else 0,
            'files': [{'name': f['relative_path'], 'size': f.get('file_size') or 0,
                       'mtime': f.get('modified_time') or 0, 'library': row.get('library'),
                       'library_path': f.get('library_path'),
                       # Said out loud, so a path that was worked out is never
                       # mistaken later for one that was written down.
                       'path_source': f.get('path_source') if f.get('library_path') else None,
                       'role': f.get('role') or file_facts.role_of(f['relative_path']),
                       'season': f.get('season_number'), 'episode': f.get('episode_number')}
                      for f in self.captures.files(row['capture_id'])],
        }

    # -------------------------------------------------------------- the clock

    def scheduler_jobs(self) -> List[Any]:
        """The three things the engine does on a clock."""
        from services.scheduler import Job

        def daily() -> Dict[str, Any]:
            result = self.auto_delete(trigger='by the daily clock')
            return {'ok': not result.get('errors'),
                    'summary': (f"Removed {result.get('deleted_count', 0)} old version(s)."
                                if result.get('ran') else f"Did not run: {result.get('why')}.")}

        def pickup() -> Dict[str, Any]:
            result = self.pickup(scheduled=True)
            return {'ok': result.get('ok', True), 'summary': result.get('summary', '')}

        def check() -> Dict[str, Any]:
            result = self.check(deep=True)
            if result.get('busy'):
                return {'ok': True, 'summary': 'A check was already running.'}
            return {'ok': bool(result.get('ok')), 'summary': result.get('summary', '')}

        return [
            Job(name=CHECK_JOB, label='Backups index check',
                description='Compares the Backups folder with the list of kept versions '
                            'and fills in what is missing. Reads the folder; in test mode '
                            'it writes nothing to it.',
                interval=lambda: 6 * 3600.0, run=check, first_run_delay=None),
            Job(name=PICKUP_JOB, label='Backups pickup',
                description='Files left in a tray by a copy that ended are put back or kept '
                            'as a version. Never in test mode.',
                interval=lambda: 6 * 3600.0, run=pickup, first_run_delay=None),
            Job(name=DAILY_JOB, label='Backups auto-delete (daily)',
                description='Applies the auto-delete rule once a day. Off unless "Also run '
                            'once a day" is switched on with the rule.',
                interval=lambda: 24 * 3600.0 if self.auto_delete_rule()['daily']
                and self.auto_delete_rule()['enabled'] else None,
                run=daily, first_run_delay=None),
        ]
