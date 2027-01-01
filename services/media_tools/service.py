#!/usr/bin/env python3
"""
Which media tools each server has, whether they read our media, and what a file holds.

The ground work under every later media feature (TASK-029): before DragonCP
collects track metadata after a sync, checks standards or edits a track name,
it has to know which tools are there and that they can read the library. This
answers that for both machines:

* **The media server** (where DragonCP runs): every tool in the catalog, with
  its version, found on PATH or in the usual install folders.
* **The remote server**: the three readers only. DragonCP never edits a file
  there (operator, 2026-11-14), so a basic reading is all it needs.

A check then reads one real file from each library with every reader found,
so "installed" is proven to mean "works on our files" (a snap install, for
one, can only read inside a home folder).

Every read is low priority (`nice`, `ionice`) and bounded by a timeout. On the
remote server it goes through the shared browse session, so the rules that
keep the remote server from banning this address hold: a page load never
opens a login, a check by hand waits out the session's backoff, and two
checks within 30 s are answered from the first.
"""

import json
import logging
import os
import posixpath
import shlex
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from services.local_library import VIDEO_EXTENSIONS
from services.media_files import recorder as media_files_recorder
from services.media_tools import readers
from telemetry import FAILED, OK, SKIPPED, event, job_step, tally
from services.media_tools.catalog import (
    EXTRA_SEARCH_DIRS, HELPERS, MATROSKA_EXTENSIONS, READERS, TOOLS, Tool,
    parse_version, remote_tools,
)

log = logging.getLogger('dragoncp.media_tools')

LIBRARIES = (
    ('movies', 'Movies', 'MOVIE_DEST_PATH', 'MOVIE_PATH'),
    ('tvshows', 'TV Shows', 'TVSHOW_DEST_PATH', 'TVSHOW_PATH'),
    ('anime', 'Anime', 'ANIME_DEST_PATH', 'ANIME_PATH'),
)
SIDES = ('local', 'remote')
SIDE_LABELS = {'local': 'Media server', 'remote': 'Remote server'}

VERSION_TIMEOUT = 10
READ_TIMEOUT = 60
REMOTE_FIND_TIMEOUT = 15
REMOTE_READ_TIMEOUT = 30
#: A check by hand within this long of the last one is answered from it.
REMOTE_CHECK_SPACING = 30
#: How many folder entries the local sample search looks at per library.
SAMPLE_SEARCH_LIMIT = 5000


class MediaToolsError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _iso(moment: Optional[float]) -> Optional[str]:
    if not moment:
        return None
    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


def _run_local(argv: List[str], timeout: float) -> Tuple[int, str, str, float]:
    """Run a local command; its exit code, output, error output and seconds taken."""
    started = time.monotonic()
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, check=False,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, '', f'No answer within {timeout:g} s', time.monotonic() - started
    except OSError as error:
        return 127, '', str(error), time.monotonic() - started
    return (done.returncode, done.stdout.decode('utf-8', 'replace'),
            done.stderr.decode('utf-8', 'replace'), time.monotonic() - started)


