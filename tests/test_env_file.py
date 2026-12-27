#!/usr/bin/env python3
"""How the env file is read. Every part of the app uses this one reader."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import env_file  # noqa: E402


class ParseTests(unittest.TestCase):
    def test_what_a_line_means(self):
        for line, value in (
            ('KEY=value', 'value'),
            ('  KEY = value  ', 'value'),
            ('export KEY=value', 'value'),
            ('KEY=value  # a comment', 'value'),
            ('KEY="a value # one"  # a comment', 'a value # one'),
            ("KEY='value'", 'value'),
            ('KEY=pass#word', 'pass#word'),
            ('KEY=#word', '#word'),
            ('KEY=a=b', 'a=b'),
            ('KEY=it"s', 'it"s'),
            ('KEY=', ''),
            ('KEY= # nothing set', ''),
        ):
            with self.subTest(line=line):
                self.assertEqual(env_file.parse(line), {'KEY': value})

    def test_what_is_not_a_setting(self):
        self.assertEqual(env_file.parse('# KEY=value\n\nno equals sign\n'), {})


class ReadTests(unittest.TestCase):
    def test_no_file_is_an_empty_answer(self):
        self.assertEqual(env_file.read(Path('/nonexistent/dragoncp_env.env')), {})

    @unittest.skipIf(os.geteuid() == 0, 'root can read every file')
    def test_a_file_that_cannot_be_read_is_not_an_empty_one(self):
        # Read as empty, the limits on who may send webhooks would be missing.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'dragoncp_env.env')
            path.write_text('KEY=value\n', encoding='utf-8')
            path.chmod(0)
            with self.assertRaises(OSError):
                env_file.read(path)


if __name__ == '__main__':
    unittest.main()
