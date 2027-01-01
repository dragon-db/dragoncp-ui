#!/usr/bin/env python3
"""
How DragonCP behaved: what failed, what never ran, what is unfinished or got slower.

It only reads, also while the server runs. Titles, paths, addresses and account names
are hidden, so the answer can be pasted to an AI. Rules: `docs/areas/logs-and-records.md`.

Usage:
    venv/bin/python scripts/app_report.py --since 7d            # short text
    venv/bin/python scripts/app_report.py --since 7d --json     # everything, for an AI
    venv/bin/python scripts/app_report.py --since 36h --version 2.4.8 --names
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from telemetry.report import Report, as_text, reader  # noqa: E402


def days(said: str) -> float:
    found = re.fullmatch(r'(\d+(?:\.\d+)?)([dhw])', said.strip().lower())
    if not found or not float(found.group(1)):
        raise argparse.ArgumentTypeError('for example 7d, 36h or 2w')
    return float(found.group(1)) * {'h': 1 / 24, 'd': 1, 'w': 7}[found.group(2)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('--since', type=days, default=7.0, help='how far back: 7d, 36h or 2w')
    parser.add_argument('--version', help='only what this version did')
    parser.add_argument('--json', action='store_true', help='everything, for a program')
    parser.add_argument('--names', action='store_true',
                        help='keep titles, paths, addresses and account names')
    parser.add_argument('--rehearsals', action=argparse.BooleanOptionalAction, default=None,
                        help='only rehearsals, or none of them; without it: what this '
                             'installation is for')
    parser.add_argument('--db', help='another database file')
    parser.add_argument('--log', type=Path, help='another log file (.jsonl)')
    asked = parser.parse_args()

    from logging_setup import get_records_file_path
    database = asked.db or str(REPO_ROOT / 'dragoncp.db')
    if not os.path.isfile(database):
        print('There is no database at the usual place. Give it with --db.', file=sys.stderr)
        return 1
    rows = reader(database)
    if not rows("SELECT 1 FROM sqlite_master WHERE name = 'app_event_day'"):
        print('This database has no records yet. They begin with version 2.4.8.', file=sys.stderr)
        return 1
    report = Report(rows, days=asked.since, version=asked.version, names=asked.names,
                    rehearsal=asked.rehearsals,
                    log_file=asked.log or get_records_file_path(), log_bytes=10 ** 12).build()
    print(json.dumps(report, ensure_ascii=False, indent=1) if asked.json else as_text(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