class MediaToolsService:
    def __init__(self, config, session=None, *,
                 run_local: Callable[[List[str], float], Tuple[int, str, str, float]] = _run_local,
                 which: Callable[[str, str], Optional[str]] = lambda name, path: shutil.which(name, path=path),
                 clock: Callable[[], float] = time.time):
        self.config = config
        self.session = session
        self._run_local = run_local
        self._which = which
        self._clock = clock
        self._results: Dict[str, Optional[Dict[str, Any]]] = {side: None for side in SIDES}
        # The tools a one-file read found by itself, when no check has run yet:
        # opening a file in Explore needs the readers, not three sample reads.
        self._found: Dict[str, Optional[Tuple[List[Dict], List[Dict]]]] = \
            {side: None for side in SIDES}
        self._checking = {side: False for side in SIDES}
        self._check_locks = {side: threading.Lock() for side in SIDES}
        self._read_locks = {side: threading.Lock() for side in SIDES}

    # ================================================================ reading

    def status(self) -> Dict[str, Any]:
        """What the last checks found. Never runs a tool or touches the remote server."""
        return {side: self._view(side) for side in SIDES}

    def _view(self, side: str) -> Dict[str, Any]:
        result = self._results[side]
        base = {
            'side': side,
            'label': SIDE_LABELS[side],
            'checking': self._checking[side],
        }
        if side == 'remote':
            base['session'] = self._session_state()
        if result is None:
            base.update({
                'state': 'not_checked', 'summary': 'Not checked since DragonCP started.',
                'checked_at': None, 'tools': [], 'helpers': [], 'samples': [],
            })
            return base
        view = {k: v for k, v in result.items() if not k.startswith('_')}
        view.update(base)
        return view

    def _session_state(self) -> Dict[str, Any]:
        if self.session is None:
            return {'connected': False, 'configured': False}
        try:
            connected = bool(self.session.alive())
        except Exception:  # noqa: BLE001 - unknown reads as not connected
            connected = False
        return {'connected': connected, 'configured': True}

    # ================================================================ checking

    def check(self, side: str, *, auto: bool = False) -> Dict[str, Any]:
        """
        Look for every tool, then read one file per library with each reader.

        `auto` is the page asking on its own: on the remote server it uses the
        session only if one is already open, and never logs in.
        """
        if side not in SIDES:
            raise MediaToolsError(f"Unknown server '{side}'", 404)
        asked_at = self._clock()
        if side == 'remote':
            last = self._results['remote']
            if last and last.get('_finished_at') and \
                    asked_at - last['_finished_at'] < REMOTE_CHECK_SPACING and \
                    last.get('state') != 'not_checked':
                _not_checked(side, 'throttled')
                view = self._view('remote')
                view['throttled'] = True
                view['next_check_at'] = _iso(last['_finished_at'] + REMOTE_CHECK_SPACING)
                return view
        with self._check_locks[side]:
            last = self._results[side]
            # Someone else's check finished while this one waited: theirs is fresh.
            if last and (last.get('_finished_at') or 0) >= asked_at:
                _not_checked(side, 'just_checked')
                return self._view(side)
            self._checking[side] = True
            try:
                started = self._clock()
                if side == 'local':
                    result = self._check_local()
                else:
                    result = self._check_remote(auto)
                result['_started_at'] = started
                result['_finished_at'] = self._clock()
                result['checked_at'] = _iso(result['_finished_at'])
                if result['state'] != 'not_checked':
                    self._results[side] = result
                    job_step(log, 'media_tools.checked', f'Media tools on the {side} server',
                             {'ready': 'done', 'not_ready': 'failed'}.get(result['state'],
                                                                          'limited'),
                             result['summary'], side=side, automatic=auto,
                             seconds=round(result['_finished_at'] - started, 1))
                else:
                    _not_checked(side, 'not_connected')
                    view = self._view(side)
                    view.update({k: v for k, v in result.items() if not k.startswith('_')})
                    return view
            finally:
                self._checking[side] = False
        return self._view(side)

    # ---------------------------------------------------------------- local

    def _search_path(self) -> Tuple[str, List[str]]:
        own = [d for d in os.environ.get('PATH', '').split(os.pathsep) if d]
        dirs = list(own)
        for extra in EXTRA_SEARCH_DIRS:
            if extra not in dirs:
                dirs.append(extra)
        return os.pathsep.join(dirs), own

    def _detect_local(self) -> Tuple[List[Dict], List[Dict]]:
        search, own = self._search_path()

        def one(t: Tool) -> Dict[str, Any]:
            path = self._which(t.name, search)
            entry = self._entry(t)
            if not path:
                return entry
            entry['path'] = path
            code, out, err, _ = self._run_local([path, *t.version_args], VERSION_TIMEOUT)
            version, line = parse_version(t, out or err)
            entry.update({'found': True, 'version': version, 'version_text': line})
            if code != 0 or not line:
                entry['state'] = 'broken'
                tail = (err or out or '').strip().splitlines()
                entry['error'] = tail[-1][:300] if tail else f'{t.name} did not answer (exit {code})'
            else:
                entry['state'] = 'ok'
            notes = []
            if os.path.dirname(path) not in own:
                notes.append(f"Not on DragonCP's PATH; found in {os.path.dirname(path)}.")
            if path.startswith('/snap/'):
                notes.append('Installed as a snap, which can only read files inside a home folder.')
            entry['note'] = ' '.join(notes) or None
            return entry

        # `timeout` bounds reads on the remote server; here the process does that.
        return [one(t) for t in TOOLS], [one(t) for t in HELPERS if t.name != 'timeout']

    def _local_prefix(self, helpers: List[Dict]) -> List[str]:
        found = {h['name']: h for h in helpers if h['state'] == 'ok'}
        prefix: List[str] = []
        if 'nice' in found:
            prefix += [found['nice']['path'], '-n', '19']
        if 'ionice' in found:
            prefix += [found['ionice']['path'], '-c', '3']
        return prefix

    def _check_local(self) -> Dict[str, Any]:
        tools, helpers = self._detect_local()
        prefix = self._local_prefix(helpers)
        available = {t['name']: t for t in tools if t['state'] == 'ok' and t['role'] == 'read'}
        samples = []
        for key, label, local_key, _ in LIBRARIES:
            sample = {'library': key, 'label': label, 'file': None, 'size': None,
                      'reads': [], 'problem': None}
            root = (self.config.get(local_key) or '').strip()
            if not root:
                sample['problem'] = 'No local folder is set for this library.'
            elif not os.path.isdir(root):
                sample['problem'] = 'The local folder for this library does not exist.'
            else:
                path = _find_local_sample(root)
                if path is None:
                    sample['problem'] = 'No video file found in this library.'
                else:
                    st = os.stat(path)
                    sample.update({
                        'file': os.path.relpath(path, root),
                        'size': st.st_size,
                        # What Edit tracks needs.
                        'writable': os.access(path, os.W_OK),
                        'links': st.st_nlink,
                    })
                    for name in READERS:
                        if name in available:
                            sample['reads'].append(
                                self._read_local(available[name], prefix, path))
            samples.append(sample)
        state, summary = _judge('local', tools, samples)
        return {'state': state, 'summary': summary, 'tools': tools, 'helpers': helpers,
                'samples': samples}

    def _read_local(self, entry: Dict, prefix: List[str], path: str,
                    raw: bool = False) -> Dict[str, Any]:
        name = entry['name']
        code, out, err, seconds = self._run_local(
            prefix + [entry['path'], *readers.command(name, path)], READ_TIMEOUT)
        return _read_result(name, entry.get('version'), code, out, err, seconds, raw)

    # ---------------------------------------------------------------- remote

    def _remote_manager(self, auto: bool):
        """The open browse session, or a result saying why there is none."""
        if self.session is None:
            raise _NotNow('unavailable', 'No remote server session is set up in this DragonCP.')
        if auto:
            if not self.session.alive():
                raise _NotNow('not_checked', 'Not checked: DragonCP is not connected to the '
                                             'remote server. Check connects with the saved login.')
            return self.session.manager
        from services.remote_session import SessionUnavailable
        try:
            return self.session.ensure()
        except SessionUnavailable as error:
            raise _NotNow('unavailable', error.message) from error

    def _check_remote(self, auto: bool) -> Dict[str, Any]:
        try:
            manager = self._remote_manager(auto)
        except _NotNow as why:
            return {'state': why.state, 'summary': why.message, 'tools': [], 'helpers': [],
                    'samples': []}
        tools, helpers, problem = self._detect_remote(manager)
        if problem:
            return {'state': 'unavailable', 'summary': problem, 'tools': tools,
                    'helpers': helpers, 'samples': []}
        samples = []
        for key, label, _, remote_key in LIBRARIES:
            root = (self.config.get(remote_key) or '').strip()
            sample = {'library': key, 'label': label, 'file': None, 'size': None,
                      'reads': [], 'problem': None}
            if not root:
                sample['problem'] = 'No remote folder is set for this library.'
            else:
                self._sample_remote(manager, root, tools, helpers, sample)
            samples.append(sample)
        state, summary = _judge('remote', tools, samples)
        return {'state': state, 'summary': summary, 'tools': tools, 'helpers': helpers,
                'samples': samples}

    def _detect_remote(self, manager) -> Tuple[List[Dict], List[Dict], Optional[str]]:
        wanted = remote_tools()
        lines = ['PATH="$PATH:/usr/local/bin:/usr/bin:/bin:/snap/bin:$HOME/.local/bin:$HOME/bin"',
                 'T=""; command -v timeout >/dev/null 2>&1 && T="timeout 10"']
        for t in wanted:
            pick = 'tail -n 1' if t.version_line == -1 else 'head -n 1'
            args = ' '.join(shlex.quote(a) for a in t.version_args)
            lines.append(
                f'p=$(command -v {t.name} 2>/dev/null); '
                f'if [ -n "$p" ]; then v=$($T "$p" {args} 2>&1 </dev/null | {pick}); '
                f'printf "@@TOOL %s|%s|%s\\n" {t.name} "$p" "$v"; '
                f'else printf "@@TOOL %s||\\n" {t.name}; fi')
        code, out, err = manager.run_command('\n'.join(lines), timeout=60)
        found: Dict[str, Tuple[str, str]] = {}
        for line in (out or '').splitlines():
            if line.startswith('@@TOOL '):
                parts = line[7:].split('|', 2)
                if len(parts) == 3:
                    found[parts[0]] = (parts[1], parts[2])
        if not found:
            reason = (err or '').strip().splitlines()
            return [], [], ('Could not ask the remote server which tools it has: '
                            + (reason[-1][:200] if reason else f'exit {code}'))
        tools, helpers = [], []
        for t in wanted:
            entry = self._entry(t)
            path, text = found.get(t.name, ('', ''))
            if path:
                version, line = parse_version(t, text)
                entry.update({'found': True, 'path': path, 'version': version,
                              'version_text': line, 'state': 'ok' if line else 'broken'})
                if not line:
                    entry['error'] = f'{t.name} did not say which version it is.'
            (helpers if t.role == 'helper' else tools).append(entry)
        return tools, helpers, None

    def _remote_prefix(self, helpers: List[Dict], seconds: int) -> str:
        found = {h['name']: h for h in helpers if h['state'] == 'ok'}
        parts = []
        if 'timeout' in found:
            parts.append(f"{shlex.quote(found['timeout']['path'])} {int(seconds)}")
        if 'nice' in found:
            parts.append(f"{shlex.quote(found['nice']['path'])} -n 19")
        if 'ionice' in found:
            parts.append(f"{shlex.quote(found['ionice']['path'])} -c 3")
        return ' '.join(parts)

    def _remote_read_script(self, tools: List[Dict], helpers: List[Dict],
                            names: Tuple[str, ...]) -> List[str]:
        """Shell lines reading "$f" with each named reader, between markers."""
        prefix = self._remote_prefix(helpers, REMOTE_READ_TIMEOUT)
        by_name = {t['name']: t for t in tools if t['state'] == 'ok'}
        lines = []
        for name in names:
            entry = by_name.get(name)
            if entry is None:
                continue
            args = ' '.join(shlex.quote(a) for a in readers.command(name, '@@PATH@@'))
            args = args.replace("'@@PATH@@'", '"$f"').replace('@@PATH@@', '"$f"')
            lines.append(
                f'echo "@@BEGIN {name}"; s=$(date +%s%N); '
                f'{prefix} {shlex.quote(entry["path"])} {args} 2>/dev/null; c=$?; '
                f'e=$(date +%s%N); echo; echo "@@END {name} $c $s $e"')
        return lines

    def _sample_remote(self, manager, root: str, tools: List[Dict], helpers: List[Dict],
                       sample: Dict[str, Any]) -> None:
        find = self._remote_prefix(
            [h for h in helpers if h['name'] == 'timeout'], REMOTE_FIND_TIMEOUT)
        video = ' -o '.join(f"-iname '*{ext}'" for ext in sorted(VIDEO_EXTENSIONS - {'.mkv'}))
        lines = [
            f'r={shlex.quote(root)}',
            '[ -d "$r" ] || { echo "@@NOROOT"; exit 0; }',
            f"f=$({find} find \"$r\" -type f -name '*.mkv' ! -name '.*' -print -quit 2>/dev/null)",
            f"[ -n \"$f\" ] || f=$({find} find \"$r\" -type f \\( {video} \\) ! -name '.*' "
            f"-print -quit 2>/dev/null)",
            '[ -n "$f" ] || { echo "@@NOFILE"; exit 0; }',
            'printf "@@FILE %s\\n" "$f"',
            'printf "@@SIZE %s\\n" "$(stat -c %s -- "$f" 2>/dev/null)"',
        ] + self._remote_read_script(tools, helpers, READERS)
        timeout = REMOTE_FIND_TIMEOUT * 2 + REMOTE_READ_TIMEOUT * len(READERS) + 15
        code, out, err = manager.run_command('\n'.join(lines), timeout=timeout)
        parsed = _parse_remote(out)
        if parsed['noroot']:
            sample['problem'] = 'The remote folder for this library does not exist.'
            return
        if parsed['nofile'] or not parsed['file']:
            sample['problem'] = ('No video file found in this library.' if parsed['nofile'] else
                                 'The remote server did not answer: '
                                 + ((err or '').strip()[:200] or f'exit {code}'))
            return
        path = parsed['file']
        sample['file'] = posixpath.relpath(path, root) if path.startswith(root) else path
        sample['size'] = parsed['size']
        versions = {t['name']: t.get('version') for t in tools}
        for name, (rcode, body, seconds) in parsed['reads'].items():
            sample['reads'].append(_read_result(name, versions.get(name), rcode, body, '',
                                                seconds, False))

    # ================================================================ one file

    def probe(self, side: str, library: str, path: str, *, tool: Optional[str] = None,
              raw: bool = False) -> Dict[str, Any]:
        """
        The basic information about one file: container, duration and every track.

        `path` is relative to the library's folder on that server. The reader
        is picked by extension (mkvmerge for Matroska, ffprobe for the rest)
        unless one is named. Read only, on both servers.
        """
        if side not in SIDES:
            raise MediaToolsError(f"Unknown server '{side}'", 404)
        lib = next((entry for entry in LIBRARIES if entry[0] == library), None)
        if lib is None:
            raise MediaToolsError(f"Unknown library '{library}'", 404)
        if tool is not None and tool not in READERS:
            raise MediaToolsError(f"'{tool}' is not one of the readers ({', '.join(READERS)})")
        root = (self.config.get(lib[2] if side == 'local' else lib[3]) or '').strip()
        if not root:
            raise MediaToolsError(f'No {"local" if side == "local" else "remote"} folder is '
                                  f'set for {lib[1]}.', 409)
        tools, helpers = self._readers_on(side)
        available = [t for t in tools if t['state'] == 'ok' and t['role'] == 'read']
        entry = _pick_reader(available, path, tool)
        if entry is None:
            wanted = tool or 'a reader'
            raise MediaToolsError(f'{wanted} is not installed on the '
                                  f'{SIDE_LABELS[side].lower()}.', 409)
        result = {'tools': tools, 'helpers': helpers}
        if not self._read_locks[side].acquire(timeout=REMOTE_READ_TIMEOUT + 10):
            raise MediaToolsError('Another file is being read on that server. Try again in a '
                                  'moment.', 429)
        try:
            if side == 'local':
                return self._probe_local(root, lib, path, entry, result, raw)
            return self._probe_remote(root, lib, path, entry, result, raw)
        finally:
            self._read_locks[side].release()

    def probe_kept(self, full: str) -> Dict[str, Any]:
        """
        The same reading for a file kept in Backups, so it can be compared
        with the file in the library.

        `full` comes from the Backup Engine, which found it in its index; no
        path from a request reaches this. Read only, on the media server. The
        reading is not kept in the file table: that table is about library
        files.
        """
        tools, helpers = self._readers_on('local')
        available = [t for t in tools if t['state'] == 'ok' and t['role'] == 'read']
        entry = _pick_reader(available, full, None)
        if entry is None:
            raise MediaToolsError('No reader is installed on the media server.', 409)
        if not os.path.isfile(full):
            raise MediaToolsError('That file is no longer in Backups.', 404)
        if not self._read_locks['local'].acquire(timeout=REMOTE_READ_TIMEOUT + 10):
            raise MediaToolsError('Another file is being read on that server. Try again in a '
                                  'moment.', 429)
        try:
            read = self._read_local(entry, self._local_prefix(helpers), full)
        finally:
            self._read_locks['local'].release()
        say_read('local', full, read)
        return {'side': 'local', 'path': os.path.basename(full),
                'size': os.stat(full).st_size, **read}

    def _readers_on(self, side: str) -> Tuple[List[Dict], List[Dict]]:
        """
        The tools on one server: from the last check, else found just now.

        Finding them is one command (the remote server: one command on the
        browse session); the full check also reads a file per library, which a
        one-file read does not need.
        """
        def known():
            result = self._results[side]
            if result is not None and result.get('state') != 'unavailable' and \
                    result.get('tools'):
                return result['tools'], result['helpers']
            return self._found[side]

        if known() is not None:
            return known()
        # A check running now finds them too; wait for it rather than ask twice.
        with self._check_locks[side]:
            if known() is not None:
                return known()
            return self._find_readers(side)

    def _find_readers(self, side: str) -> Tuple[List[Dict], List[Dict]]:
        if side == 'local':
            found = self._detect_local()
        else:
            try:
                manager = self._remote_manager(auto=False)
            except _NotNow as why:
                raise MediaToolsError(why.message, 409) from why
            tools, helpers, problem = self._detect_remote(manager)
            if problem:
                raise MediaToolsError(problem, 502)
            found = (tools, helpers)
        self._found[side] = found
        return found

    def _probe_local(self, root, lib, rel, entry, result, raw) -> Dict[str, Any]:
        full = _inside_local(root, rel)
        read = self._cached_read(full, entry['name'], raw)
        if read is None:
            prefix = self._local_prefix(result['helpers'])
            read = self._read_local(entry, prefix, full, raw)
            say_read('local', full, read)
            files = media_files_recorder()
            if files is not None and read.get('ok'):
                files.save_metadata(full, entry['name'], summary=read.get('info'),
                                    raw=read.get('raw'), tool_version=read.get('tool_version'))
        return {'side': 'local', 'library': lib[0], 'path': rel,
                'size': os.stat(full).st_size, **read}

    @staticmethod
    def _cached_read(full: str, tool: str, raw: bool) -> Optional[Dict[str, Any]]:
        """
        What `tool` read from this file last time, kept in the master media
        table until the file changes. None when there is no such reading, or
        when the tool's full output is wanted and wasn't kept.
        """
        files = media_files_recorder()
        cached = files.cached_metadata(full, tool) if files is not None else None
        if not cached or cached.get('summary') is None or (raw and cached.get('raw') is None):
            return None
        read = {'tool': tool, 'tool_version': cached.get('tool_version'), 'ok': True,
                'seconds': None, 'error': None, 'info': cached['summary'],
                'cached_at': cached.get('read_at')}
        if raw:
            read['raw'] = cached['raw']
        return read

    def _probe_remote(self, root, lib, rel, entry, result, raw) -> Dict[str, Any]:
        full = _inside_remote(root, rel)
        try:
            manager = self._remote_manager(auto=False)
        except _NotNow as why:
            raise MediaToolsError(why.message, 409) from why
        lines = [
            f'f={shlex.quote(full)}',
            '{ [ -f "$f" ] && [ ! -L "$f" ]; } || { echo "@@NOFILE"; exit 0; }',
            # The text of the path says it is inside; a linked folder on the way
            # could still lead out, and only the remote server can tell.
            f'root=$(readlink -f -- {shlex.quote(posixpath.normpath(root))})',
            'real=$(readlink -f -- "$f")',
            '[ -n "$root" ] || { echo "@@NOFILE"; exit 0; }',
            'case "$real" in "$root"/*) ;; *) echo "@@NOFILE"; exit 0;; esac',
            'printf "@@SIZE %s\\n" "$(stat -c %s -- "$f" 2>/dev/null)"',
        ] + self._remote_read_script(result['tools'], result['helpers'], (entry['name'],))
        code, out, err = manager.run_command('\n'.join(lines), timeout=REMOTE_READ_TIMEOUT + 15)
        parsed = _parse_remote(out)
        if parsed['nofile']:
            raise MediaToolsError('No such file on the remote server (or it is a link).', 404)
        if entry['name'] not in parsed['reads']:
            raise MediaToolsError('The remote server did not answer: '
                                  + ((err or '').strip()[:200] or f'exit {code}'), 502)
        rcode, body, seconds = parsed['reads'][entry['name']]
        read = _read_result(entry['name'], entry.get('version'), rcode, body, '', seconds, raw)
        say_read('remote', rel, read)
        return {'side': 'remote', 'library': lib[0], 'path': rel, 'size': parsed['size'],
                **read}

    # ================================================================ helpers

    @staticmethod
    def _entry(t: Tool) -> Dict[str, Any]:
        return {
            'name': t.name, 'family': t.family, 'role': t.role, 'purpose': t.purpose,
            'required': t.required, 'install': t.install,
            'found': False, 'path': None, 'version': None, 'version_text': None,
            'state': 'missing', 'error': None, 'note': None,
        }


