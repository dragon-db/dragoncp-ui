#!/usr/bin/env python3
"""
Planning — turn a comparison into an explicit list of actions plus a verdict.

Nothing here touches the disk. A plan says exactly which files will be fetched,
which local files will be moved to backup, and why — which is what makes the
preview honest and what the executor is then held to.

A plan only ever ADDS or REPLACES. The remote server is where media arrives;
the media server is where it is kept. A file that is here and not on the remote
is the expected state once the remote has been cleaned up, so no plan lists it,
moves it or counts it against a sync. The one local file a plan may move to
backup is the copy an arriving file takes the place of.

Why an explicit plan instead of `rsync --delete`:

  * `--delete` removes anything the transfer set does not contain, including
    artwork and subtitles, and it cannot be shown to you beforehand in terms of
    episodes.
  * an upgrade whose filename changed needs the OLD local file moved out of the
    way, or you end up holding both copies. rsync will never do that for you.
  * the preview you approve and the work that runs have to be the same list.

Every action's `rel` is relative to the plan's source/destination roots, so the
executor can hand rsync a --files-from list and nothing has to be re-derived.

New files land in the LOCAL title and season folder when one already exists, even
if it is spelled differently from the remote ("Season 1" vs "Season 01"). Creating
the remote spelling alongside it would split the title or the season in two.
"""

import os
import shutil
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from services.sizes import size_words

from .compare import (
    IN_SYNC, MISSING, NESTED, UPGRADED,
    EpisodeDiff, SeasonDiff, SeriesDiff,
)
from .inventory import FileEntry

# Operations
SYNC_SERIES = 'sync_series'
SYNC_SEASON = 'sync_season'
SYNC_SEASONS = 'sync_seasons'   # several seasons ticked in the list, one plan
DOWNLOAD = 'download'
REPLACE = 'replace'

# Actions
FETCH = 'fetch'      # copy a file that is not there
SUPERSEDE = 'supersede'  # back up the local file, then copy the new one

#: Episodes with several files here that a review names one by one.
_MOST_WARNINGS = 8


@dataclass
class PlanAction:
    action: str
    rel: str                      # path relative to the plan roots
    size: int
    code: str = ''
    season: Optional[int] = None
    season_label: str = ''
    local_rel: Optional[str] = None   # the file being backed up, when there is one
    local_size: int = 0
    reason: str = ''
    local_path: Optional[str] = None  # the same file, from the library root

    def to_dict(self) -> Dict:
        return {
            'action': self.action,
            'rel': self.rel,
            'size': self.size,
            'code': self.code,
            'season': self.season,
            'season_label': self.season_label,
            'local_rel': self.local_rel,
            'local_size': self.local_size,
            'reason': self.reason,
        }


@dataclass
class SafetyCheck:
    id: str
    label: str
    passed: bool
    detail: str

    def to_dict(self) -> Dict:
        return {'id': self.id, 'label': self.label, 'passed': self.passed, 'detail': self.detail}


@dataclass
class PlanUnit:
    """
    One transfer's worth of work: a single season folder, both sides.

    A transfer in this application is scoped to a season folder — that is what
    the queue locks on, what a webhook produces, and what the backup and history
    records are keyed by. A plan that spans seasons is therefore a plan for
    SEVERAL transfers, one per season, and this is one of them.

    Each unit carries its own pair of roots, which is why a season spelled
    "Season 01" remotely and "Season 1" locally needs no special handling: the
    run reads from one and writes into the other, and the file list is bare
    filenames that cannot recreate a folder.
    """
    season_label: str
    season_name: Optional[str]
    source_root: str
    dest_root: str
    folder_name: str              # the title's folder here
    actions: List[PlanAction] = field(default_factory=list)

    @property
    def transfer_rels(self) -> List[str]:
        return [a.rel for a in self.actions if a.action in (FETCH, SUPERSEDE)]


