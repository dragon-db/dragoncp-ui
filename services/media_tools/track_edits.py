#!/usr/bin/env python3
"""
Track edits on the media server: tidy track names, remove subtitle tracks.

Releases ship track names full of credits (`[GROUP] English`, `Encoded by …`,
`… @ example.tv`) and subtitles in a dozen languages nobody here reads. This
edits the MKV files in a library, one file, a few episodes or a whole season
at a time, from Explore. Nothing here runs on the remote server.

The shape is the one every writing feature in DragonCP follows:

1. **Preview.** Read every file (`mkvmerge -J`, header only), work out each
   track's new name and which subtitles go, and say what will happen to each
   file. Nothing is written.
2. **Apply.** A background job edits the files one at a time:
   * names and the file title only: `mkvpropedit` in place. Header only,
     seconds per season, and the size normally stays the same.
   * a track removed (or a file whose data a backup shares): `mkvmerge`
     writes a new file, which is checked (same tracks less the removed ones,
     same length), the original is kept in Backups, and the new file takes
     its place in one rename.
3. **Undo.** Names are put back with `mkvpropedit`; a rewritten file is put
   back from the copy kept in Backups.

Safety rules (reasons in `docs/areas/media-tools.md`):

* Paths stay inside the library folder; links are refused.
* A file whose data a backup shares (two names, one file) is never edited in
  place, because the backup would change with it. It is rewritten instead.
* Every file is checked again just before it is touched: a file that changed
  since the preview is skipped.
* While a job runs, the title's folder is held in the transfer queue, so a
  sync for it waits rather than copy into a file being rewritten.
* Test mode rehearses: the same checks and the same report, nothing run.
* Fonts, chapters and attachments are always kept.
"""

import json
import logging
import os
import re
import shutil
import stat as stat_mod
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from activity_log import OUTCOME_FAILED, OUTCOME_OK, record as record_activity
from actor import SYSTEM_ACTOR
from env_flags import test_mode_enabled
from services.backup_engine import stages as backup_stages
from services.backups.layout import TRACK_EDITS_DIR as WORK_DIR
from services.media_files import recorder as media_files_recorder
from services.media_tools import readers
from services.media_tools import track_names as tn
from services.media_tools.catalog import MATROSKA_EXTENSIONS
from services import edited_ledger
from services.media_tools.service import LIBRARIES, _inside_local, say_not_read
from services.sizes import size_words
from telemetry import carry, event, job_ended, job_step

log = logging.getLogger('dragoncp.media_tools.edits')

#: How many files one job may touch: a long season is ~100 episodes.
MAX_FILES = 300
MAX_RULES = 5
MAX_WORDS = 80
MAX_NAME = 200

NAME_MODES: Dict[str, Tuple[str, ...]] = {
    'video': ('keep', 'clean', 'clear'),
    'audio': ('keep', 'clean', 'rewrite', 'clear'),
    'subtitles': ('keep', 'clean', 'rewrite', 'clear'),
}
#: The title stored inside the file. `clean` clears it only when it is a
#: release name or a credit; a plain name stays.
TITLE_MODES = ('keep', 'clean', 'clear')

READ_TIMEOUT = 60
PROPEDIT_TIMEOUT = 120
#: A rewrite copies the whole file. Generous: a 60 GB film on a slow disk.
REMUX_TIMEOUT = 4 * 3600
#: Left free on the disk after a rewrite, on top of the new file.
SPACE_MARGIN = 1 << 30
#: A rewritten file must last as long as the original, to this many seconds.
DURATION_TOLERANCE = 1.5
#: Rough rewrite speed, for the estimate the preview shows (bytes/second).
REWRITE_SPEED = 150 * 1000 * 1000


class TrackEditError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run(argv: List[str], timeout: float) -> Tuple[int, str, str]:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, check=False,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, '', f'No answer within {timeout:g} s'
    except OSError as error:
        return 127, '', str(error)
    return (done.returncode, done.stdout.decode('utf-8', 'replace'),
            done.stderr.decode('utf-8', 'replace'))


def _last_line(*texts: str) -> str:
    for text in texts:
        lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
        # mkvmerge's useful line is its error, not "Progress" noise.
        lines = [line for line in lines if not line.startswith('#GUI#progress')]
        if lines:
            return lines[-1][:300]
    return ''


def _stored_recipe(raw: Any) -> Optional[Dict[str, Any]]:
    """A job's saved choices as the window sends them, or None (an undo, a broken row)."""
    if not raw:
        return None
    try:
        return parse_recipe(json.loads(raw))
    except (TypeError, ValueError, TrackEditError):
        return None


# ------------------------------------------------------------------ the request

def parse_recipe(raw: Any) -> Dict[str, Any]:
    """What to do to the files, checked. Unknown keys are ignored."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise TrackEditError('Send what to change as an object.')
    names_in = raw.get('names') or {}
    if not isinstance(names_in, dict):
        raise TrackEditError('"names" must be an object.')
    names = {}
    for kind, modes in NAME_MODES.items():
        mode = names_in.get(kind, 'keep')
        if mode not in modes:
            raise TrackEditError(f"'{mode}' is not a way to name {kind} tracks "
                                 f"({', '.join(modes)}).")
        names[kind] = mode
    title = raw.get('title', 'keep')
    if title not in TITLE_MODES:
        raise TrackEditError(f"'{title}' is not a way to handle the file title.")

    words_in = raw.get('words') or []
    if not isinstance(words_in, list):
        raise TrackEditError('"words" must be a list.')
    words: List[str] = []
    for word in words_in:
        text = str(word).strip()
        if text and len(text) <= 60 and text.lower() not in {w.lower() for w in words}:
            words.append(text)
    words = words[:MAX_WORDS]

    rules_in = raw.get('replace') or []
    if not isinstance(rules_in, list) or len(rules_in) > MAX_RULES:
        raise TrackEditError(f'Up to {MAX_RULES} find-and-replace rules.')
    rules = []
    for rule in rules_in:
        if not isinstance(rule, dict):
            raise TrackEditError('Each find-and-replace rule must be an object.')
        find = str(rule.get('find') or '')
        if not find.strip():
            continue
        rules.append({'find': find, 'replace': str(rule.get('replace') or ''),
                      'regex': bool(rule.get('regex'))})
    problem = tn.check_rules(rules)
    if problem:
        raise TrackEditError(problem)

    remove_in = raw.get('remove') or []
    if not isinstance(remove_in, list):
        raise TrackEditError('"remove" must be a list.')
    remove = [str(key)[:80] for key in remove_in][:200]
    return {'names': names, 'title': title, 'channels': bool(raw.get('channels')),
            'words': words, 'replace': rules, 'remove': remove}


def parse_overrides(raw: Any) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Per-track choices made in the preview: `{path: {track key: {name?, remove?}}}`."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise TrackEditError('"overrides" must be an object.')
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for path, tracks in raw.items():
        if not isinstance(tracks, dict):
            raise TrackEditError('Each file\'s overrides must be an object.')
        for key, choice in tracks.items():
            if not isinstance(choice, dict):
                raise TrackEditError('Each track override must be an object.')
            entry: Dict[str, Any] = {}
            if 'name' in choice:
                name = choice['name']
                if name is not None and not isinstance(name, str):
                    raise TrackEditError('A track name must be text.')
                if name is not None and len(name) > MAX_NAME:
                    raise TrackEditError(f'A track name can be at most {MAX_NAME} characters.')
                entry['name'] = (name or '').strip() or None
            if 'remove' in choice:
                entry['remove'] = bool(choice['remove'])
            if entry:
                out.setdefault(str(path), {})[str(key)] = entry
    return out


def new_name(track: Dict[str, Any], recipe: Dict[str, Any]) -> Optional[str]:
    """One track's name after the recipe, before any per-track override."""
    old = track.get('name')
    mode = recipe['names'].get(track['type'], 'keep')
    if mode == 'clear':
        name = None
    elif mode == 'rewrite':
        name = tn.rewrite(track, channels=recipe.get('channels', False))
        if name is None:
            name = tn.clean(old, recipe['words'])
    elif mode == 'clean':
        name = tn.clean(old, recipe['words'])
    else:
        name = old
    if recipe['replace'] and mode != 'clear':
        name = tn.replace(name, recipe['replace'])
    return (name or '').strip() or None