class _NotNow(Exception):
    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state
        self.message = message


# ==================================================================== pure helpers

def _find_local_sample(root: str, limit: int = SAMPLE_SEARCH_LIMIT) -> Optional[str]:
    """The first MKV under `root` in name order, else the first other video. Bounded."""
    stack = [root]
    seen = 0
    fallback = None
    while stack and seen < limit:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        subdirs = []
        for entry in entries:
            seen += 1
            if entry.name.startswith('.'):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            ext = os.path.splitext(entry.name)[1].lower()
            if ext == '.mkv':
                return entry.path
            if fallback is None and ext in VIDEO_EXTENSIONS:
                fallback = entry.path
        # Depth first, in name order: the first title's first season is reached
        # in a handful of reads instead of after every folder in the library.
        stack.extend(reversed(subdirs))
    return fallback


def _inside_local(root: str, rel: str) -> str:
    if not isinstance(rel, str) or not rel.strip():
        raise MediaToolsError('Say which file to read.')
    base = os.path.realpath(root)
    joined = os.path.join(base, rel.lstrip('/'))
    full = os.path.realpath(joined)
    if not full.startswith(base + os.sep):
        raise MediaToolsError('That path is outside the library folder.', 403)
    if os.path.islink(joined) or not os.path.isfile(full):
        raise MediaToolsError('No such file in the library (or it is a link).', 404)
    return full


