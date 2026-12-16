#!/usr/bin/env python3
"""
Which files a folder sync replaces, and replacing them once the copy is in.

The remote server is a staging box; the media server keeps everything. So an
ordinary folder sync adds files and upgrades files, and removes nothing else:
rsync runs without `--delete`, and the only files that leave a folder are the
old versions of what just arrived.

Two steps, on purpose apart:

  plan()       at the safety check, from the dry run. Every file that is here
               and not on the remote server is either *replaced* (a new file
               for the same episode, or the same film, is about to arrive) or
               *kept* (nothing arrives for it, so it stays).

  carry_out()  after the copy completed. Each planned replacement is checked
               again against the disk, and the old file is moved to Backups
               only when its replacement really arrived. A plan can shrink
               here; it can never grow.

A copy that fails, is cancelled or is only rehearsed therefore never leaves an
episode without a file: the old one is still in the folder.
"""

import os
import shutil
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from security import validate_relative_path
# The transfer-log line for each file moved. The Discord message and the file
# history read it back, so the text is defined where it is read.
from services.notification_service import REPLACED_PREFIX
from services.explore.identity import (
    is_media_file,
    parse_episode_keys,
    season_number_from_folder,
)

#: Jellyfin's names for extras: "Example Film-trailer.mkv". A new copy of the
#: film, or of an episode, is not a new copy of its trailer.
_EXTRA_SUFFIXES = (
    '-trailer', '-sample', '-scene', '-clip', '-interview', '-behindthescenes',
    '-deleted', '-deletedscene', '-featurette', '-short', '-other', '-extra',
)

#: Jellyfin's folders for extras. A file in one is never an episode's old
#: version, whatever episode code its name carries.
_EXTRA_FOLDERS = frozenset({
    'extras', 'extra', 'trailers', 'behind the scenes', 'deleted scenes', 'interviews',
    'scenes', 'samples', 'shorts', 'featurettes', 'clips', 'other', 'theme-music',
    'backdrops',
})

#: How much earlier than the plan a replacement's arrival may read. The disk
#: and the clock are the same machine's, so this only covers rounding.
_CLOCK_SLACK_SECONDS = 2.0


def _clean(names: Optional[Iterable[str]]) -> List[str]:
    """Relative file names, once each, without folders or unsafe paths."""
    seen: Set[str] = set()
    out: List[str] = []
    for raw in names or []:
        name = str(raw or '').strip()
        if not name or name.endswith('/'):
            continue
        while name.startswith('./'):
            name = name[2:]
        if name in seen or not validate_relative_path(name):
            continue
        seen.add(name)
        out.append(name)
    return out


def _stem(name: str) -> str:
    return os.path.splitext(os.path.basename(name))[0]


def _is_extra(name: str) -> bool:
    """An extra by its name, or by one of the folders it sits in."""
    if _stem(name).lower().endswith(_EXTRA_SUFFIXES):
        return True
    return any(part.lower() in _EXTRA_FOLDERS for part in name.split('/')[:-1])


def _season_hint(rel: str, dest_folder: str) -> Optional[int]:
    """The season a file sits in: its own folder's, else the synced folder's."""
    parent = os.path.basename(os.path.dirname(rel))
    return season_number_from_folder(parent or dest_folder)


def _episodes(rel: str, dest_folder: str) -> Tuple[Any, ...]:
    return parse_episode_keys(os.path.basename(rel), _season_hint(rel, dest_folder))


