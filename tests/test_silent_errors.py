"""
An error may be swallowed only where the code says why.

A bare `pass` after a broad `except` hides a fault for months: the missed-sync
check once lost its count of tries that way, and could have tried for ever.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ('*.py', 'models/**/*.py', 'routes/**/*.py', 'services/**/*.py')


def swallows(handler):
    """Whether a broad handler neither calls, raises nor uses the error."""
    broad = handler.type is None or (isinstance(handler.type, ast.Name)
                                     and handler.type.id in ('Exception', 'BaseException'))
    if not broad:
        return False
    inside = [node for statement in handler.body for node in ast.walk(statement)]
    return not any(isinstance(node, (ast.Call, ast.Raise))
                   or (isinstance(node, ast.Name) and node.id == handler.name)
                   for node in inside)


def gives_a_reason(lines, handler):
    where = lines[handler.lineno - 1:handler.body[-1].end_lineno]
    said = ' '.join(line.split('#', 1)[1] for line in where if '#' in line)
    return bool(said.replace('noqa: BLE001', '').strip(' -'))


class SilentErrorTests(unittest.TestCase):

    def test_every_swallowed_error_says_why(self):
        silent = []
        for pattern in SOURCES:
            for path in ROOT.glob(pattern):
                text = path.read_text(encoding='utf-8')
                lines = text.split('\n')
                silent += [f'{path.relative_to(ROOT)}:{node.lineno}'
                           for node in ast.walk(ast.parse(text))
                           if isinstance(node, ast.ExceptHandler) and swallows(node)
                           and not gives_a_reason(lines, node)]
        self.assertEqual(sorted(silent), [],
                         'Log these errors, or add a comment saying why silence is right')


if __name__ == '__main__':
    unittest.main()