def _inside_remote(root: str, rel: str) -> str:
    if not isinstance(rel, str) or not rel.strip():
        raise MediaToolsError('Say which file to read.')
    if '\x00' in rel or '\n' in rel:
        raise MediaToolsError('That is not a file name.')
    base = posixpath.normpath(root)
    full = posixpath.normpath(posixpath.join(base, rel.lstrip('/')))
    if not full.startswith(base.rstrip('/') + '/'):
        raise MediaToolsError('That path is outside the library folder.', 403)
    return full


def _pick_reader(available: List[Dict], path: str, wanted: Optional[str]) -> Optional[Dict]:
    by_name = {t['name']: t for t in available}
    if wanted:
        return by_name.get(wanted)
    ext = os.path.splitext(path)[1].lower()
    order = READERS if ext in MATROSKA_EXTENSIONS else ('ffprobe', 'mediainfo', 'mkvmerge')
    for name in order:
        if name in by_name:
            return by_name[name]
    return None


def _read_result(name: str, version: Optional[str], code: int, out: str, err: str,
                 seconds: Optional[float], raw: bool) -> Dict[str, Any]:
    summary, problem = readers.parse(name, code, out, err)
    result = {
        'tool': name, 'tool_version': version, 'ok': summary is not None,
        'seconds': round(seconds, 3) if seconds is not None else None,
        'error': None if summary is not None else problem,
        'info': summary,
    }
    if code == 124 and summary is None:
        result['error'] = f'{name} took longer than its time limit.'
    if raw and summary is not None:
        try:
            result['raw'] = json.loads(out)
        except ValueError:
            pass
    return result


