"""
The documentation standard (`docs/STANDARD.md`), checked.

These pages are read by coding agents, who act on what they say. A page that
names a function that is gone, or a list that no longer matches the code, sends
the next change the wrong way.
"""

import ast
import re
import subprocess
import unittest
from pathlib import Path

from scripts import build_docs, doc_pages

ROOT = Path(__file__).resolve().parent.parent
AREAS = ROOT / 'docs' / 'areas'
CODE = ('services', 'routes', 'models', 'tests', 'scripts', 'telemetry')
MAX_WORDS = 1800
NEEDED = ('## What it is for', '## How it flows', '## Rules that must hold',
          '## Where to start', '## Proof')
ORDER = ('## What it is for', '## How it flows', '## Rules that must hold', '## Decisions', '## Traps',
         '## Where to start', '## Proof')


def _source_files():
    files = [p for folder in CODE for p in (ROOT / folder).rglob('*.py')]
    files += list(ROOT.glob('*.py'))
    files += [p for p in (ROOT / 'frontend' / 'src').rglob('*.ts*')]
    return files


def _names():
    """Every function, class, constant and column name the code has."""
    names = set()
    for path in _source_files():
        text = path.read_text()
        if path.suffix == '.py':
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(node.name)
        names.update(re.findall(r'\b[A-Za-z_][A-Za-z0-9_]{3,}\b', text))
    return names


def _other_pages():
    """The pages that also name shell commands and files on other machines."""
    docs = ROOT / 'docs'
    pages = [docs / 'STANDARD.md', docs / 'architecture' / 'purpose.md']
    return {page.name: page.read_text() for page in pages + sorted((docs / 'operations').glob('*.md'))}


class AreaPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = {page.name: page.read_text() for page in sorted(AREAS.glob('*.md'))}
        cls.names = _names()

    def test_every_page_has_the_headings_in_order(self):
        for name, text in self.pages.items():
            with self.subTest(page=name):
                headings = re.findall(r'^## .+$', text, re.M)
                self.assertEqual([], [h for h in NEEDED if h not in headings])
                self.assertEqual([h for h in ORDER if h in headings], headings)

    def test_no_page_is_too_long(self):
        for name, text in self.pages.items():
            with self.subTest(page=name):
                self.assertLessEqual(len(text.split()), MAX_WORDS)

    def test_what_a_page_names_still_exists(self):
        for name, text in self.pages.items():
            with self.subTest(page=name):
                named = set()
                for quoted in re.findall(r'`([^`\n]+)`', text):
                    if re.fullmatch(r'[\w./-]+\.(?:py|tsx?)', quoted):
                        # Several files share a name, so a page gives the full path.
                        if not (ROOT / quoted).is_file():
                            named.add(quoted)
                    elif re.fullmatch(r'(?:[A-Za-z_]\w*\.)?[A-Za-z_]\w{3,}', quoted):
                        named.add(quoted.rsplit('.', 1)[-1])
                self.assertEqual([], sorted(named - self.names))

    def test_a_name_listed_after_a_file_is_in_that_file(self):
        """`file.py`: `one`, `two`. A name that moved elsewhere passes the test above."""
        listed = re.compile(r'`([\w./-]+\.(?:py|tsx?))`(?: \([^)]*\))?: ((?:`[^`]+`(?:, | and )?)+)')
        for name, text in {**self.pages, **_other_pages()}.items():
            with self.subTest(page=name):
                missing = []
                for path, names in listed.findall(re.sub(r'\s+', ' ', text)):
                    code = (ROOT / path).read_text() if (ROOT / path).is_file() else ''
                    for quoted in re.findall(r'`([\w.]+)(?:\(\))?`', names):
                        if not re.search(rf"\b{quoted.rsplit('.', 1)[-1]}\b", code):
                            missing.append(f'{quoted} in {path}')
                self.assertEqual([], missing)

    def test_every_scheduled_job_is_on_the_runtime_page(self):
        jobs = set()
        for path in (ROOT / 'services').rglob('*.py'):
            tree = ast.parse(path.read_text())
            constants = {node.targets[0].id: node.value.value for node in tree.body
                         if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                         and isinstance(node.value, ast.Constant)}
            for call in ast.walk(tree):
                if isinstance(call, ast.Call) and getattr(call.func, 'id', '') == 'Job':
                    name = next(k.value for k in call.keywords if k.arg == 'name')
                    if isinstance(name, ast.JoinedStr):      # f"{source}_auto_scanner"
                        name = name.values[-1]
                    jobs.add(constants[name.id] if isinstance(name, ast.Name) else name.value)
        self.assertGreater(len(jobs), 5)
        self.assertEqual([], sorted(job for job in jobs if job not in self.pages['runtime.md']))