@dataclass
class Plan:
    media_type: str
    operation: str
    series: str
    source_root: str
    dest_root: str
    season_label: Optional[str] = None
    actions: List[PlanAction] = field(default_factory=list)
    checks: List[SafetyCheck] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    # One per season. A season-scoped plan has exactly one; a series plan has
    # one for every season it touches, and each becomes its own transfer.
    units: List[PlanUnit] = field(default_factory=list)
    # Local media files in the scope that sit in a nested folder. A plan never
    # moves them — Repair does — but an empty plan has to say why it is empty.
    nested_files: int = 0
    # Local media files in the scope that the remote does not hold. A plan
    # leaves them where they are; the review says how many, so "in sync" beside
    # a longer local list is not a puzzle.
    kept_here: int = 0

    # ---- derived ----------------------------------------------------------

    @property
    def fetches(self) -> List[PlanAction]:
        return [a for a in self.actions if a.action == FETCH]

    @property
    def supersedes(self) -> List[PlanAction]:
        return [a for a in self.actions if a.action == SUPERSEDE]

    @property
    def incoming_bytes(self) -> int:
        return sum(a.size for a in self.actions if a.action in (FETCH, SUPERSEDE))

    @property
    def backup_bytes(self) -> int:
        return sum(a.local_size for a in self.actions if a.action == SUPERSEDE)

    @property
    def transfer_rels(self) -> List[str]:
        """The file list handed to rsync — fetches and replacements."""
        return [a.rel for a in self.actions if a.action in (FETCH, SUPERSEDE)]

    @property
    def backup_rels(self) -> List[str]:
        """Local files that move to Backups once their replacement has arrived."""
        return [a.local_rel for a in self.actions
                if a.action == SUPERSEDE and a.local_rel]

    @property
    def is_destructive(self) -> bool:
        return bool(self.supersedes)

    @property
    def safe(self) -> bool:
        return all(check.passed for check in self.checks)

    @property
    def is_empty(self) -> bool:
        return not self.actions

    def grouped(self) -> List[Dict]:
        """Actions grouped by season — how a series-level plan is reviewed."""
        groups: Dict[str, Dict] = {}
        for action in self.actions:
            label = action.season_label or self.season_label or ''
            group = groups.setdefault(label, {
                'season_label': label,
                'season': action.season,
                'fetch': 0, 'supersede': 0,
                'incoming_bytes': 0, 'backup_bytes': 0,
                'actions': [],
            })
            group[action.action] += 1
            if action.action in (FETCH, SUPERSEDE):
                group['incoming_bytes'] += action.size
            if action.action == SUPERSEDE:
                group['backup_bytes'] += action.local_size
            group['actions'].append(action.to_dict())

        return sorted(groups.values(), key=lambda g: g['season_label'])

    def verdict(self) -> str:
        """One sentence, in the terms you care about."""
        if self.is_empty and self.nested_files:
            return (f"Nothing to download — but {self.nested_files} "
                    f"file{'' if self.nested_files == 1 else 's'} here "
                    f"{'is' if self.nested_files == 1 else 'are'} inside a nested folder. "
                    f"Repair moves {'it' if self.nested_files == 1 else 'them'} into place.")
        if self.is_empty and self.kept_here:
            return (f"Nothing to do — everything the remote holds is already here. "
                    f"{self._kept_sentence()}")
        if self.is_empty:
            return 'Nothing to do — the local copy already matches the remote.'
        parts = []
        if self.fetches:
            parts.append(f"downloads {len(self.fetches)}")
        if self.supersedes:
            parts.append(f"replaces {len(self.supersedes)}")
        sentence = f"This {_scope_word(self.operation)} {', '.join(parts)}."
        return f"{sentence} {self._kept_sentence()}" if self.kept_here else sentence

    def _kept_sentence(self) -> str:
        one = self.kept_here == 1
        return (f"{self.kept_here} file{'' if one else 's'} kept only here "
                f"{'is' if one else 'are'} left as {'it is' if one else 'they are'}.")

    def to_dict(self) -> Dict:
        return {
            'media_type': self.media_type,
            'operation': self.operation,
            'series': self.series,
            'season_label': self.season_label,
            'source_root': self.source_root,
            'dest_root': self.dest_root,
            'safe': self.safe,
            'is_destructive': self.is_destructive,
            'is_empty': self.is_empty,
            'nested_files': self.nested_files,
            'kept_here': self.kept_here,
            'verdict': self.verdict(),
            'counts': {
                'fetch': len(self.fetches),
                'supersede': len(self.supersedes),
                'incoming_bytes': self.incoming_bytes,
                'backup_bytes': self.backup_bytes,
            },
            'checks': [c.to_dict() for c in self.checks],
            'warnings': self.warnings,
            'groups': self.grouped(),
        }


def _scope_word(operation: str) -> str:
    return {
        SYNC_SERIES: 'series sync',
        SYNC_SEASON: 'season sync',
        SYNC_SEASONS: 'sync',
        DOWNLOAD: 'download',
        REPLACE: 'replacement',
    }.get(operation, 'operation')


