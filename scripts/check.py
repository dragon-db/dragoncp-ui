#!/usr/bin/env python3
"""
Run every check at once and show only what failed.

    venv/bin/python scripts/check.py                  everything
    venv/bin/python scripts/check.py tests/test_x.py  only these test files
    venv/bin/python scripts/check.py --backend        no front-end checks

The Python tests are split into parts that run side by side. No test depends on
another file or class, and each part has its own temp folder in memory, which is
removed at the end. It starts nothing, builds nothing and talks to no server.

At the end it names the documentation pages whose code changed without them.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import doc_pages

ROOT = Path(__file__).resolve().parent.parent
PARTS = max(1, min(7, (os.cpu_count() or 2) // 2))
#: A file with more tests than this is split by class, or it holds up the rest.
SPLIT_ABOVE = 90
#: Classes that take long for their number of tests (real waits, real rsync), in
#: seconds. Only the balance between the parts depends on it. When one part takes
#: twice as long as the rest, look with `pytest --durations=20` and add it here.
SLOW = {'TrackEditFileTests': 25, 'SlotFollowsTheCopyTests': 21, 'AuthRouteTests': 14,
        'IdleGraceTests': 12, 'ResumeContinuesTheFileTests': 10, 'RestartDuringSwapTests': 9,
        'BackupRouteTests': 9, 'AutoDeleteTests': 6, 'DispatchTests': 5, 'GateTests': 4,
        'DatabaseTroubleDuringSwapTests': 4}
#: An ordinary test takes about this many seconds.
ORDINARY = 0.05
TIMEOUT_SECONDS = 900

FRONTEND = {
    'types': ['npx', 'tsc', '-b', '--noEmit'],
    'lint': ['npm', 'run', '--silent', 'lint'],
    'front-end tests': ['npm', 'test', '--silent'],
}


def units(files):
    """(expected seconds, what to hand pytest) for each file, or class of a big one."""
    found = []
    for path in files:
        text = path.read_text()
        name = str(path.relative_to(ROOT))
        count = len(re.findall(r'^\s*(?:async )?def test_', text, re.M))
        blocks = re.split(r'^(?=class \w+)', text, flags=re.M)
        loose = re.search(r'^(?:async )?def test_', text, re.M)
        slow = sum(seconds for title, seconds in SLOW.items() if f'class {title}(' in text)
        whole = (count * ORDINARY + slow, name)
        if (count <= SPLIT_ABOVE and slow < 15) or loose:
            found.append(whole)
            continue
        inherited = False
        classes = []
        for block in blocks[1:]:
            tests = len(re.findall(r'^\s+(?:async )?def test_', block, re.M))
            head = re.match(r'class (\w+)(?:\((.*?)\))?', block, re.S)
            if tests:
                classes.append((tests * ORDINARY + SLOW.get(head.group(1), 0),
                                f'{name}::{head.group(1)}'))
            elif re.search(r'\w*Tests?\b', head.group(2) or '') and 'TestCase' not in head.group(2):
                inherited = True        # its tests come from another class
        found += [whole] if inherited else classes
    return found


def split(found, parts):
    bins = [[0, []] for _ in range(parts)]
    for seconds, target in sorted(found, reverse=True):
        smallest = min(bins, key=lambda part: part[0])
        smallest[0] += seconds
        smallest[1].append(target)
    return [targets for _seconds, targets in bins if targets]


def run(label, command, cwd=ROOT, env=None):
    started = time.monotonic()
    try:
        done = subprocess.run(command, cwd=cwd, env=env, text=True, timeout=TIMEOUT_SECONDS,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        code, output = done.returncode, done.stdout
    except subprocess.TimeoutExpired as error:
        output = (error.stdout or b'').decode(errors='replace') if isinstance(
            error.stdout, bytes) else (error.stdout or '')
        code, output = 1, f'{output}\nstopped after {TIMEOUT_SECONDS} s'
    except OSError as error:
        code, output = 1, str(error)
    return label, code, output, time.monotonic() - started


def remind():
    """Name the pages whose code changed without them. Never a failure."""
    try:
        pages = doc_pages.reminder(doc_pages.changed_files())
    except (OSError, IndexError) as error:
        print(f'\nCould not tell which pages to look at: {error}')
        return
    if pages:
        print('\nThis code changed and its page did not. Did a rule, a decision or a trap change?')
        print('\n'.join(f'  {line}' for line in pages))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    parser.add_argument('files', nargs='*', help='test files; all of them when left out')
    parser.add_argument('--backend', action='store_true', help='leave out the front-end checks')
    options = parser.parse_args()

    files = [Path(name).resolve() for name in options.files] or sorted(
        (ROOT / 'tests').glob('test_*.py'))
    parts = split(units(files), PARTS)
    memory = Path('/dev/shm')
    base = Path(tempfile.mkdtemp(prefix='dcp-check-', dir=memory if memory.is_dir() else None))
    started = time.monotonic()
    try:
        jobs = []
        for number, targets in enumerate(parts, 1):
            temp = base / str(number)
            temp.mkdir()
            jobs.append((f'tests {number}', [sys.executable, '-m', 'pytest', *targets, '-q',
                                             '-p', 'no:cacheprovider',
                                             # What the app prints would push the reason
                                             # of a failure off the end.
                                             '--show-capture=no', '--tb=short'],
                         ROOT, {**os.environ, 'TMPDIR': str(temp)}))
        if not options.files:
            jobs.append(('unused code', [sys.executable, '-m', 'ruff', 'check', '--no-cache',
                                         '--output-format', 'concise', '.'], ROOT, None))
        if not options.backend and not options.files:
            jobs += [(label, command, ROOT / 'frontend', None)
                     for label, command in FRONTEND.items()]
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            results = list(pool.map(lambda job: run(*job), jobs))
    finally:
        shutil.rmtree(base, ignore_errors=True)

    passed = skipped = 0
    failed = []
    for label, code, output, seconds in results:
        last = output.strip().split('\n')[-1]
        if label.startswith('tests'):
            passed += sum(map(int, re.findall(r'(\d+) passed', last)))
            skipped += sum(map(int, re.findall(r'(\d+) skipped', last)))
        print(f"{'ok  ' if code == 0 else 'FAIL'} {label:16} {seconds:5.0f} s")
        if code != 0:
            failed.append(label)
            print('\n'.join(output.strip().split('\n')[-60:]))
    print(f'{passed} tests passed, {skipped} skipped, in {time.monotonic() - started:.0f} s. '
          + (f"FAILED: {', '.join(failed)}" if failed else 'Nothing failed.'))
    if not options.files:
        remind()
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