class MapTests(unittest.TestCase):
    """Every page can be found, and no link leads nowhere."""

    def test_every_page_is_on_the_map(self):
        docs = ROOT / 'docs'
        front = (docs / 'README.md').read_text()
        for page in sorted(docs.rglob('*')):
            if page.is_file() and page != docs / 'README.md':
                with self.subTest(page=page.name):
                    self.assertIn(f'({page.relative_to(docs).as_posix()})', front)

    def test_every_link_leads_to_a_file(self):
        pages = [ROOT / 'AGENTS.md', ROOT / 'README.md', ROOT / 'CHANGELOG.md',
                 ROOT / 'frontend' / 'README.md']
        for page in pages + sorted((ROOT / 'docs').rglob('*.md')):
            for link in re.findall(r'\]\(([^)#\s]+)', page.read_text()):
                if '://' not in link:
                    with self.subTest(page=page.name, link=link):
                        self.assertTrue((page.parent / link).exists())


class OwnerTests(unittest.TestCase):
    """Every code file has a page, and the reminder names the right one."""

    @classmethod
    def setUpClass(cls):
        folders = ('services', 'routes', 'models', 'scripts', 'deploy', 'telemetry', 'frontend/src')
        found = [p for folder in folders for p in (ROOT / folder).rglob('*.*')] + list(ROOT.glob('*.py'))
        cls.files = [path.relative_to(ROOT).as_posix() for path in found if path.is_file()]
        cls.table = doc_pages.owners()

    def test_every_code_file_has_a_page(self):
        self.assertEqual([], [path for path in self.files if doc_pages.needs_page(path)
                              and doc_pages.page_of(path, self.table) is None])

    def test_the_table_names_only_what_exists(self):
        for start, page in self.table:
            with self.subTest(code=start):
                self.assertTrue((ROOT / 'docs' / page).is_file())
                self.assertTrue(any(doc_pages.page_of(path, [(start, page)]) for path in self.files))

    def test_every_service_folder_names_its_page(self):
        for package in sorted((ROOT / 'services').glob('*/__init__.py')):
            folder = package.parent.relative_to(ROOT).as_posix()
            with self.subTest(folder=folder):
                self.assertIn(f"docs/{doc_pages.page_of(folder + '/', self.table)}",
                              ast.get_docstring(ast.parse(package.read_text())) or '')

    def test_the_longest_match_wins(self):
        self.assertEqual('areas/integrations.md', doc_pages.page_of('services/connectors/base.py'))
        self.assertEqual('areas/notifications.md', doc_pages.page_of('services/connectors/events.py'))
        self.assertEqual('areas/queue.md', doc_pages.page_of('./services/queue_manager.py'))
        self.assertIsNone(doc_pages.page_of('README.md'))
        self.assertIsNone(doc_pages.page_of('frontend/src/components/brand-new/thing.tsx'))

    def test_the_reminder_names_only_pages_left_behind(self):
        changed = {'services/queue_manager.py', 'services/scheduler.py', 'docs/areas/runtime.md',
                   'tests/test_queue.py', 'frontend/src/lib/units.test.ts'}
        self.assertEqual(['docs/areas/queue.md  (services/queue_manager.py)'],
                         doc_pages.reminder(changed))