def _season_dest_folder(season: SeasonDiff) -> str:
    """
    Where new files go. An existing local folder wins over the remote spelling —
    "Season 1" locally stays "Season 1" rather than gaining a sibling
    "Season 01" holding half the episodes.
    """
    return season.local_folder or season.remote_folder or ''


def _episode_actions(season: SeasonDiff, prefix: str,
                     only_codes: Optional[Sequence[str]] = None,
                     labels: Sequence[str] = (MISSING, UPGRADED)) -> List[PlanAction]:
    """
    Turn one season's episode diffs into plan actions.

    A LOCAL_ONLY episode produces nothing, whatever the operation: the media
    server keeps what the remote no longer holds.
    """
    actions: List[PlanAction] = []
    dest_folder = _season_dest_folder(season)
    label_name = season.display_name

    # Every episode this plan brings. A local file that also holds an episode
    # none of them brings (one half of a double, the middle of a range) is not
    # replaced: the new file lands beside it, which is the Sync Engine's rule.
    arriving = {key for episode in season.episodes
                if episode.remote and episode.label in labels
                and (only_codes is None or episode.code in only_codes)
                for key in episode.remote.keys}

    for episode in season.episodes:
        if only_codes is not None and episode.code not in only_codes:
            continue
        # A matching or nested file is only in `labels` for a replacement that
        # was asked for: "my copy is damaged, fetch it again". A sync has
        # nothing to do with a matching file and leaves a nested one to Repair.
        if episode.label not in labels or not episode.remote:
            continue

        action = PlanAction(
            action=FETCH,
            rel=_join(prefix, episode.remote.name),
            size=episode.remote.size,
            code=episode.code,
            season=season.season,
            season_label=label_name,
            reason='Not in the local library',
        )
        actions.append(action)
        if episode.label == MISSING:
            continue

        old = _taken_place_of(episode, dest_folder)
        if old is None:
            action.reason = 'The local file is not in this season folder, so it stays'
        elif not set(old.keys) <= arriving:
            action.reason = 'The local file also holds an episode that is not arriving, so it stays'
        else:
            action.action = SUPERSEDE
            action.local_rel = _local_rel(prefix, dest_folder, old)
            action.local_size = old.size
            action.local_path = old.relative_path
            action.reason = {
                NESTED: 'Asked for again; the local copy sits in a nested folder',
                IN_SYNC: 'Asked for again, though the local copy already matches',
            }.get(episode.label, 'A different file for this episode is on the remote')

    return actions


def _taken_place_of(episode: EpisodeDiff, dest_folder: str) -> Optional[FileEntry]:
    """
    The local file an arriving one replaces, or None when it replaces none.

    A transfer writes into one folder, so only a file in that folder can be
    replaced. Of two copies, the one standing where the new file lands goes:
    rsync would write over it whatever the plan said, and a plan must name
    every file that leaves.
    """
    here = [entry for entry in (episode.local, *episode.also_here)
            if entry.season_folder == (dest_folder or None)]
    for entry in here:
        if _local_rel('', dest_folder, entry).split('/')[0] == episode.remote.name:
            return entry
    return episode.local if episode.local in here else None


def _join(prefix: str, name: str) -> str:
    return f"{prefix}/{name}" if prefix else name


def _local_rel(prefix: str, dest_folder: str, entry) -> str:
    """
    The local file's path relative to the plan's destination root.

    Derived from the entry's own relative path so a misplaced file (one nested a
    level too deep) still resolves to the file that is really there.
    """
    parts = [p for p in entry.relative_path.split('/') if p]
    # relative_path is series/[season...]/name — drop the series segment.
    without_series = '/'.join(parts[1:]) if len(parts) > 1 else parts[-1]
    if prefix:
        return without_series
    # Season-scoped plan: the destination root already is the season folder.
    season_parts = [p for p in without_series.split('/')]
    if season_parts and dest_folder and season_parts[0] == dest_folder.split('/')[0]:
        return '/'.join(season_parts[1:]) or season_parts[-1]
    return without_series


# --------------------------------------------------------------------------
# builders
# --------------------------------------------------------------------------

