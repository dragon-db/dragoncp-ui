"""
Code that nothing uses must go.

Every agent that reads this code takes what it finds for something that runs. A
function nobody calls costs reading time, gets kept up to date, and is copied.
About sixty of them had piled up before 2.4.7.
"""

import ast
import re
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / 'frontend' / 'src'
#: Decorators that do not call the function themselves, unlike a route.
PASSIVE = {'property', 'cached_property', 'staticmethod', 'classmethod', 'contextmanager',
           'dataclass', 'lru_cache', 'wraps'}

#: Used by the tests only, to look at or clear what the app keeps to itself.
FOR_TESTS = {'_reset_sessions', 'StaticInventory', 'backup_rels', 'clear_cache', 'count_all',
             'current_config', 'failure_count', 'is_editable', 'is_human', 'knows_file',
             'set_enabled', 'upsert_season'}
#: The full list of values a column can hold; the store writes these two by a query.
VALUES = {'PRESENCE_ARR_ONLY', 'PRESENCE_GONE'}
ALLOWED = FOR_TESTS | VALUES


def _app_files():
    folders = ('models', 'routes', 'services', 'scripts', 'telemetry')
    return sorted(ROOT.glob('*.py')) + [
        path for folder in folders for path in sorted((ROOT / folder).rglob('*.py'))]


def _decorator(node):
    target = node.func if isinstance(node, ast.Call) else node
    return target.attr if isinstance(target, ast.Attribute) else getattr(target, 'id', '')


def _docstrings(tree):
    found = set()
    for node in ast.walk(tree):
        body = getattr(node, 'body', None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            found.add(id(body[0].value))
    return found


def _declared(tree):
    """Functions, methods, classes and the constants of a module or a class."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if all(_decorator(one) in PASSIVE for one in node.decorator_list):
                yield node.name, node.lineno
        if isinstance(node, (ast.Module, ast.ClassDef)):
            for line in node.body:
                targets = line.targets if isinstance(line, ast.Assign) else (
                    [line.target] if isinstance(line, ast.AnnAssign) else [])
                for target in targets:
                    if isinstance(target, ast.Name) and target.id.isupper():
                        yield target.id, line.lineno


def _used(tree):
    """Every name the code reads, the words in its strings, and 'plan_' of f'plan_{x}'."""
    words, starts = set(), set()
    docstrings = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            words.add(node.id)
        elif isinstance(node, ast.Attribute):
            words.add(node.attr)
        elif isinstance(node, ast.alias) and node.asname:
            words.add(node.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                words.update(re.findall(r'\w+', node.value))
        elif isinstance(node, ast.JoinedStr):
            for piece in node.values:
                if isinstance(piece, ast.Constant) and re.fullmatch(r'\w+_', piece.value):
                    starts.add(piece.value)
    return words, starts


class PythonTests(unittest.TestCase):
    maxDiff = None

    def test_everything_declared_is_used_by_the_app(self):
        declared, words, starts = [], set(), set()
        for path in _app_files():
            tree = ast.parse(path.read_text())
            declared += [(name, f'{path.relative_to(ROOT)}:{line}')
                         for name, line in _declared(tree)]
            more_words, more_starts = _used(tree)
            words |= more_words
            starts |= more_starts
        unused = [f'{where} {name}' for name, where in declared
                  if name not in words | ALLOWED
                  and not re.fullmatch(r'__\w+__', name) and not name.startswith(tuple(starts))]
        self.assertEqual([], unused, 'nothing in the app uses these: remove them, or say '
                                     'above who does')
        names = {name for name, _where in declared}
        self.assertEqual([], sorted(name for name in ALLOWED if name not in names or name in words),
                         'these need no entry in ALLOWED any more')


class FrontEndTests(unittest.TestCase):
    def test_everything_exported_is_named_elsewhere(self):
        """The parts under components/ui come as a kit and stay whole."""
        texts = {path: path.read_text() for path in FRONTEND.rglob('*.ts*')
                 if path.name != 'routeTree.gen.ts'}
        times = Counter(word for text in texts.values() for word in re.findall(r'\w+', text))
        unused = []
        for path, text in texts.items():
            if FRONTEND / 'components' / 'ui' in path.parents:
                continue
            for name in re.findall(
                    r'^export (?:default )?(?:async )?(?:function|const|class|type|interface|enum) (\w+)',
                    text, re.M):
                if times[name] == 1:
                    unused.append(f'{path.relative_to(ROOT)} {name}')
        self.assertEqual([], unused, 'named nowhere else: remove them')


if __name__ == '__main__':
    unittest.main()