def subtitle_group(track: Dict[str, Any]) -> str:
    """The removal group a subtitle falls in: `French|full`, `English|sdh`."""
    return f"{tn.base_language(track) or 'Unknown'}|{tn.subtitle_kind(track)}"


# ------------------------------------------------------------------ the service

class TrackEditService:
    def __init__(self, config, db_manager, media_tools, *, coordinator=None,
                 run: Callable[[List[str], float], Tuple[int, str, str]] = _run,
                 popen: Callable[..., Any] = subprocess.Popen,
                 test_mode: Callable[[], bool] = test_mode_enabled):
        self.config = config
        self.db = db_manager
        self.media_tools = media_tools
        self.coordinator = coordinator
        self._run = run
        self._popen = popen
        self._test_mode = test_mode
        self._read_cache: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
        self._cache_lock = threading.Lock()
        self._job_lock = threading.Lock()
        self._running: Optional[str] = None
        self._jobs: Dict[str, Dict[str, Any]] = {}

    # ================================================================ preview

    def preview(self, library: str, paths: Sequence[str], recipe: Dict[str, Any],
                overrides: Dict[str, Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
        plan = self._plan(library, paths, recipe, overrides)
        return dict(self._public_plan(plan),
                    last_edit=self.last_edit_of(library, [f['path'] for f in plan['files']]))

    def _root(self, library: str) -> Tuple[Tuple, str]:
        lib = next((entry for entry in LIBRARIES if entry[0] == library), None)
        if lib is None:
            raise TrackEditError(f"Unknown library '{library}'", 404)
        root = (self.config.get(lib[2]) or '').strip()
        if not root or not os.path.isdir(root):
            raise TrackEditError(f'The local folder for {lib[1]} is not set or does not exist.',
                                 409)
        return lib, root

    def _tools(self) -> Tuple[Optional[Dict], Optional[Dict], List[str]]:
        tools, helpers = self.media_tools._readers_on('local')
        found = {t['name']: t for t in tools if t.get('state') == 'ok' and t.get('path')}
        return found.get('mkvmerge'), found.get('mkvpropedit'), \
            self.media_tools._local_prefix(helpers)

    def _plan(self, library: str, paths: Sequence[str], recipe: Dict[str, Any],
              overrides: Dict[str, Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
        lib, root = self._root(library)
        if not isinstance(paths, (list, tuple)) or not paths:
            raise TrackEditError('Pick at least one file.')
        ordered: List[str] = []
        for path in paths:
            if not isinstance(path, str) or not path.strip():
                raise TrackEditError('Every file must be a path inside the library.')
            if path not in ordered:
                ordered.append(path)
        if len(ordered) > MAX_FILES:
            raise TrackEditError(f'Up to {MAX_FILES} files at a time.')
        folders = {p.strip('/').split('/')[0] for p in ordered}
        if len(folders) != 1:
            raise TrackEditError('Edit one series or film at a time.')
        folder = folders.pop()

        mkvmerge, mkvpropedit, prefix = self._tools()
        if mkvmerge is None:
            raise TrackEditError('MKVToolNix is not installed on the media server '
                                 '(sudo apt install mkvtoolnix).', 409)

        files = [self._plan_file(root, rel, recipe, overrides.get(rel, {}), mkvmerge, prefix)
                 for rel in ordered]

        # Removal groups, from every subtitle in the selection.
        groups: Dict[str, Dict[str, Any]] = {}
        for entry in files:
            seen = set()
            for track in entry.get('tracks') or []:
                if track['type'] != 'subtitles':
                    continue
                key = track['group']
                group = groups.setdefault(key, {
                    'key': key, 'language': key.split('|')[0],
                    'kind': key.split('|')[1],
                    'kind_label': tn.SUBTITLE_KIND_LABELS.get(key.split('|')[1], ''),
                    'files': 0, 'tracks': 0, 'default_tracks': 0,
                    'checked': key in recipe['remove']})
                group['tracks'] += 1
                if track['default']:
                    group['default_tracks'] += 1
                if key not in seen:
                    group['files'] += 1
                    seen.add(key)
        group_list = sorted(groups.values(), key=lambda g: (-g['files'], g['language'], g['kind']))

        saved = self.saved_words()
        suggestions = tn.suggest_words(
            [{'name': f['name'], 'title': f.get('title', {}).get('old'),
              'tracks': [{'type': t['type'], 'name': t['old_name']} for t in f.get('tracks') or []]}
             for f in files], saved)
        # A word typed in the recipe but not found anywhere still shows, ticked.
        offered = {s['word'].lower() for s in suggestions}
        for word in recipe['words']:
            if word.lower() not in offered:
                suggestions.append({'word': word, 'files': 0, 'ticked': True, 'source': 'yours'})

        work = [f for f in files if not f['blocked'] and f['action'] != 'none']
        rewrite_bytes = sum(f['size'] for f in work if f['action'] == 'remux')
        try:
            free = shutil.disk_usage(root).free
        except OSError:
            free = None

        blocker = None
        if mkvpropedit is None and any(f['action'] == 'propedit' for f in work):
            blocker = ('mkvpropedit is not installed on the media server, so names cannot be '
                       'changed in place (sudo apt install mkvtoolnix).')
        elif rewrite_bytes and free is not None and free - rewrite_bytes < SPACE_MARGIN:
            blocker = ('Not enough free space on the media server: rewriting these files needs '
                       f'{_size(rewrite_bytes + SPACE_MARGIN)} and {_size(free)} is free. The '
                       'originals are kept in Backups, so each rewritten file adds its size.')
        busy = self._busy(root, folder)
        if busy and blocker is None:
            blocker = busy
        if self._running and blocker is None:
            blocker = 'Another track edit is running. Wait for it to finish.'

        totals = {
            'files': len(files),
            'blocked': sum(1 for f in files if f['blocked']),
            'changed_files': len(work),
            'renames': sum(f['renames'] for f in work),
            'title_changes': sum(1 for f in work if f['title']['changed']),
            'removals': sum(f['removals'] for f in work),
            'propedit_files': sum(1 for f in work if f['action'] == 'propedit'),
            'remux_files': sum(1 for f in work if f['action'] == 'remux'),
            'remux_bytes': rewrite_bytes,
            'remux_seconds': round(rewrite_bytes / REWRITE_SPEED) if rewrite_bytes else 0,
        }
        return {
            'library': lib[0], 'library_label': lib[1], 'folder': folder, 'root': root,
            'recipe': recipe, 'files': files, 'subtitle_groups': group_list,
            'suggestions': suggestions, 'totals': totals, 'free_bytes': free,
            'blocker': blocker, 'test_mode': self._test_mode(),
            'tools': {'mkvmerge': mkvmerge.get('version'),
                      'mkvpropedit': mkvpropedit.get('version') if mkvpropedit else None},
            '_mkvmerge': mkvmerge, '_mkvpropedit': mkvpropedit, '_prefix': prefix,
        }

    @staticmethod
    def _public_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in plan.items() if not k.startswith('_') and k != 'root'}

    def _plan_file(self, root: str, rel: str, recipe: Dict[str, Any],
                   overrides: Dict[str, Dict[str, Any]], mkvmerge: Dict,
                   prefix: List[str]) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            'path': rel, 'name': os.path.basename(rel), 'size': None, 'mtime': None,
            'links': None, 'blocked': None, 'action': 'none', 'why': None,
            'title': {'old': None, 'new': None, 'changed': False},
            'tracks': [], 'renames': 0, 'removals': 0, 'duration_seconds': None,
        }
        try:
            full = _inside_local(root, rel)
        except Exception as error:  # MediaToolsError: outside, missing, a link
            entry['blocked'] = getattr(error, 'message', str(error))
            return entry
        st = os.stat(full)
        entry.update({'size': st.st_size, 'mtime': int(st.st_mtime), 'links': st.st_nlink})
        ext = os.path.splitext(full)[1].lower()
        if ext not in MATROSKA_EXTENSIONS:
            entry['blocked'] = (f'Only MKV files can be edited; this one is {ext.lstrip(".").upper() or "not MKV"}.')
            return entry
        read = self._read(full, st, mkvmerge, prefix)
        if read.get('error'):
            entry['blocked'] = read['error']
            return entry
        summary = read['summary']
        entry['duration_seconds'] = summary.get('duration_seconds')

        old_title = summary.get('title')
        new_title = old_title
        if recipe['title'] == 'clear' or (
                recipe['title'] == 'clean' and tn.release_title(old_title, recipe['words'])):
            new_title = None
        entry['title'] = {'old': old_title, 'new': new_title,
                          'changed': (new_title or None) != (old_title or None)}

        for track in summary['tracks']:
            uid = read['uids'].get(track['index'])
            key = str(uid) if uid is not None else f"id{track['index']}"
            choice = overrides.get(key, {})
            editable = track['type'] in NAME_MODES
            name = new_name(track, recipe) if editable else track.get('name')
            if 'name' in choice and editable:
                name = choice['name']
            group = subtitle_group(track) if track['type'] == 'subtitles' else None
            remove = bool(group and group in recipe['remove'])
            if group and 'remove' in choice:
                remove = choice['remove']
            changed = not remove and (name or None) != (track.get('name') or None)
            entry['tracks'].append({
                'key': key, 'id': track['index'], 'uid': uid, 'type': track['type'],
                'format': track.get('format'), 'language': track.get('language'),
                'language_ietf': track.get('language_ietf'),
                'language_name': tn.base_language(track),
                'channels': track.get('channels'), 'default': bool(track.get('default')),
                'forced': bool(track.get('forced')),
                'hearing_impaired': bool(track.get('hearing_impaired')),
                'old_name': track.get('name'), 'new_name': name if not remove else track.get('name'),
                'changed': changed, 'remove': remove, 'group': group,
                'overridden': bool(choice),
            })
        entry['renames'] = sum(1 for t in entry['tracks'] if t['changed'])
        entry['removals'] = sum(1 for t in entry['tracks'] if t['remove'])
        if entry['removals'] and entry['removals'] == len(entry['tracks']):
            entry['blocked'] = 'That would remove every track.'
            return entry
        if entry['removals']:
            entry['action'], entry['why'] = 'remux', 'remove'
        elif entry['renames'] or entry['title']['changed']:
            if st.st_nlink > 1:
                # Edited in place, the backup sharing this file's data would
                # change with it. A rewrite gives the library a file of its own.
                entry['action'], entry['why'] = 'remux', 'linked'
            else:
                entry['action'] = 'propedit'
        if entry['action'] == 'propedit' and not os.access(full, os.W_OK):
            entry['blocked'] = 'DragonCP cannot write to this file.'
        elif entry['action'] == 'remux' and not os.access(os.path.dirname(full), os.W_OK):
            entry['blocked'] = 'DragonCP cannot write to this folder.'
        return entry

    def _read(self, full: str, st: os.stat_result, mkvmerge: Dict,
              prefix: List[str]) -> Dict[str, Any]:
        key = (full, st.st_size, st.st_mtime_ns)
        with self._cache_lock:
            if key in self._read_cache:
                return self._read_cache[key]
        code, out, err = self._run(prefix + [mkvmerge['path'], '-J', full], READ_TIMEOUT)
        result: Dict[str, Any]
        try:
            data = json.loads(out) if out.strip() else None
        except ValueError:
            data = None
        summary = readers.summarise_mkvmerge(data) if isinstance(data, dict) else None
        if summary is None:
            result = {'error': 'mkvmerge could not read this file: '
                               + (_last_line(err, out) or f'exit {code}')}
            say_not_read('local', full, {'tool': 'mkvmerge', 'error': result['error']})
        else:
            result = {'summary': summary,
                      'uids': {t.get('id'): (t.get('properties') or {}).get('uid')
                               for t in data.get('tracks') or []}}
        with self._cache_lock:
            if len(self._read_cache) > 600:
                self._read_cache.clear()
            self._read_cache[key] = result
        return result

    # ================================================================ folders

    def _folder_path(self, root: str, folder: str) -> str:
        return os.path.join(os.path.realpath(root), folder)

    def _busy(self, root: str, folder: str) -> Optional[str]:
        queue = getattr(self.coordinator, 'queue_manager', None)
        if queue is None:
            return None
        busy, _ = queue.check_duplicate_destination(self._folder_path(root, folder), None)
        if busy:
            return 'A sync is copying into this title right now. Try again when it finishes.'
        return None

    def _hold(self, root: str, folders: Sequence[str], job_id: str) -> Dict[str, str]:
        """Close these title folders to syncs, all or none: {hold id: folder}."""
        queue = getattr(self.coordinator, 'queue_manager', None)
        holds: Dict[str, str] = {}
        if queue is None:
            return holds
        for number, folder in enumerate(folders):
            hold_id = f'trackedit_{job_id}' + (f'_{number}' if number else '')
            held, _ = queue.hold_folder(hold_id, self._folder_path(root, folder))
            if not held:
                self._release(root, holds)
                raise TrackEditError('A sync is copying into this title right now. Try again '
                                     'when it finishes.', 409)
            holds[hold_id] = folder
        return holds

    def _release(self, root: str, holds: Dict[str, str]) -> None:
        queue = getattr(self.coordinator, 'queue_manager', None)
        for hold_id, folder in holds.items():
            try:
                queue.unregister_transfer(hold_id, self._folder_path(root, folder))
            except Exception:  # noqa: BLE001 - a stuck hold is cleared at the next start
                log.exception('Could not release the folder held for a track edit')

    # ================================================================ apply

    def apply(self, library: str, paths: Sequence[str], recipe: Dict[str, Any],
              overrides: Dict[str, Dict[str, Dict[str, Any]]], stamps: Any,
              actor=None) -> Dict[str, Any]:
        plan = self._plan(library, paths, recipe, overrides)
        if plan['blocker']:
            raise TrackEditError(plan['blocker'], 409)
        if not isinstance(stamps, dict):
            raise TrackEditError('Send the size and time of each file from the preview.')
        work = [f for f in plan['files'] if not f['blocked'] and f['action'] != 'none']
        if not work:
            raise TrackEditError('Nothing would change.')
        for entry in work:
            seen = stamps.get(entry['path'])
            if not isinstance(seen, dict) or seen.get('size') != entry['size'] or \
                    seen.get('mtime') != entry['mtime']:
                raise TrackEditError(f"{entry['name']} changed since the preview. Preview again.",
                                     409)
        dry_run = self._test_mode()
        self.save_words(recipe['words'], [s['word'] for s in plan['suggestions']])
        return self._start(plan, work, kind='apply', dry_run=dry_run, actor=actor)

    def _start(self, plan: Dict[str, Any], work: List[Dict[str, Any]], *, kind: str,
               dry_run: bool, actor=None, undo_of: Optional[str] = None) -> Dict[str, Any]:
        with self._job_lock:
            if self._running:
                raise TrackEditError('Another track edit is running. Wait for it to finish.', 409)
            job_id = uuid.uuid4().hex[:12]
            holds: Dict[str, str] = {}
            if not dry_run:
                holds = self._hold(plan['root'], _title_folders(work), job_id)
            self._running = job_id
        try:
            actor_label = getattr(actor, 'label', None) if actor else None
            state = {
                'id': job_id, 'library': plan['library'], 'folder': plan['folder'], 'kind': kind,
                'undo_of': undo_of, 'dry_run': dry_run, 'status': 'running',
                'started_at': _now_iso(), 'finished_at': None, 'actor': actor_label,
                'total': len(work), 'done': 0, 'failed': 0, 'skipped': 0,
                'current': None, 'summary': None, 'undone_by': None,
                'files': [{'path': f['path'], 'name': f['name'], 'action': f['action'],
                           'status': 'waiting', 'message': None} for f in work],
            }
            self._jobs[job_id] = state
            self._insert_job(state, plan['recipe'] if kind == 'apply' else None)
            thread = threading.Thread(target=carry(self._run_job, job=job_id),
                                      name=f'track-edit-{job_id}',
                                      args=(state, plan, work, holds, actor), daemon=True)
            thread.start()
        except BaseException:
            # No worker is running, so nothing else would ever give these back:
            # the folder would stay closed to syncs and every later edit refused.
            self._jobs.pop(job_id, None)
            self._forget_job(job_id)
            self._release(plan['root'], holds)
            with self._job_lock:
                self._running = None
            raise
        return self.job(job_id)

    def _run_job(self, state: Dict[str, Any], plan: Dict[str, Any], work: List[Dict[str, Any]],
                 holds: Dict[str, str], actor) -> None:
        try:
            for index, entry in enumerate(work):
                row = state['files'][index]
                row['status'] = 'running'
                state['current'] = {'path': entry['path'], 'progress': 0}
                try:
                    if state['kind'] == 'apply':
                        status, message = self._edit_one(state, plan, entry)
                    else:
                        status, message = self._undo_one(state, plan, entry)
                except Exception as error:  # noqa: BLE001 - one file never ends the job
                    log.exception('Track edit failed on %s', entry['path'])
                    status, message = 'failed', f'Unexpected problem: {error}'
                row['status'], row['message'] = status, message
                job_step(log, 'track_edit.file', f"{state['kind']}: {entry['name']}", status,
                         message or '', rehearsal=state['dry_run'], path=entry['path'],
                         how=entry['action'], bytes=entry.get('size'))
                if status == 'done':
                    self._note_in_file_history(state, plan, entry, actor, message)
                if status in ('done', 'rehearsed'):
                    state['done'] += 1
                elif status == 'failed':
                    state['failed'] += 1
                else:
                    state['skipped'] += 1
        finally:
            state['current'] = None
            self._release(plan['root'], holds)
            self._tell_jellyfin(state, plan)
            self._finish(state, actor)
            with self._job_lock:
                self._running = None

    def _tell_jellyfin(self, state: Dict[str, Any], plan: Dict[str, Any]) -> None:
        """Edited or put-back video files: have Jellyfin scan their library (2.4.5).

        Jellyfin reads a file's tracks when it scans it, so until then it
        offers the old track list. Kept on the job as `jellyfin`; `_finish`
        adds it to the summary of a real run. Never fails the job.
        """
        state['jellyfin'] = ''
        if not state['done']:
            return
        try:
            from services.jellyfin.refresh import files_arrived
            answer = files_arrived(self._folder_path(plan['root'], plan['folder']))
        except Exception:  # noqa: BLE001 - the files are edited whatever Jellyfin says
            log.exception('Could not ask Jellyfin for a library scan after a track edit')
            return
        if answer is not None and answer.wanted:
            state['jellyfin'] = answer.message

    def _note_in_file_history(self, state: Dict[str, Any], plan: Dict[str, Any],
                              entry: Dict[str, Any], actor, message: Optional[str]) -> None:
        """One edited (or put back) file, into the master media table, linked to its edit."""
        files = media_files_recorder()
        if files is None:
            return
        try:
            undo = state['kind'] == 'undo'
            rel = entry['path']
            full = _inside_local(plan['root'], rel)
            file_id = files.edited(
                full, actor=actor or SYSTEM_ACTOR, edit_job_id=state['id'],
                recipe=None if undo else plan.get('recipe'), undone=undo,
                undo_of=state.get('undo_of'), summary=message)
            if file_id:
                with self.db.get_connection() as conn:
                    conn.execute('UPDATE media_edit SET media_file_id = ? '
                                 'WHERE job_id = ? AND library = ? AND path = ?',
                                 (file_id, state['id'], plan['library'], rel))
                    conn.commit()
        except Exception:  # noqa: BLE001 - the edit itself is done
            log.exception('Could not record the edit of %s in the file history',
                          entry.get('path'))

    def _finish(self, state: Dict[str, Any], actor) -> None:
        done, failed, skipped = state['done'], state['failed'], state['skipped']
        # What is edited here just changed: the Library tab and the safety
        # check read the record again rather than wait for it to go stale.
        current = edited_ledger.ledger()
        if current is not None:
            current.forget()
        if failed and not done:
            status = 'failed'
        elif failed or skipped:
            status = 'partial'
        else:
            status = 'done'
        verb = ('Rehearsed' if state['dry_run'] else
                'Put back' if state['kind'] == 'undo' else 'Edited')
        parts = [f'{verb} {done} of {state["total"]} file{"s" if state["total"] != 1 else ""}']
        if failed:
            parts.append(f'{failed} failed')
        if skipped:
            parts.append(f'{skipped} skipped')
        summary = ', '.join(parts) + '.'
        if state['dry_run']:
            summary += ' Test mode: nothing was written.'
        elif state.get('jellyfin'):
            summary += ' ' + state['jellyfin']
        state.update({'status': status, 'summary': summary, 'finished_at': _now_iso()})
        self._update_job(state)
        if state['kind'] == 'undo' and state['undo_of'] and not state['dry_run'] and done \
                and not self._undoable(state['undo_of']):
            # Every file is back. While one is not, Undo stays open for it.
            self._mark_undone(state['undo_of'], state['id'])
        job_ended(log, 'track_edit.finished', summary, done=done, failed=failed, skipped=skipped,
                  rehearsal=state['dry_run'], kind=state['kind'], undo_of=state['undo_of'],
                  library=state['library'], folder=state['folder'])
        try:
            action = 'media.track_undo' if state['kind'] == 'undo' else 'media.track_edit'
            record_activity(
                action, f"{summary} ({state['folder']})", target_type='media_title',
                target_id=f"{state['library']}/{state['folder']}", target_label=state['folder'],
                detail={'job': state['id'], 'files': state['total'], 'done': done,
                        'failed': failed, 'skipped': skipped, 'dry_run': state['dry_run']},
                outcome=OUTCOME_FAILED if status == 'failed' else OUTCOME_OK, actor=actor)
        except Exception:  # noqa: BLE001 - the log line must not undo the work
            log.exception('Could not record the track edit in the activity log')

    # ---------------------------------------------------------------- one file

    def _still_same(self, plan: Dict[str, Any], entry: Dict[str, Any]) -> Tuple[Optional[str], Optional[os.stat_result], Optional[str]]:
        try:
            full = _inside_local(plan['root'], entry['path'])
        except Exception as error:  # noqa: BLE001
            return None, None, getattr(error, 'message', str(error))
        st = os.stat(full)
        if (st.st_size, int(st.st_mtime)) != (entry['size'], entry['mtime']):
            return full, st, 'The file changed since the preview; left alone.'
        return full, st, None

    def _edit_one(self, state: Dict[str, Any], plan: Dict[str, Any],
                  entry: Dict[str, Any]) -> Tuple[str, Optional[str]]:
        full, st, problem = self._still_same(plan, entry)
        if problem:
            return 'skipped', problem
        if entry['action'] == 'propedit' and st.st_nlink > 1:
            return 'skipped', 'The file now shares its data with a backup; preview again.'
        what = _describe(entry)
        if state['dry_run']:
            return 'rehearsed', f'Would {what}.'
        before = _snapshot(entry, after=False)
        after = _snapshot(entry, after=True)
        if entry['action'] == 'propedit':
            problem = self._propedit(plan, full, entry['title'], entry['tracks'], use_new=True)
            # A rename keeps no copy (the old names are stored with the edit),
            # but the Backup Engine still records that the file was changed.
            self._note_in_place(full, not problem, problem or what[0].upper() + what[1:] + '.',
                                state['id'])
            if problem:
                return 'failed', problem
            capture_id = None
        else:
            problem, capture_id = self._rewrite(state, plan, full, st, entry)
            if problem:
                return 'failed', problem
        new_st = os.stat(full)
        self._insert_edit(state['id'], plan['library'], entry['path'], entry['action'], 'done',
                          before, after, st, new_st, capture_id)
        return 'done', what[0].upper() + what[1:] + '.'

    def _propedit(self, plan: Dict[str, Any], full: str, title: Dict[str, Any],
                  tracks: List[Dict[str, Any]], *, use_new: bool) -> Optional[str]:
        tool = plan['_mkvpropedit']
        if tool is None:
            return 'mkvpropedit is not installed on the media server.'
        argv = [tool['path'], full]
        if title['changed']:
            value = title['new'] if use_new else title['old']
            argv += ['--edit', 'info'] + (['--set', f'title={value}'] if value else
                                          ['--delete', 'title'])
        for track in tracks:
            if not track['changed'] or track['remove']:
                continue
            value = track['new_name'] if use_new else track['old_name']
            selector = f"track:={track['uid']}" if track['uid'] is not None else \
                f"track:{track['id'] + 1}"
            argv += ['--edit', selector] + (['--set', f'name={value}'] if value else
                                            ['--delete', 'name'])
        code, out, err = self._run(plan['_prefix'] + argv, PROPEDIT_TIMEOUT)
        if code >= 2 or code < 0:
            return 'mkvpropedit failed: ' + (_last_line(err, out) or f'exit {code}')
        # Read it back: a write that did not take is a failure, not a success.
        new_st = os.stat(full)
        read = self._read(full, new_st, plan['_mkvmerge'], plan['_prefix'])
        if read.get('error'):
            return 'The file could not be read after the edit: ' + read['error']
        names = {str(read['uids'].get(t['index'])) if read['uids'].get(t['index']) is not None
                 else f"id{t['index']}": t.get('name') for t in read['summary']['tracks']}
        for track in tracks:
            if not track['changed'] or track['remove']:
                continue
            want = track['new_name'] if use_new else track['old_name']
            if (names.get(track['key']) or None) != (want or None):
                return 'mkvpropedit finished but a track name did not change.'
        return None

    def _work_path(self, plan: Dict[str, Any], full: str, job_id: str) -> str:
        """Where the new file is written: the backup disk's work folder, else beside the file."""
        backup_root = (self.config.get('BACKUP_PATH') or '').strip()
        name = os.path.basename(full)
        if backup_root and os.path.isdir(backup_root):
            try:
                if os.stat(backup_root).st_dev == os.stat(os.path.dirname(full)).st_dev:
                    work = os.path.join(backup_root, WORK_DIR, job_id)
                    os.makedirs(work, exist_ok=True)
                    return os.path.join(work, name)
            except OSError:
                pass
        # Same disk as the file, so the final rename stays one atomic step.
        return os.path.join(os.path.dirname(full), f'.{name}.dragoncp-edit')

    def _rewrite(self, state: Dict[str, Any], plan: Dict[str, Any], full: str,
                 st: os.stat_result, entry: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
        try:
            free = shutil.disk_usage(os.path.dirname(full)).free
        except OSError:
            free = None
        if free is not None and free - st.st_size < SPACE_MARGIN:
            return f'Not enough free space to rewrite this file ({_size(free)} free).', None
        engine = getattr(self.coordinator, 'backup_engine', None)
        if engine is None or not engine.is_configured():
            return 'Backups are not available, so the original cannot be kept.', None

        tmp = self._work_path(plan, full, state['id'])
        argv = [plan['_mkvmerge']['path'], '--gui-mode', '-o', tmp]
        kept_subs = [str(t['id']) for t in entry['tracks']
                     if t['type'] == 'subtitles' and not t['remove']]
        if any(t['remove'] for t in entry['tracks']):
            argv += ['--subtitle-tracks', ','.join(kept_subs)] if kept_subs else ['--no-subtitles']
        for track in entry['tracks']:
            if track['changed'] and not track['remove']:
                argv += ['--track-name', f"{track['id']}:{track['new_name'] or ''}"]
        if entry['title']['changed']:
            argv += ['--title', entry['title']['new'] or '']
        argv.append(full)

        problem = self._mkvmerge_with_progress(state, plan['_prefix'] + argv)
        if problem:
            _remove(tmp)
            return problem, None
        problem = self._verify_rewrite(plan, tmp, entry)
        if problem:
            _remove(tmp)
            return problem, None
        try:
            os.chmod(tmp, stat_mod.S_IMODE(st.st_mode))
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except PermissionError:
                pass
        except OSError as error:
            _remove(tmp)
            return f'Could not set the new file\'s permissions: {error}', None

        # One step in the Backup Engine: the original moves to Backups and the
        # new file takes its name. If the new file cannot be placed, the
        # original goes straight back.
        ok, message, capture_id = engine.replace_file(
            full, tmp, backup_stages.TRACK_EDIT, label=os.path.basename(full),
            source_ref=state['id'])
        if not ok or not capture_id:
            _remove(tmp)
            return message if not ok else 'Test mode: nothing was changed.', None
        _remove_dir_if_empty(os.path.dirname(tmp))
        return None, capture_id

    def _note_in_place(self, full: str, ok: bool, what: str, job_id: str) -> None:
        engine = getattr(self.coordinator, 'backup_engine', None)
        if engine is not None:
            engine.note_in_place_edit(full, ok, what, source_ref=job_id)

    def _mkvmerge_with_progress(self, state: Dict[str, Any], argv: List[str]) -> Optional[str]:
        started = time.monotonic()
        try:
            process = self._popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL)
        except OSError as error:
            return f'mkvmerge could not start: {error}'
        tail: List[str] = []
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.decode('utf-8', 'replace').strip() if isinstance(raw, bytes) else str(raw).strip()
            match = re.match(r'#GUI#progress\s+(\d+)%', line)
            if match:
                if state.get('current') is not None:
                    state['current']['progress'] = int(match.group(1))
            elif line:
                tail = (tail + [line])[-5:]
            if time.monotonic() - started > REMUX_TIMEOUT:
                process.kill()
                process.wait()
                return 'mkvmerge took too long and was stopped.'
        code = process.wait()
        if code >= 2 or code < 0:
            errors = [line for line in tail if 'error' in line.lower()] or tail
            return 'mkvmerge failed: ' + (errors[-1][:300] if errors else f'exit {code}')
        return None

    def _verify_rewrite(self, plan: Dict[str, Any], tmp: str, entry: Dict[str, Any]) -> Optional[str]:
        """The new file holds the kept tracks, in order, and lasts as long as the original."""
        try:
            st = os.stat(tmp)
        except OSError:
            return 'mkvmerge finished but wrote no file.'
        read = self._read(tmp, st, plan['_mkvmerge'], plan['_prefix'])
        if read.get('error'):
            return 'The rewritten file could not be read back: ' + read['error']
        summary = read['summary']
        kept = [t for t in entry['tracks'] if not t['remove']]
        got = summary['tracks']
        if len(got) != len(kept):
            return (f'The rewritten file has {len(got)} tracks where {len(kept)} were expected; '
                    'the original was left alone.')
        for want, have in zip(kept, got):
            if want['type'] != have['type'] or (want['language'] or '') != (have.get('language') or ''):
                return 'The rewritten file\'s tracks are not the expected ones; the original was left alone.'
            if want['changed'] and (have.get('name') or None) != (want['new_name'] or None):
                return 'A track name did not change in the rewritten file; the original was left alone.'
        original = entry.get('duration_seconds')
        length = summary.get('duration_seconds')
        if original and length is not None and abs(original - length) > DURATION_TOLERANCE:
            return (f'The rewritten file lasts {length:.0f} s against {original:.0f} s; '
                    'the original was left alone.')
        return None

    # ================================================================ undo

    def undo(self, job_id: str, actor=None) -> Dict[str, Any]:
        job = self._load_job(job_id)
        if job is None:
            raise TrackEditError('No such track edit.', 404)
        if job['kind'] != 'apply':
            raise TrackEditError('Only an edit can be undone.', 409)
        if job['dry_run']:
            raise TrackEditError('A rehearsal changed nothing, so there is nothing to undo.', 409)
        if job['status'] == 'running':
            raise TrackEditError('That edit is still running.', 409)
        if job['undone_by']:
            raise TrackEditError('That edit was already undone.', 409)
        rows = self._undoable(job_id)
        if not rows:
            raise TrackEditError('That edit changed no file, so there is nothing to undo.', 409)
        lib, root = self._root(job['library'])
        mkvmerge, mkvpropedit, prefix = self._tools()
        # Each file where it is now: one renamed since the edit is still that
        # file, and Undo follows it (2.4.5). So may its title folder be.
        work = []
        for r in reversed(rows):
            current = self.path_now(r)
            work.append({'path': current, 'name': os.path.basename(current),
                         'action': r['action'], 'row': r})
        folders = _title_folders(work)
        for folder in folders:
            busy = self._busy(root, folder)
            if busy:
                raise TrackEditError(busy, 409)
        plan = {'library': lib[0], 'root': root, 'folder': folders[0], 'recipe': None,
                '_mkvmerge': mkvmerge, '_mkvpropedit': mkvpropedit, '_prefix': prefix}
        return self._start(plan, work, kind='undo', dry_run=self._test_mode(), actor=actor,
                           undo_of=job_id)

    def _undo_one(self, state: Dict[str, Any], plan: Dict[str, Any],
                  entry: Dict[str, Any]) -> Tuple[str, Optional[str]]:
        row = entry['row']
        # Where the file is now; `row['path']` is its name when it was edited,
        # which is also the name of the copy Backups kept.
        here = entry.get('path') or row['path']
        try:
            full = _inside_local(plan['root'], here)
        except Exception as error:  # noqa: BLE001
            return 'skipped', getattr(error, 'message', str(error))
        try:
            st = os.stat(full)
        except OSError:
            return 'skipped', 'The file is no longer there, so there is nothing to put back.'
        if (st.st_size, int(st.st_mtime)) != (row['size_after'], row['mtime_after']):
            return 'skipped', 'The file changed since the edit, so it was left as it is.'
        before, after = row['before'], row['after']
        if row['action'] == 'propedit':
            if st.st_nlink > 1:
                return 'skipped', 'The file now shares its data with a backup; left alone.'
            if state['dry_run']:
                return 'rehearsed', 'Would put the old names back.'
            title = {'changed': before.get('title') != after.get('title'),
                     'old': before.get('title'), 'new': after.get('title')}
            tracks = []
            for track_before in before.get('tracks', []):
                track_after = next((t for t in after.get('tracks', [])
                                    if t['key'] == track_before['key']), None)
                if track_after is None:
                    continue
                tracks.append({'key': track_before['key'], 'uid': track_before.get('uid'),
                               'id': track_before['id'], 'remove': False,
                               'changed': (track_before.get('name') or None) !=
                               (track_after.get('name') or None),
                               'old_name': track_before.get('name'),
                               'new_name': track_after.get('name')})
            problem = self._propedit(plan, full, title, tracks, use_new=False)
            self._note_in_place(full, not problem, problem or 'Put the old names back.',
                                state['id'])
            if problem:
                return 'failed', problem
            new_st = os.stat(full)
            self._set_edit_status(row['id'], 'undone')
            self._carry_stamp(plan['library'], row, new_st)
            self._insert_edit(state['id'], plan['library'], here, 'revert', 'done',
                              after, before, st, new_st, None)
            return 'done', 'Put the old names back.'

        # A rewrite: the original is the version kept in Backups, and putting
        # it back is a restore like any other. The Backup Engine swaps the two:
        # the original returns under the file's name today, and the edited
        # file is kept in its place, never thrown away.
        engine = getattr(self.coordinator, 'backup_engine', None)
        if engine is None:
            return 'failed', 'Backups are not available.'
        record = engine.captures.get(row['capture_id']) if row.get('capture_id') else None
        if not record:
            return 'failed', 'The original kept in Backups is gone, so it cannot be put back.'
        name = os.path.basename(row['path'])
        kept = os.path.join(engine.layout.absolute(record['capture_path']), name)
        try:
            kept_st = os.stat(kept)
        except OSError:
            return 'failed', 'The original kept in Backups is gone, so it cannot be put back.'
        if kept_st.st_size != row['size_before']:
            return 'failed', 'The copy in Backups is not the original any more; left alone.'
        if state['dry_run']:
            return 'rehearsed', 'Would put the original back from Backups.'
        ok, message, _details = engine.restore(
            [row['capture_id']], files=[name], place_at={name: full},
            caller_holds=True, history=False)
        if not ok:
            return 'failed', f'Could not put the original back: {message}'
        self._set_edit_status(row['id'], 'undone')
        self._insert_edit(state['id'], plan['library'], here, 'restore', 'done',
                          after, before, st, os.stat(full), None)
        return 'done', 'Put the original back from Backups.'

    # ================================================================ reading jobs

    def job(self, job_id: str) -> Dict[str, Any]:
        state = self._jobs.get(job_id)
        if state is not None:
            out = {k: v for k, v in state.items()}
            out['files'] = [dict(f) for f in state['files']]
            out['current'] = dict(state['current']) if state['current'] else None
        else:
            loaded = self._load_job(job_id)
            if loaded is None:
                raise TrackEditError('No such track edit.', 404)
            out = loaded
            out['current'] = None
            out['files'] = [{'path': r['path'], 'name': os.path.basename(r['path']),
                             'action': r['action'], 'status': r['status'],
                             'message': r['message']} for r in self._edits_of(job_id)]
        undone_by = self._load_job(job_id)
        if undone_by:
            out['undone_by'] = undone_by['undone_by']
            out['recipe'] = undone_by['recipe']
        out.setdefault('recipe', None)
        out['can_undo'] = (out['kind'] == 'apply' and not out['dry_run'] and
                           out['status'] in ('done', 'partial') and not out.get('undone_by') and
                           out['done'] > 0)
        return out

    def history(self, library: str, folder: str, limit: int = 5) -> List[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                'SELECT id FROM media_edit_job WHERE library = ? AND folder = ? '
                'ORDER BY started_at DESC LIMIT ?', (library, folder, limit)).fetchall()
        return [self.job(r['id']) for r in rows]

    def last_edit_of(self, library: str, paths: Sequence[str]) -> Optional[Dict[str, Any]]:
        """
        The newest edit any of these files had, however old, or None.

        A file is known by its row in the file history, which keeps its id
        through a rename and an upgrade, so the edit a new file replaced is
        found too. An edit still in place comes before one that was undone.
        """
        if not paths:
            return None
        marks = ','.join('?' * len(paths))
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT e.job_id FROM media_edit e "
                "  LEFT JOIN media_file f ON f.id = e.media_file_id "
                " WHERE e.action IN ('propedit', 'remux') "
                f"  AND ((f.media_type = ? AND f.rel_path IN ({marks})) "
                f"    OR (f.id IS NULL AND e.library = ? AND e.path IN ({marks}))) "
                " ORDER BY e.status = 'done' DESC, e.id DESC LIMIT 1",
                (library, *paths, library, *paths)).fetchone()
        return self.job(row['job_id']) if row else None

    def ledger_rows(self, library: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Every file an edit left, newest edit first, **where the file is now**.

        An edit is written against the path the file had then. When the file
        history has linked it to the file's row (`media_file_id`), and that row
        has since moved (a rename, a move to another library), the edit is
        reported at the row's path instead, so a renamed file keeps its edit
        (2.4.5). A row marked removed, or no link, leaves the edit's own path.
        """
        query = (
            "SELECT e.id, e.library, e.path, e.size_after, e.mtime_after, e.origin_size, "
            "       f.media_type AS now_library, f.rel_path AS now_path, f.state AS now_state "
            "  FROM media_edit e LEFT JOIN media_file f ON f.id = e.media_file_id "
            " WHERE e.status = 'done' AND e.action IN ('propedit', 'remux') "
            " ORDER BY e.id DESC")
        with self.db.get_connection() as conn:
            rows = conn.execute(query).fetchall()
        out = []
        for row in rows:
            moved = row['now_path'] and row['now_state'] != 'removed'
            where = (row['now_library'], row['now_path']) if moved \
                else (row['library'], row['path'])
            if library is not None and where[0] != library:
                continue
            out.append({'id': row['id'], 'library': where[0], 'path': where[1],
                        'size_after': row['size_after'], 'mtime_after': row['mtime_after'],
                        'origin_size': row['origin_size']})
        return out

    def path_now(self, row: Dict[str, Any]) -> str:
        """Where the file of one `media_edit` row is now (see `ledger_rows`)."""
        file_id = row.get('media_file_id')
        if not file_id:
            return row['path']
        try:
            with self.db.get_connection() as conn:
                found = conn.execute(
                    'SELECT media_type, rel_path, state FROM media_file WHERE id = ?',
                    (file_id,)).fetchone()
        except Exception:  # noqa: BLE001 - the path it was edited at is the fallback
            return row['path']
        if found is None or found['state'] == 'removed' or \
                found['media_type'] != row.get('library') or not found['rel_path']:
            return row['path']
        return found['rel_path']

    def edited_sizes(self, library: str,
                     entries: Sequence[Tuple[str, int, int]]) -> Dict[str, int]:
        """
        For Explore: which of these files are exactly what a track edit left,
        and the size each had before its first edit.
        """
        wanted = {path: (size, mtime) for path, size, mtime in entries}
        if not wanted:
            return {}
        out: Dict[str, int] = {}
        seen = set()
        for row in self.ledger_rows(library):
            path = row['path']
            if path in seen or path not in wanted:
                continue
            seen.add(path)
            if (row['size_after'], row['mtime_after']) == wanted[path]:
                out[path] = row['origin_size']
        return out

    # ================================================================ words

    def saved_words(self) -> List[str]:
        try:
            with self.db.get_connection() as conn:
                return [r['word'] for r in conn.execute(
                    'SELECT word FROM media_name_word ORDER BY word COLLATE NOCASE')]
        except Exception:  # noqa: BLE001 - a missing table must not stop a preview
            return []

    def save_words(self, ticked: Sequence[str], offered: Sequence[str]) -> None:
        """Remember the ticked words; forget offered ones the operator unticked."""
        ticked_lower = {w.lower() for w in ticked}
        with self.db.get_connection() as conn:
            for word in ticked:
                conn.execute('INSERT OR IGNORE INTO media_name_word (word) VALUES (?)', (word,))
            for word in offered:
                if word.lower() not in ticked_lower:
                    conn.execute('DELETE FROM media_name_word WHERE word = ?', (word,))
            conn.commit()

    # ================================================================ storage

    def _insert_job(self, state: Dict[str, Any], recipe: Optional[Dict[str, Any]]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                'INSERT INTO media_edit_job (id, library, folder, kind, undo_of, recipe, actor, '
                'dry_run, status, total, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (state['id'], state['library'], state['folder'], state['kind'],
                 state['undo_of'], json.dumps(recipe) if recipe else None, state['actor'],
                 1 if state['dry_run'] else 0, state['status'], state['total'],
                 state['started_at']))
            conn.commit()

    def _update_job(self, state: Dict[str, Any]) -> None:
        with self.db.get_connection() as conn:
            conn.execute(
                'UPDATE media_edit_job SET status = ?, done = ?, failed = ?, skipped = ?, '
                'summary = ?, finished_at = ? WHERE id = ?',
                (state['status'], state['done'], state['failed'], state['skipped'],
                 state['summary'], state['finished_at'], state['id']))
            conn.commit()

    def _mark_undone(self, job_id: str, by: str) -> None:
        with self.db.get_connection() as conn:
            conn.execute('UPDATE media_edit_job SET undone_by = ? WHERE id = ?', (by, job_id))
            conn.commit()
        if job_id in self._jobs:
            self._jobs[job_id]['undone_by'] = by

    def _load_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            row = conn.execute('SELECT * FROM media_edit_job WHERE id = ?', (job_id,)).fetchone()
        if row is None:
            return None
        return {
            'id': row['id'], 'library': row['library'], 'folder': row['folder'],
            'kind': row['kind'], 'undo_of': row['undo_of'], 'dry_run': bool(row['dry_run']),
            'status': row['status'], 'started_at': row['started_at'],
            'finished_at': row['finished_at'], 'actor': row['actor'], 'total': row['total'],
            'done': row['done'], 'failed': row['failed'], 'skipped': row['skipped'],
            'summary': row['summary'], 'undone_by': row['undone_by'],
            # What was chosen, so the same edit can be made again (2.4.5).
            'recipe': _stored_recipe(row['recipe']),
        }

    def _forget_job(self, job_id: str) -> None:
        """Drop the row of a job that never started; it touched no file."""
        try:
            with self.db.get_connection() as conn:
                conn.execute('DELETE FROM media_edit_job WHERE id = ?', (job_id,))
                conn.commit()
        except Exception:  # noqa: BLE001 - the start is already failing for its own reason
            log.exception('Could not remove the row of a track edit that did not start')

    def _undoable(self, job_id: str) -> List[Dict[str, Any]]:
        """The files of an edit that Undo can still put back."""
        return [r for r in self._edits_of(job_id)
                if r['status'] == 'done' and r['action'] in ('propedit', 'remux')]

    def _edits_of(self, job_id: str) -> List[Dict[str, Any]]:
        with self.db.get_connection() as conn:
            rows = conn.execute('SELECT * FROM media_edit WHERE job_id = ? ORDER BY id',
                                (job_id,)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item['before'] = json.loads(row['before']) if row['before'] else {}
            item['after'] = json.loads(row['after']) if row['after'] else {}
            out.append(item)
        return out

    def _set_edit_status(self, edit_id: int, status: str) -> None:
        with self.db.get_connection() as conn:
            conn.execute('UPDATE media_edit SET status = ? WHERE id = ?', (status, edit_id))
            conn.commit()

    def _carry_stamp(self, library: str, row: Dict[str, Any], new_st: os.stat_result) -> None:
        """
        Putting names back in place writes the file again, so its time moves
        on. The edit beneath the one just undone is what the file now holds:
        its record takes the new size and time, so Explore still reads the
        file as edited and that edit can be undone in its turn. The file's
        own time is left alone: a sync skips a file newer than the remote one.
        It is found by the file's row in the file history as well as by path:
        the file may have been renamed between the two edits.
        """
        with self.db.get_connection() as conn:
            beneath = conn.execute(
                "SELECT id FROM media_edit "
                "WHERE (media_file_id = ? OR (library = ? AND path = ?)) AND id < ? "
                "AND status = 'done' AND action IN ('propedit', 'remux') "
                "AND size_after = ? AND mtime_after = ? ORDER BY id DESC LIMIT 1",
                (row.get('media_file_id'), library, row['path'], row['id'],
                 row['size_before'], row['mtime_before'])).fetchone()
            if beneath is None:
                return
            conn.execute('UPDATE media_edit SET size_after = ?, mtime_after = ? WHERE id = ?',
                         (new_st.st_size, int(new_st.st_mtime), beneath['id']))
            conn.commit()

    def _insert_edit(self, job_id: str, library: str, path: str, action: str, status: str,
                     before: Dict[str, Any], after: Dict[str, Any], st: os.stat_result,
                     new_st: os.stat_result, capture_id: Optional[str]) -> None:
        size_before, mtime_before = st.st_size, int(st.st_mtime)
        # An edit of a file an earlier edit left keeps that edit's original
        # size: Explore compares with the remote copy, which never changed.
        # Looked up where the file is now, so a rename in between does not
        # lose the original size.
        origin = size_before
        if action in ('propedit', 'remux'):
            try:
                prev = next((r for r in self.ledger_rows(library) if r['path'] == path), None)
            except Exception:  # noqa: BLE001 - the edit is done; record it anyway
                prev = None
            if prev and (prev['size_after'], prev['mtime_after']) == (size_before, mtime_before):
                origin = prev['origin_size']
        with self.db.get_connection() as conn:
            conn.execute(
                'INSERT INTO media_edit (job_id, library, path, action, status, before, after, '
                'size_before, mtime_before, size_after, mtime_after, origin_size, capture_id) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (job_id, library, path, action, status, json.dumps(before), json.dumps(after),
                 size_before, mtime_before, new_st.st_size, int(new_st.st_mtime), origin,
                 capture_id))
            conn.commit()

    def recover_interrupted_jobs(self) -> int:
        """
        Close the jobs a restart cut short. Called once at start-up, when no
        job of this process can be running: a row still `running` is from a
        process that is gone. Its finished files stay edited and recorded, so
        the job becomes `partial` (or `failed` with none) and Undo is offered
        for what it did. Returns how many jobs were closed; never raises.
        """
        try:
            with self.db.get_connection() as conn:
                stale = conn.execute("SELECT id, kind, undo_of, dry_run, total FROM media_edit_job "
                                     "WHERE status = 'running'").fetchall()
                for job in stale:
                    done = conn.execute("SELECT COUNT(*) FROM media_edit WHERE job_id = ? "
                                        "AND status = 'done'", (job['id'],)).fetchone()[0]
                    total = job['total'] or 0
                    conn.execute(
                        'UPDATE media_edit_job SET status = ?, done = ?, summary = ?, '
                        'finished_at = ? WHERE id = ?',
                        ('partial' if done else 'failed', done,
                         f'Interrupted by a restart after {done} of {total} '
                         f'file{"s" if total != 1 else ""}.', _now_iso(), job['id']))
                conn.commit()
            for job in stale:
                # An Undo cut short after its last file: the edit is undone.
                if job['kind'] == 'undo' and job['undo_of'] and not job['dry_run'] \
                        and self._edits_of(job['id']) and not self._undoable(job['undo_of']):
                    self._mark_undone(job['undo_of'], job['id'])
            if stale:
                event(log, 'app.job_cut_short', 'Track edits that a restart cut short were closed',
                      'failed', reason='DragonCP restarted during it', level=logging.WARNING,
                      facts={'jobs': [job['id'] for job in stale]})
            return len(stale)
        except Exception:  # noqa: BLE001 - start-up must not stop on this
            log.exception('Could not close the track edit jobs a restart interrupted')
            return 0

    def purge_work_dir(self) -> None:
        """
        Remove what a job that died mid-rewrite left in the work folder.

        Not in test mode: a rehearsal writes nothing there, and a test
        instance may share BACKUP_PATH with the instance doing real edits,
        whose rewrite in progress would be deleted under it.
        """
        if self._test_mode():
            return
        backup_root = (self.config.get('BACKUP_PATH') or '').strip()
        if not backup_root:
            return
        work = os.path.join(backup_root, WORK_DIR)
        if os.path.isdir(work) and not os.path.islink(work):
            shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ helpers

def _snapshot(entry: Dict[str, Any], *, after: bool) -> Dict[str, Any]:
    """What the edit record keeps of a file: its title and each kept track's name."""
    return {
        'title': entry['title']['new'] if after else entry['title']['old'],
        'tracks': [{'key': t['key'], 'uid': t['uid'], 'id': t['id'], 'type': t['type'],
                    'language': t['language'],
                    'name': (t['new_name'] if after else t['old_name'])}
                   for t in entry['tracks'] if not (after and t['remove'])],
        'removed': [{'key': t['key'], 'type': t['type'], 'language': t['language'],
                     'name': t['old_name']} for t in entry['tracks'] if t['remove']],
    }


def _title_folders(work: Sequence[Dict[str, Any]]) -> List[str]:
    """The title folders these files are in, each once."""
    return list(dict.fromkeys(f['path'].strip('/').split('/')[0] for f in work))


def _describe(entry: Dict[str, Any]) -> str:
    parts = []
    if entry['renames']:
        parts.append(f"rename {entry['renames']} track{'s' if entry['renames'] != 1 else ''}")
    if entry['title']['changed']:
        parts.append('clear the file title' if not entry['title']['new'] else 'change the title')
    if entry['removals']:
        parts.append(f"remove {entry['removals']} subtitle track"
                     f"{'s' if entry['removals'] != 1 else ''}")
    text = ', '.join(parts) or 'change nothing'
    if entry['action'] == 'remux':
        text += (' (rewritten: it shares its data with a backup)' if entry['why'] == 'linked'
                 else ' (rewritten; the original is kept in Backups)')
    return text


def _size(size: Optional[int]) -> str:
    if size is None:
        return 'unknown'
    return size_words(size)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _remove_dir_if_empty(path: str) -> None:
    if os.path.basename(os.path.dirname(path)) != WORK_DIR:
        return
    try:
        os.rmdir(path)
    except OSError:
        pass