def _sidecars(old: str, others: List[str], videos: List[str],
              leaving: Iterable[str] = ()) -> List[str]:
    """Subtitles, .nfo and thumbnails named after `old`, from `others`.

    A file belongs to the video whose name it starts with. When two videos in
    the folder both fit, it belongs to the longer name, so the old version of
    "Show.S01E01" never takes "Show.S01E01.1080p.nfo" with it. When a video
    that stays or arrives has the very same name apart from its extension
    ("Show.S01E01.mp4" replaced by "Show.S01E01.mkv"), the file is as much the
    new one's, so it stays. `leaving` are the videos being replaced.
    """
    folder = os.path.dirname(old)
    stem = _stem(old)
    going = set(leaving)
    rivals = [_stem(v) for v in videos
              if v != old and os.path.dirname(v) == folder
              and (len(_stem(v)) > len(stem) or (_stem(v) == stem and v not in going))]
    found = []
    for name in others:
        if os.path.dirname(name) != folder or is_media_file(name):
            continue
        base = os.path.basename(name)
        if not (base.startswith(stem + '.') or _stem(base) == stem + '-thumb'):
            continue
        if any(base.startswith(rival + '.') or _stem(base) == rival + '-thumb'
               for rival in rivals):
            continue
        found.append(name)
    return found


