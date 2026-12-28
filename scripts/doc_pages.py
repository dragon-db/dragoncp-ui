#!/usr/bin/env python3
"""
Which documentation page owns a file, and which pages may need a look.

    venv/bin/python scripts/doc_pages.py services/queue_manager.py   its page
    venv/bin/python scripts/doc_pages.py                             this branch's pages

The second form compares with `main` on GitHub (the local one if there is none),
uncommitted work included. It lists every page whose code changed, and says which
of those pages did not change with it. Most changes need no new text, so this is a
reminder and never an error.

The table is "Which page owns a file" in `docs/README.md`. This only reads.
"""

import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = re.compile(r'^(?:[\w-]+\.py|(?:services|routes|models|scripts|deploy)/.+\.py'
                  r'|frontend/src/.+\.tsx?)$')
#: Written by a tool, empty, or a test: no page has to know about these.
NOT_OWNED = re.compile(r'routeTree\.gen\.ts$|globals\.d\.ts$|\.test\.ts$|'
                       r'^(?:services|routes|models|scripts)/__init__\.py$')


def owners():
    """[(start of a path, page)], the longest first."""
    table = (ROOT / 'docs' / 'README.md').read_text().split('## Which page owns a file')[1]
    found = []
    for page, code in re.findall(r'^\| `([\w/.-]+\.md)` \| (.+) \|$', table, re.M):
        found += [(re.sub(r'^F/', 'frontend/src/', start), page)
                  for start in re.findall(r'`([^`]+)`', code)]
    return sorted(found, key=lambda pair: -len(pair[0]))


def needs_page(path):
    return bool(CODE.match(path)) and not NOT_OWNED.search(path)


def page_of(path, table=None):
    path = path.removeprefix('./')
    for start, page in table or owners():
        if path == start or path.startswith(start) and not start.endswith(('.py', '.ts', '.tsx')):
            return page
    return None


def _git(*args):
    done = subprocess.run(['git', *args], cwd=ROOT, text=True, capture_output=True)
    return done.stdout.split('\n') if done.returncode == 0 else []


def changed_files():
    """What this branch and the uncommitted work changed, compared with main."""
    base = next((line for name in ('origin/main', 'main')
                 for line in _git('merge-base', 'HEAD', name) if line), 'HEAD')
    return {line for line in _git('diff', '--name-only', base)
            + _git('ls-files', '--others', '--exclude-standard') if line}


def pages_to_look_at(changed):
    """({page: its changed code files}, {the pages among them that did not change})."""
    table = owners()
    pages = defaultdict(list)
    for path in sorted(changed):
        page = page_of(path, table) if needs_page(path) else None
        if page:
            pages[page].append(path)
    return dict(pages), {page for page in pages if f'docs/{page}' not in changed}


def reminder(changed):
    """The lines for the pages that did not change with their code."""
    pages, untouched = pages_to_look_at(changed)
    return [f"docs/{page}  ({', '.join(pages[page][:3])}"
            f"{f' and {len(pages[page]) - 3} more' if len(pages[page]) > 3 else ''})"
            for page in sorted(untouched)]


def main():
    if sys.argv[1:]:
        for path in sys.argv[1:]:
            page = page_of(path)
            print(f"{path}: {f'docs/{page}' if page else 'no page owns it'}")
        return 0
    changed = changed_files()
    pages, untouched = pages_to_look_at(changed)
    for page, files in sorted(pages.items()):
        print(f"docs/{page}: {len(files)} code file{'s' if len(files) != 1 else ''} changed"
              + (', the page did not' if page in untouched else ''))
    if not pages:
        print('No code changed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
