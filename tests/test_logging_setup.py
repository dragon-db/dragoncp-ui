#!/usr/bin/env python3
"""What never reaches the log, and what must."""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from telemetry.redact import clean_text  # noqa: E402


class SanitizeTests(unittest.TestCase):
    def test_a_secret_is_left_out(self):
        for line in (
            'JWT_SECRET_KEY=hunter2 and more',
            'saved password: hunter2 and more',
            "{'username': 'someone', 'password': 'hunter2'}",
            '{"api_key": "hunter2\\" and more"}',
            'token="hunter2"; apikey=hunter2',
            'Authorization: Bearer hunter2',
            'Authorization: Basic hunter2',
            "{'X-Api-Key': 'hunter2'}",
            'Cookie: SID=hunter2',
            'https://tracker.example/announce?passkey=hunter2',
            'POST https://discord.com/api/webhooks/123456789/hunter2-_x failed',
        ):
            with self.subTest(line=line):
                self.assertNotIn('hunter2', clean_text(line))
                self.assertIn('<redacted>', clean_text(line))

    def test_the_rest_of_the_line_stays(self):
        self.assertEqual(
            clean_text("Login {'password': 'hunter2', 'username': 'someone'} failed"),
            "Login {'password': <redacted>, 'username': 'someone'} failed")

    def test_the_reason_a_webhook_was_refused_can_be_read(self):
        line = ('WEBHOOK_AUTH: Request from unauthorized IP 192.0.2.7 rejected '
                '(not in WEBHOOK_ALLOWED_IPS whitelist). Endpoint: /api/webhook/movies')
        self.assertEqual(clean_text(line), line)


if __name__ == '__main__':
    unittest.main()