def _build_unit(series: SeriesDiff, season: SeasonDiff, remote_root: str, local_root: str,
                only_codes: Optional[Sequence[str]] = None,
                labels: Sequence[str] = (MISSING, UPGRADED)) -> PlanUnit:
    """
    One season, both sides, as a single transfer's worth of work.

    The roots are the two season folders, so the file list is bare filenames.
    That is what lets the remote and local spellings differ — rsync reads from
    one folder and writes into the other, and no path in the list can recreate
    a folder on the way. The title's folder may be spelled differently too.
    """
    remote_folder = season.remote_folder or season.local_folder or ''
    dest_folder = _season_dest_folder(season)

    return PlanUnit(
        season_label=season.display_name,
        season_name=dest_folder or None,
        source_root=os.path.join(remote_root, series.series, remote_folder) if remote_folder
        else os.path.join(remote_root, series.series),
        dest_root=os.path.join(local_root, series.local_name, dest_folder) if dest_folder
        else os.path.join(local_root, series.local_name),
        folder_name=series.local_name,
        actions=_episode_actions(season, '', only_codes=only_codes, labels=labels),
    )


def _single_unit_plan(operation: str, media_type: str, series_diff: SeriesDiff,
                      unit: PlanUnit, season_label: Optional[str],
                      nested_files: int = 0, kept_here: int = 0) -> Plan:
    plan = Plan(
        media_type=media_type,
        operation=operation,
        series=series_diff.series,
        season_label=season_label,
        source_root=unit.source_root,
        dest_root=unit.dest_root,
        units=[unit],
        nested_files=nested_files,
        kept_here=kept_here,
    )
    plan.actions = unit.actions
    return plan


def plan_season_sync(media_type: str, series_diff: SeriesDiff, season: SeasonDiff,
                     remote_root: str, local_root: str) -> Plan:
    """Bring one season up to date: download what is missing, replace what changed."""
    unit = _build_unit(series_diff, season, remote_root, local_root)
    return _single_unit_plan(SYNC_SEASON, media_type, series_diff, unit,
                             season.display_name, season.counts.nested_files,
                             season.counts.local_only)


def plan_series_sync(media_type: str, series_diff: SeriesDiff,
                     remote_root: str, local_root: str) -> Plan:
    """Bring every season of a series up to date as ONE plan, grouped by season."""
    return _multi_season_plan(SYNC_SERIES, media_type, series_diff,
                              series_diff.seasons, remote_root, local_root)


def plan_seasons_sync(media_type: str, series_diff: SeriesDiff,
                      seasons: Sequence[SeasonDiff],
                      remote_root: str, local_root: str) -> Plan:
    """
    Bring the seasons that were ticked up to date, as ONE plan.

    Identical in shape to a series sync — the only difference is which seasons
    are in it. One plan means one review, and one transfer per season picked.
    """
    return _multi_season_plan(SYNC_SEASONS, media_type, series_diff, seasons,
                              remote_root, local_root)


def _multi_season_plan(operation: str, media_type: str, series_diff: SeriesDiff,
                       seasons: Sequence[SeasonDiff],
                       remote_root: str, local_root: str) -> Plan:
    """
    One review covering several seasons, carried out as one transfer EACH.

    A transfer is scoped to a season folder everywhere else in the application —
    it is what the queue locks on and what a webhook produces — so a series sync
    is not one big transfer but several ordinary ones. They land on distinct
    destinations, so the queue runs them in parallel up to its slot cap instead
    of serialising a single run through every season.

    The plan itself stays whole: one verdict, one set of safety checks, one
    review grouped by season.
    """
    plan = Plan(
        media_type=media_type,
        operation=operation,
        series=series_diff.series,
        # The series roots describe the plan's scope for display. The work is
        # carried out against each unit's own pair of season folders.
        source_root=os.path.join(remote_root, series_diff.series),
        dest_root=os.path.join(local_root, series_diff.local_name),
        nested_files=sum(season.counts.nested_files for season in seasons),
        kept_here=sum(season.counts.local_only for season in seasons),
    )

    for season in seasons:
        unit = _build_unit(series_diff, season, remote_root, local_root)
        if not unit.actions:
            continue
        plan.units.append(unit)
        plan.actions.extend(unit.actions)

    return plan


def plan_movie_sync(media_type: str, series_diff: SeriesDiff,
                    remote_root: str, local_root: str) -> Plan:
    """A movie folder has no season layer; otherwise identical to a season."""
    unit = PlanUnit(
        season_label='Files',
        season_name=None,
        source_root=os.path.join(remote_root, series_diff.series),
        dest_root=os.path.join(local_root, series_diff.local_name),
        folder_name=series_diff.local_name,
    )
    for season in series_diff.seasons:
        unit.actions.extend(_episode_actions(season, ''))
    return _single_unit_plan(SYNC_SEASON, media_type, series_diff, unit,
                             None, series_diff.counts.nested_files,
                             series_diff.counts.local_only)


