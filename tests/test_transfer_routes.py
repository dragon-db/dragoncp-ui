#!/usr/bin/env python3
"""Starting and deleting transfers over HTTP."""

import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import auth  # noqa: E402
import routes.transfers as transfer_routes  # noqa: E402
from tests.test_sync_engine_routes import SIGNED_IN_IDENTITY, SIGNED_IN_PAYLOAD  # noqa: E402


class TransferRouteTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = MagicMock()
        self.events = []

        @contextmanager
        def pieces():
            self.events.append('look')
            yield
            self.events.append('tidy')

        self.coordinator.pieces_go_with_their_rows = pieces
        model = self.coordinator.transfer_model
        model.waiting_ids_among.return_value = []
        model.waiting_ids_matching.return_value = []

        def delete(answer):
            return lambda *_args, **_fields: self.events.append('delete') or answer

        model.get.return_value = {'folder_name': 'Example Show', 'status': 'failed'}
        model.delete.side_effect = delete(True)
        model.delete_many.side_effect = delete((1, []))
        model.delete_matching.side_effect = delete((1, []))
        transfer_routes.init_transfer_routes({'TVSHOW_PATH': '/remote/tv',
                                              'TVSHOW_DEST_PATH': '/library/tv'}, self.coordinator)
        self.addCleanup(transfer_routes.init_transfer_routes, None, None)
        app = Flask(__name__)
        app.register_blueprint(transfer_routes.transfers_bp, url_prefix='/api')
        self.client = app.test_client()
        for target, value in (
            ('auth.get_token_from_request', 'token'),
            ('auth.validate_token', SIGNED_IN_PAYLOAD),
            ('auth.resolve_identity', (SIGNED_IN_IDENTITY, auth.REASON_OK)),
            ('routes.transfers.record', None),
        ):
            patcher = patch(target, return_value=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def test_one_file_is_refused(self):
        answer = self.client.post('/api/transfer', json={
            'type': 'file', 'media_type': 'tvshows', 'folder_name': 'Example Show',
            'season_name': 'Season 01', 'episode_name': 'Example Show - S01E01.mkv'})
        self.assertEqual(answer.status_code, 400)
        self.coordinator.sync_engine.submit.assert_not_called()

    def test_every_delete_takes_the_pieces_along(self):
        for path, body in (('/api/transfer/t1/delete', {}),
                           ('/api/transfers/bulk-delete', {'ids': ['t1']}),
                           ('/api/transfers/bulk-delete', {'all_matching': True})):
            with self.subTest(path=path, body=body):
                self.events.clear()
                answer = self.client.post(path, json=body)
                self.assertEqual(answer.get_json()['status'], 'success')
                self.assertEqual(self.events, ['look', 'delete', 'tidy'])


if __name__ == '__main__':
    unittest.main()