def plan(incoming: Optional[Iterable[str]], local_only: Optional[Iterable[str]],
         media_type: str = '', dest_path: str = '',
         remote_videos: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Sort the files that are only here into replaced and kept.

    `incoming` are the video files the dry run says it would copy, `local_only`
    every file that is here and not on the remote server, both named inside
    the synced folder. `remote_videos` is every video the remote server holds
    there, used only to tell whose subtitles are whose.

    An episode file is replaced when every episode it holds is covered by a
    file that is arriving in the same folder. One double episode replaces both
    halves; one half arriving does not replace the double. A file with no
    episode code is never replaced, and neither is an extra (by its name or
    its folder), which also never replaces anything. A film's main file is
    replaced when a main file arrives for that film; extras and anything in a
    subfolder are left alone.
    """
    arriving = [n for n in _clean(incoming) if is_media_file(n)]
    here_only = _clean(local_only)
    old_videos = [n for n in here_only if is_media_file(n) and n not in arriving]
    dest_folder = os.path.basename((dest_path or '').rstrip('/'))
    every_video = list(dict.fromkeys(
        arriving + old_videos + [n for n in _clean(remote_videos) if is_media_file(n)]))

    replaced: List[Dict[str, Any]] = []
    kept: List[str] = []

    if media_type == 'movies':
        mains = [n for n in arriving if '/' not in n and not _is_extra(n)]
        for old in old_videos:
            if mains and '/' not in old and not _is_extra(old):
                replaced.append({'old': old, 'by': list(mains)})
            else:
                kept.append(old)
    else:
        # Keyed by folder as well: an episode arriving in "Season 01" says
        # nothing about a file with the same code in another folder.
        covered: Dict[Any, List[str]] = {}
        for name in arriving:
            if _is_extra(name):
                continue
            for key in _episodes(name, dest_folder):
                covered.setdefault((os.path.dirname(name), key), []).append(name)
        for old in old_videos:
            keys = [] if _is_extra(old) else [
                (os.path.dirname(old), key) for key in _episodes(old, dest_folder)]
            if keys and all(key in covered for key in keys):
                by = list(dict.fromkeys(n for key in keys for n in covered[key]))
                replaced.append({'old': old, 'by': by})
            else:
                kept.append(old)

    taken: Set[str] = set()
    leaving = [item['old'] for item in replaced]
    for item in replaced:
        item['sidecars'] = _sidecars(item['old'], here_only, every_video, leaving)
        taken.update(item['sidecars'])
    other = [n for n in here_only if not is_media_file(n) and n not in taken]

    return {
        'planned_at': time.time(),
        'dest_path': dest_path,
        'media_type': media_type,
        'replaced': replaced,
        'kept': kept,
        'kept_other_count': len(other),
    }


def inherit(new_plan: Optional[Dict[str, Any]],
            earlier_plan: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Let a retry finish the replacements the try before it planned.

    A copy can bring the new file of an episode in and then fail on a later
    file. The retry's own dry run no longer sees that new file as arriving,
    so on its own it would keep the old version for good. Each replacement the
    earlier try planned is therefore carried over when its old file is still
    here and still only here, with the earlier plan's time: `carry_out` then
    asks that the replacement arrived since that try began, which is the same
    proof as before. Nothing is carried between different folders.
    """
    if not new_plan or is_empty(earlier_plan):
        return new_plan
    if os.path.normpath(earlier_plan.get('dest_path') or '') != \
            os.path.normpath(new_plan.get('dest_path') or ''):
        return new_plan
    kept = list(new_plan.get('kept') or [])
    replaced = list(new_plan.get('replaced') or [])
    earlier_since = earlier_plan.get('planned_at')
    for item in earlier_plan['replaced']:
        old = item.get('old')
        if old not in kept or not (item.get('since') or earlier_since):
            # Gone, back on the remote server, or planned afresh by this try.
            continue
        replaced.append(dict(item, since=item.get('since') or earlier_since))
        kept.remove(old)
    return dict(new_plan, replaced=replaced, kept=kept)


def is_empty(replace_plan: Optional[Dict[str, Any]]) -> bool:
    return not (replace_plan or {}).get('replaced')


def _arrived(path: str, since: float) -> bool:
    """A whole file is at `path` and it got there after the plan was made.

    rsync writes into its partial folder and renames the finished file into
    place, so a file at its final name is complete, and the rename is what
    sets the change time.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return False
    if not os.path.isfile(path):
        return False
    return stat.st_ctime >= since - _CLOCK_SLACK_SECONDS


def carry_out(replace_plan: Optional[Dict[str, Any]], dest_path: str, staging_dir: str,
              rehearsal: bool = False,
              say: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Move each replaced file whose replacement arrived into the Backups staging folder.

    The staging folder is the same one rsync's `--backup-dir` fills, with the
    same layout, so Backups files these exactly like a same-name replacement.
    Returns what moved, what was left and why, and anything that went wrong.
    Never raises: the copy has already succeeded.
    """
    result: Dict[str, Any] = {'moved': [], 'sidecars': [], 'left': [], 'errors': []}
    say = say or (lambda _line: None)
    if is_empty(replace_plan):
        return result
    if os.path.normpath(replace_plan.get('dest_path') or '') != os.path.normpath(dest_path or ''):
        result['errors'].append('The plan was made for another folder, so nothing was moved.')
        return result
    since = float(replace_plan.get('planned_at') or 0)
    if not since or not staging_dir:
        result['errors'].append('The plan is incomplete, so nothing was moved.')
        return result

    for item in replace_plan['replaced']:
        old = item.get('old') or ''
        names = [old] + list(item.get('by') or []) + list(item.get('sidecars') or [])
        if not old or not all(validate_relative_path(n) for n in names):
            result['errors'].append(f"Unsafe path in the plan: {old!r}")
            continue
        source = os.path.join(dest_path, old)
        if not os.path.isfile(source):
            # Already gone: nothing to keep, and not a failure.
            continue
        if not item.get('by'):
            result['left'].append({'old': old, 'why': 'its replacement did not arrive'})
            say(f"Left in place, its replacement did not arrive: {old}")
            continue
        if rehearsal:
            # A rehearsed copy writes nothing, so the replacement cannot be on
            # disk and is not looked for.
            say(f"🧪 Would move the old version to Backups: {old}")
            continue
        # A replacement carried over from an earlier try keeps that try's time.
        item_since = float(item.get('since') or since)
        missing = [n for n in item['by']
                   if not _arrived(os.path.join(dest_path, n), item_since)]
        if missing:
            result['left'].append({'old': old, 'why': 'its replacement did not arrive'})
            say(f"Left in place, its replacement did not arrive: {old}")
            continue
        try:
            _move(source, os.path.join(staging_dir, old))
        except OSError as error:
            result['errors'].append(f"{old}: {error}")
            say(f"⚠️  Could not move the old version to Backups: {old} ({error})")
            continue
        result['moved'].append(old)
        say(f"{REPLACED_PREFIX}{old}")
        for sidecar in item.get('sidecars') or []:
            path = os.path.join(dest_path, sidecar)
            if not os.path.isfile(path):
                continue
            try:
                _move(path, os.path.join(staging_dir, sidecar))
                result['sidecars'].append(sidecar)
            except OSError as error:
                result['errors'].append(f"{sidecar}: {error}")
    return result


def _move(source: str, target: str) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.move(source, target)
