#!/usr/bin/env python3
"""The file manager's pictures: which files the Local view may show."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.local_files import Refused, pictures  # noqa: E402
from tests.test_local_files import Base  # noqa: E402

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
JPG = b'\xff\xd8\xff\xe0' + b'\x00' * 64
WEBP = b'RIFF\x40\x00\x00\x00WEBPVP8 ' + b'\x00' * 48
GIF = b'GIF89a' + b'\x00' * 32
PROGRAM = b'\x7fELF\x02\x01\x01' + b'\x00' * 200
PAGE = b'<html><script>alert(1)</script></html>'

SHOW = 'Example Show'


class PictureBase(Base):
    def setUp(self):
        super().setUp()
        self.show = os.path.join(self.tv, SHOW)
        os.mkdir(self.show)

    def write(self, name, data, folder=None):
        full = os.path.join(folder or self.show, name)
        with open(full, 'wb') as handle:
            handle.write(data)
        return full

    def shown(self, service, path, library='tvshows'):
        stream, what = service.pictures.open(library, path)
        with stream:
            return stream.read(), what

    def refused(self, service, path, library='tvshows'):
        with self.assertRaises(Refused) as caught:
            service.pictures.open(library, path)
        return caught.exception


class PictureTests(PictureBase):
    def test_each_kind_of_picture_is_shown_as_what_it_is(self):
        service = self.service()
        for name, data, kind in (('poster.jpg', JPG, 'image/jpeg'),
                                 ('fanart.jpeg', JPG, 'image/jpeg'),
                                 ('logo.png', PNG, 'image/png'),
                                 ('banner.webp', WEBP, 'image/webp'),
                                 ('clip.gif', GIF, 'image/gif'),
                                 ('folder.tbn', JPG, 'image/jpeg'),
                                 ('POSTER.JPG', JPG, 'image/jpeg')):
            self.write(name, data)
            got, what = self.shown(service, f'{SHOW}/{name}')
            self.assertEqual(got, data, name)
            self.assertEqual(what, {'name': name, 'type': kind, 'size': len(data)}, name)

    def test_the_type_comes_from_the_bytes_not_the_name(self):
        self.write('poster.jpg', PNG)
        _, what = self.shown(self.service(), f'{SHOW}/poster.jpg')
        self.assertEqual(what['type'], 'image/png')

    def test_a_file_that_is_not_a_picture_inside_is_not_shown(self):
        service = self.service()
        for data in (PROGRAM, PAGE, b'', b'<svg xmlns="http://www.w3.org/2000/svg"/>'):
            self.write('poster.png', data)
            error = self.refused(service, f'{SHOW}/poster.png')
            self.assertEqual((error.status, error.code), (415, 'NOT_A_PICTURE'))

    def test_only_picture_endings_are_read_at_all(self):
        service = self.service()
        for name in ('Example Show - S01E01 - Pilot.mkv', 'notes.txt', 'art.svg', 'tvshow.nfo',
                     'picture', 'poster.png.sh'):
            self.write(name, PNG)
            error = self.refused(service, f'{SHOW}/{name}')
            self.assertEqual((error.status, error.code), (415, 'NOT_A_PICTURE'), name)

    def test_a_missing_picture_and_a_folder(self):
        service = self.service()
        self.assertEqual(self.refused(service, f'{SHOW}/gone.png').status, 404)
        os.mkdir(os.path.join(self.show, 'extras.png'))
        self.assertEqual(self.refused(service, f'{SHOW}/extras.png').status, 415)
        self.assertEqual(self.refused(service, '').status, 400)
        self.assertEqual(self.refused(service, f'{SHOW}/poster.png', library='music').status, 404)

    def test_a_link_is_never_followed(self):
        service = self.service()
        secret = self.write('secret.png', PNG, folder=self.outside)
        os.symlink(secret, os.path.join(self.show, 'poster.png'))
        self.assertEqual(self.refused(service, f'{SHOW}/poster.png').status, 409)
        # A linked folder on the way down is refused too.
        os.symlink(self.outside, os.path.join(self.tv, 'Linked'))
        self.assertEqual(self.refused(service, 'Linked/secret.png').status, 400)

    def test_a_path_cannot_step_out_of_the_library(self):
        service = self.service()
        self.write('secret.png', PNG, folder=self.outside)
        for path in ('../outside/secret.png', f'{SHOW}/../../outside/secret.png',
                     '/etc/hostname.png'):
            self.assertIn(self.refused(service, path).status, (400, 404), path)

    def test_a_picture_too_big_to_show_is_refused(self):
        self.write('poster.png', PNG)
        with mock.patch.object(pictures, 'most_bytes', return_value=16):
            error = self.refused(self.service(), f'{SHOW}/poster.png')
        self.assertEqual((error.status, error.code), (413, 'TOO_BIG'))

    def test_test_mode_shows_pictures_and_nothing_changes(self):
        full = self.write('poster.png', PNG)
        before = os.stat(full)
        got, _ = self.shown(self.service(rehearse=True), f'{SHOW}/poster.png')
        self.assertEqual(got, PNG)
        after = os.stat(full)
        self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
        self.assertEqual(self.recorded, [])

    def test_the_list_says_which_files_are_pictures(self):
        self.write('poster.jpg', JPG)
        self.write('Example Show - S01E01 - Pilot.mkv', b'x')
        self.write('tvshow.nfo', b'x')
        os.mkdir(os.path.join(self.show, 'art.png'))
        os.symlink(os.path.join(self.show, 'poster.jpg'), os.path.join(self.show, 'link.jpg'))
        rows = {row['name']: row['picture']
                for row in self.service().listing('tvshows', SHOW)['entries']}
        self.assertEqual(rows, {'poster.jpg': True, 'Example Show - S01E01 - Pilot.mkv': False,
                                'tvshow.nfo': False, 'art.png': False, 'link.jpg': False})


class RouteTests(PictureBase):
    def setUp(self):
        super().setUp()
        import auth
        import routes.local_files as routes
        from flask import Flask
        identity = {'account_id': 1, 'username': 'tester', 'role': 'admin', 'token_version': 1,
                    'must_change_password': False, 'source': 'db'}
        routes.init_local_files_routes(self.service())
        self.addCleanup(routes.init_local_files_routes, None)
        app = Flask(__name__)
        app.register_blueprint(routes.local_files_bp, url_prefix='/api')
        self.client = app.test_client()
        self.signed_in = True

        def token():
            return 'token' if self.signed_in else None

        for target, value in (
                ('auth.get_token_from_request', token),
                ('auth.validate_token', lambda *a, **k: {'sub': 'tester', 'type': 'access'}),
                ('auth.resolve_identity', lambda payload: (identity, auth.REASON_OK))):
            patcher = mock.patch(target, side_effect=value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def get(self, path, library='tvshows'):
        return self.client.get('/api/file-manager/picture',
                               query_string=dict(library=library, path=path))

    def test_the_picture_is_sent_as_it_is(self):
        self.write('poster.jpg', PNG)
        got = self.get(f'{SHOW}/poster.jpg')
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.data, PNG)
        self.assertEqual(got.mimetype, 'image/png')
        self.assertEqual(got.headers['Content-Length'], str(len(PNG)))
        self.assertEqual(got.headers['X-Content-Type-Options'], 'nosniff')
        self.assertIn('sandbox', got.headers['Content-Security-Policy'])
        self.assertIn('no-store', got.headers['Cache-Control'])
        got.close()

    def test_a_refusal_is_a_sentence_not_a_file(self):
        self.write('poster.png', PAGE)
        got = self.get(f'{SHOW}/poster.png')
        self.assertEqual(got.status_code, 415)
        body = got.get_json()
        self.assertFalse(body['success'])
        self.assertEqual(body['code'], 'NOT_A_PICTURE')
        self.assertEqual(self.get(f'{SHOW}/none.png').status_code, 404)
        self.assertEqual(self.get('').status_code, 400)

    def test_nobody_signed_out_gets_a_picture(self):
        self.write('poster.png', PNG)
        self.signed_in = False
        self.assertEqual(self.get(f'{SHOW}/poster.png').status_code, 401)


if __name__ == '__main__':
    unittest.main()