class PrivacyTests(unittest.TestCase):
    """The repository is public. What must stay out of it, as far as a test can see."""

    #: Home folders in examples. Anything else is somebody's real one.
    HOME = re.compile(r'/home/(?!(?:someone|user|username|name)\b)[A-Za-z]|/Users/[A-Za-z]')
    ADDRESS = re.compile(r'(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])')
    #: Addresses that code, tests and examples use, besides the ranges kept for examples.
    EXAMPLE_ADDRESSES = {
        '0.0.0.0', '1.2.3.4', '4.0.0.0', '8.8.8.8', '10.0.0.0', '10.0.0.1', '10.0.0.2',
        '10.0.0.4', '10.0.0.7', '10.9.9.9', '100.64.0.0', '100.64.0.1', '100.101.102.103',
        '192.168.1.0', '192.168.1.1', '192.168.1.20', '192.168.1.100'}
    EXAMPLE_RANGES = ('127.', '192.0.2.', '198.51.100.', '203.0.113.')

    @staticmethod
    def _git(*args, ok=(0,)):
        done = subprocess.run(['git', *args], cwd=ROOT, capture_output=True)
        if done.returncode not in ok:
            raise AssertionError(f'git {args[0]} failed: {done.stderr.decode(errors="replace")}')
        return done.stdout.decode(errors='replace')

    @classmethod
    def setUpClass(cls):
        """[(place, text)] of everything a push could publish, now or after a commit."""
        cls.published = [('a file name', name) for name in cls._git('ls-files').splitlines()]
        for where in ([], ['--cached']):
            for line in cls._git('grep', *where, '-nI', '', '--', '.',
                                 ':!frontend/package-lock.json').splitlines():
                name, number, text = line.split(':', 2)
                cls.published.append((f'{name}:{number}{" (staged)" if where else ""}', text))
        # Also a line that a later commit took out again: the push would carry both.
        main = next((name for name in ('origin/main', 'main')
                     if cls._git('rev-parse', '-q', '--verify', name, ok=(0, 1))), 'HEAD')
        for commit in cls._git('rev-list', f'{main}..HEAD').split():
            for text in cls._git('show', '-s', '--format=%B', commit).splitlines():
                cls.published.append((f'the message of commit {commit[:8]}', text))
            name = ''
            for line in cls._git('show', '--format=', '--unified=0', commit, '--', '.',
                                 ':!frontend/package-lock.json').splitlines():
                if line.startswith('+++ '):
                    name = line[6:]
                    cls.published.append((f'a file name in commit {commit[:8]}', name))
                elif line.startswith('+'):
                    cls.published.append((f'commit {commit[:8]}, {name}', line[1:]))

    def _nowhere(self, found, advice):
        """Names the places and not the text, so the output can be pasted anywhere."""
        places = sorted({place for place, text in self.published if found(text)})
        self.assertEqual([], places, advice)

    def test_no_home_folder_or_address(self):
        def real(text):
            return self.HOME.search(text) or any(
                address not in self.EXAMPLE_ADDRESSES
                and not address.startswith(self.EXAMPLE_RANGES)
                for address in self.ADDRESS.findall(text))
        self._nowhere(real, 'use /home/someone, or an address from 192.0.2.0/24')

    def test_none_of_our_private_names_is_in_the_repository(self):
        listed = ROOT / '.private-words'
        if not listed.is_file():
            self.skipTest('no .private-words here')
        words = [line.strip() for line in listed.read_text().splitlines()
                 if line.strip() and not line.startswith('#')]
        self.assertTrue(words)
        self._nowhere(re.compile('|'.join(f'(?:{word})' for word in words), re.I).search,
                      'a name from .private-words')

    def test_it_would_find_them(self):
        """The patterns themselves, on made-up text."""
        self.assertTrue(self.HOME.search('see /home/' + 'alice/films'))
        self.assertFalse(self.HOME.search('see /home/someone/films'))
        self.assertEqual(['10.20.' + '30.40'], self.ADDRESS.findall('at 10.20.' + '30.40:80'))
        self.assertEqual([], self.ADDRESS.findall('version 1.2.3.4.5'))
        self.assertGreater(len(self.published), 1000)

    def test_what_is_private_is_never_tracked(self):
        private = ['AGENTS.local.md', '.private-words', '.dev-credentials', 'planning',
                   'DESIGN.md', 'PRODUCT.md', 'dragoncp_known_hosts', '*.secret', '*.db',
                   '*.env', ':!dragoncp_env_sample.env', 'frontend/public/__devauth.json']
        self.assertEqual('', self._git('ls-files', '--', *private))


class GeneratedListTests(unittest.TestCase):
    def test_the_lists_match_the_code(self):
        self.assertEqual([], build_docs.out_of_date(), 'run scripts/build_docs.py')


if __name__ == '__main__':
    unittest.main()