def _not_checked(side: str, why: str) -> None:
    """The page asked, and the last answer was shown. Only counted: it asks often."""
    tally('media_tools.checked', 'media_tools', SKIPPED, facts={'side': side}, code=why)


def say_read(side: str, path: str, read: Dict[str, Any]) -> None:
    """
    A damaged file shows here first, so the record names the file and the tool. One that
    could be read is only counted, so a failure can be held against a number.
    """
    if read.get('ok'):
        tally('media_tools.read', 'media_tools', OK, facts={'side': side, 'tool': read.get('tool')})
    else:
        event(log, 'media_tools.not_read', 'A video file could not be read', FAILED,
              reason=read.get('error') or 'The tool gave no reason', level=logging.WARNING,
              facts={'side': side, 'tool': read.get('tool'), 'path': path})


def _parse_remote(out: str) -> Dict[str, Any]:
    """The markers a remote read script prints, back into values."""
    parsed: Dict[str, Any] = {'noroot': False, 'nofile': False, 'file': None, 'size': None,
                              'reads': {}}
    current, body = None, []
    for line in (out or '').split('\n'):
        if current is not None:
            if line.startswith(f'@@END {current} '):
                parts = line.split()
                code = int(parts[2]) if len(parts) > 2 and parts[2].lstrip('-').isdigit() else 1
                seconds = None
                if len(parts) > 4 and parts[3].isdigit() and parts[4].isdigit():
                    seconds = (int(parts[4]) - int(parts[3])) / 1e9
                parsed['reads'][current] = (code, '\n'.join(body), seconds)
                current, body = None, []
            else:
                body.append(line)
            continue
        if line == '@@NOROOT':
            parsed['noroot'] = True
        elif line == '@@NOFILE':
            parsed['nofile'] = True
        elif line.startswith('@@FILE '):
            parsed['file'] = line[7:]
        elif line.startswith('@@SIZE '):
            value = line[7:].strip()
            parsed['size'] = int(value) if value.isdigit() else None
        elif line.startswith('@@BEGIN '):
            current, body = line[8:].strip(), []
    return parsed