def plan_download(media_type: str, series_diff: SeriesDiff, season: SeasonDiff,
                  remote_root: str, local_root: str,
                  codes: Sequence[str]) -> Plan:
    """
    Copy the selected episodes and nothing else. Never replaces, never removes —
    an episode already present is simply skipped.
    """
    # Only MISSING episodes are fetchable here: an UPGRADED one would need its
    # local counterpart moved aside first, which is the replace operation.
    unit = _build_unit(series_diff, season, remote_root, local_root,
                       only_codes=codes, labels=(MISSING,))
    # A download's scope is the episodes asked for, so only those count.
    nested = sum(1 for episode in season.episodes
                 if episode.code in codes and episode.label == NESTED)
    return _single_unit_plan(DOWNLOAD, media_type, series_diff, unit,
                             season.display_name, nested)


def plan_replace(media_type: str, series_diff: SeriesDiff, season: SeasonDiff,
                 remote_root: str, local_root: str,
                 codes: Sequence[str]) -> Plan:
    """
    Swap the selected episodes: back up the local file, bring the remote one.
    Nothing else in the season is touched.
    """
    unit = _build_unit(series_diff, season, remote_root, local_root,
                       only_codes=codes, labels=(MISSING, UPGRADED, IN_SYNC, NESTED))
    return _single_unit_plan(REPLACE, media_type, series_diff, unit,
                             season.display_name)


# --------------------------------------------------------------------------
# safety
# --------------------------------------------------------------------------

def add_warnings(plan: Plan, series: SeriesDiff, seasons: Sequence[SeasonDiff],
                 codes: Optional[Sequence[str]] = None) -> None:
    """
    Say what the list of files does not show.

    An episode with more than one file here is named with every file the plan
    leaves behind: a plan replaces at most the copy it lists, and which of the
    others to keep is for a person. `codes` narrows it to the picked episodes.
    """
    if not plan.is_empty and series.local_name != series.series:
        plan.warnings.append(
            f"This goes into “{series.local_name}”, the folder this title has here. "
            f"The remote server calls it “{series.series}”.")

    here: Dict[str, Dict[str, FileEntry]] = {}
    for season in seasons:
        for episode in season.episodes:
            if episode.remote and episode.local and (codes is None or episode.code in codes):
                files = here.setdefault(episode.code, {})
                files.update((f.relative_path, f) for f in (episode.local, *episode.also_here))

    arriving = {action.code for action in plan.actions}
    leaving = {action.local_path for action in plan.actions if action.local_path}
    lines = []
    for code in sorted(here):
        stays = sorted(path for path in here[code] if path not in leaving)
        total = len(stays) + (code in arriving)
        if total < 2 or not stays:
            continue
        # The title's own folder says nothing here; the season folder may.
        names = ' and '.join(f"“{path.split('/', 1)[-1]}”" for path in stays)
        if code in arriving:
            lines.append(f"{code} will have {total} files here: the one arriving, and "
                         f"{names}, which {'stays' if len(stays) == 1 else 'stay'}.")
        else:
            lines.append(f"{code} has {total} files here: {names}. This changes none of them.")
    plan.warnings.extend(lines[:_MOST_WARNINGS])
    if len(lines) > _MOST_WARNINGS:
        plan.warnings.append(f"{len(lines) - _MOST_WARNINGS} more episodes have more than "
                             'one file here.')


def evaluate(plan: Plan) -> Plan:
    """
    Run the safety checks over a built plan.

    A plan removes nothing, so there is nothing to weigh removals against. What
    is left to check is that there is room.
    """
    checks: List[SafetyCheck] = []

    free = _free_bytes(plan.dest_root)
    if free is not None:
        checks.append(SafetyCheck(
            id='free_space',
            label='The destination has room',
            passed=free >= plan.incoming_bytes,
            detail=f"{size_words(plan.incoming_bytes)} incoming, {size_words(free)} free",
        ))

    plan.checks = checks
    return plan


def _free_bytes(path: str) -> Optional[int]:
    """Free space at the nearest existing ancestor of a destination path."""
    probe = path
    for _ in range(8):
        if os.path.isdir(probe):
            try:
                return shutil.disk_usage(probe).free
            except OSError:
                return None
        parent = os.path.dirname(probe)
        if not parent or parent == probe:
            return None
        probe = parent
    return None
