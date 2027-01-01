"""Every line the Sync Engine writes has a fixed name, so a program can count it."""

import ast
import unittest
from pathlib import Path

from services.sync_engine.events import EVENTS

ROOT = Path(__file__).resolve().parent.parent
FILES = ('services/sync_engine/engine.py', 'services/sync_engine/recovery.py')


def names_in(node):
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return names_in(node.body) + names_in(node.orelse)
    return []


class SyncRecordTests(unittest.TestCase):
    def setUp(self):
        self.trees = {name: ast.parse((ROOT / name).read_text()) for name in FILES}

    def test_no_line_without_a_name(self):
        bare = []
        for file, tree in self.trees.items():
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr in ('_stage', '_event', '_fail_run') \
                        and 'name' not in {word.arg for word in node.keywords}:
                    bare.append(f'{file}:{node.lineno}')
        self.assertEqual(bare, [], 'Give these a name from services/sync_engine/events.py')

    def test_every_name_in_the_code_is_in_the_list_and_the_other_way_round(self):
        used = set()
        for tree in self.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg == 'name':
                    used.update(names_in(node.value))
                if isinstance(node, ast.Constant) and node.value in EVENTS.names():
                    used.add(node.value)
        used.discard('sync-engine')
        self.assertEqual(sorted(used), sorted(EVENTS.names()))


if __name__ == '__main__':
    unittest.main()