def _judge(side: str, tools: List[Dict], samples: List[Dict]) -> Tuple[str, str]:
    """ready | limited | not_ready, and one sentence a person can act on."""
    by_name = {t['name']: t for t in tools}
    mkvmerge = by_name.get('mkvmerge')
    where = 'here' if side == 'local' else 'on the remote server'
    if mkvmerge is None or mkvmerge['state'] != 'ok':
        how = 'not working' if mkvmerge and mkvmerge['state'] == 'broken' else 'not installed'
        return 'not_ready', (f"MKVToolNix is {how} {where}, so DragonCP cannot read MKV "
                             f"files {where}.")
    failed_mkv = [s['label'] for s in samples
                  if any(r['tool'] == 'mkvmerge' and not r['ok'] for r in s['reads'])
                  and (s['file'] or '').lower().endswith('.mkv')]
    if failed_mkv:
        return 'not_ready', (f"mkvmerge is installed but could not read the file it tried in "
                             f"{', '.join(failed_mkv)}.")
    gaps = []
    missing = [t['name'] for t in tools if t['state'] != 'ok']
    if missing:
        gaps.append(f"not installed or not working: {', '.join(missing)}")
    failed = sorted({f"{r['tool']} in {s['label']}" for s in samples for r in s['reads']
                     if not r['ok']})
    if failed:
        gaps.append(f"could not read the file it tried: {', '.join(failed)}")
    no_file = [s['label'] for s in samples if not s['file']]
    read_any = [s for s in samples if s['reads']]
    version = f"MKVToolNix {mkvmerge['version']}" if mkvmerge.get('version') else 'MKVToolNix'
    lead = (f"{version} reads your media {where}" if read_any else
            f"{version} is installed {where}, but no library file was found to try it on")
    if gaps:
        return 'limited', f"{lead}; " + '; '.join(gaps) + '.'
    if no_file:
        return ('ready' if read_any else 'limited'), \
            f"{lead}. Nothing to try in: {', '.join(no_file)}."
    return 'ready', f"{lead}. Every reader read a file from each library."
