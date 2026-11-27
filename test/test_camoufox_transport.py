import gzip
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests

from instaloader import (AbortDownloadException, Instaloader, LoginRequiredException, NodeIterator, Post, Profile,
                         TwoFactorAuthRequiredException, load_structure_from_file)
from instaloader.camoufoxtransport import CamoufoxTransport, _cookies


MEDIA = bytes(range(256)) * 8193


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, data, mime='application/json', code=200, headers=()):
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_POST(self):
        form = parse_qs(self.rfile.read(int(self.headers.get('Content-Length', 0))).decode())
        if form.get('doc_id') == ['27937681195819736']:
            self.reply(b'{"status":"ok","data":{"user":{"pk":"7","username":"demo"}}}')
        elif form.get('doc_id') == ['7845543455542541']:
            self.reply(b'{"status":"ok","data":{"xdt_api__v1__clips__user__connection_v2":{"edges":[{"node":{"media":{"code":"REEL"}}}],"page_info":{"has_next_page":false}}}}')
        elif form.get('doc_id') == ['27128499623469141']:
            item = {'code': 'REEL', 'taken_at': 1700000000, 'pk': '66', 'user': {'pk': '7', 'username': 'demo'},
                    'media_type': 2, 'image_versions2': {'candidates': [{'url': 'https://cdn.test/asset.jpg'}]},
                    'video_versions': [{'url': 'https://cdn.test/asset.mp4'}]}
            self.reply(json.dumps({'status': 'ok', 'data': {'xdt_api__v1__media__shortcode__web_info': {'items': [item]}}}).encode())
        elif self.path.endswith('/login/ajax/') and self.headers.get('X-CSRFToken') == 'fixture':
            self.reply(b'{"two_factor_required":true,"two_factor_info":{"two_factor_identifier":"abc"}}')
        elif self.path.endswith('/two_factor/') and form.get('verificationCode') == ['123']:
            self.reply(b'{"status":"ok"}', headers=[('Set-Cookie', 'csrftoken=next; Path=/'),
                                                  ('Set-Cookie', 'sessionid=abc; Path=/; HttpOnly')])
        else:
            self.reply(json.dumps({'form': form, 'cookie': self.headers.get('Cookie')}).encode())

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/':
            self.reply(b'<html></html>', 'text/html', headers=[('Set-Cookie', 'csrftoken=fixture; Path=/')])
        elif path == '/accounts/edit/':
            cookie = self.headers.get('Cookie', '')
            if 'sessionid=expired' in cookie:
                self.reply(b'', code=302, headers=[('Location', '/accounts/login/')])
            elif 'sessionid=denied' in cookie:
                self.reply(b'Forbidden', code=403)
            elif 'sessionid=ambiguous' in cookie:
                self.reply(b'<main><input name=username value=alice></main><nav><a href=/bob/>Profile</a></nav>',
                           'text/html')
            else:
                self.reply(b'<main><a href=/someone_else/>Profile</a></main>'
                           b'<nav><a aria-label="Profile" href="/actual.user_1/">Me</a></nav>', 'text/html')
        elif path == '/accounts/login/':
            self.reply(b'<main><input name=username value=remembered></main>', 'text/html')
        elif path in ('/asset.jpg', '/asset.mp4'):
            self.reply(MEDIA, 'video/mp4' if path.endswith('mp4') else 'image/jpeg')
        elif path == '/graphql/query':
            query = parse_qs(urlsplit(self.path).query)
            second = json.loads(query['variables'][0]).get('after') == 'cursor'
            page = {'edges': [{'node': {'id': 2 if second else 1}}],
                    'page_info': {'has_next_page': not second, 'end_cursor': None if second else 'cursor'}}
            data = page
            if 'highlight_reel_ids' in json.loads(query['variables'][0]) or 'reel_ids' in json.loads(query['variables'][0]):
                data = {'reels_media': [{'user': {'id': '7', 'username': 'demo'}, 'items': [
                    {'id': '11', 'taken_at_timestamp': 1700000000, '__typename': 'GraphStoryImage', 'is_video': False,
                     'display_resources': [{'src': 'https://cdn.test/asset.jpg'}]}]}]}
            elif 'include_highlight_reels' in json.loads(query['variables'][0]):
                data = {'user': {'edge_highlight_reels': {'edges': [{'node': {
                    'id': '88', 'owner': {'id': '7', 'username': 'demo'}, 'title': 'Demo',
                    'cover_media': {'thumbnail_src': 'https://cdn.test/asset.jpg'}}}]}}}
            self.reply(json.dumps({'status': 'ok', 'data': data}).encode())
        elif path == '/mobile':
            self.reply(b'{"status":"ok"}', headers=[('ig-set-x-mid', 'fixture-mid')])
        elif path == '/redirect':
            self.reply(b'', code=302, headers=[('Location', '/echo')])
        elif path == '/login-redirect':
            self.reply(b'', code=302, headers=[('Location', 'https://www.instagram.com/accounts/login/')])
        elif path == '/denied':
            self.reply(b'{"message":"feedback_required"}', code=400)
        else:
            data = json.dumps({'cookie': self.headers.get('Cookie'), 'query': parse_qs(urlsplit(self.path).query)}).encode()
            self.reply(gzip.compress(data), headers=[('Content-Encoding', 'gzip')])

    do_HEAD = do_GET


class BrowserTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.origin = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.loader = Instaloader(quiet=True, sleep=False, max_connection_attempts=1, request_timeout=15,
                                  iphone_support=False, filename_pattern='{shortcode}', dirname_pattern='{target}')
        self.addCleanup(self.loader.close)
        self.ctx = self.loader.context
        real_send = CamoufoxTransport.send

        def loopback(adapter, request, **kwargs):
            u = urlsplit(request.url)
            request.url = self.origin + u.path + ('?' + u.query if u.query else '')
            request.headers.pop('Host', None)
            kwargs['proxies'] = {}
            return real_send(adapter, request, **kwargs)

        transport = patch.object(CamoufoxTransport, 'send', loopback)
        transport.start()
        self.addCleanup(transport.stop)
        fallback = patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=AssertionError('non-browser network'))
        fallback.start()
        self.addCleanup(fallback.stop)

    def test_requests_and_original_error_policy(self):
        self.assertEqual(self.ctx.get_json('echo', {'q': '+ test'})['query'], {'q': ['+ test']})
        with requests.Session() as supplied:
            self.assertEqual(self.ctx.get_json('echo', {'q': 'post'}, use_post=True, session=supplied)['form'], {'q': ['post']})
        with self.assertRaises(LoginRequiredException):
            self.ctx.get_json('login-redirect', {})
        with self.assertRaises(AbortDownloadException):
            self.ctx.get_json('denied', {})
        with self.ctx.get_anonymous_session() as session:
            r = session.get(self.origin + '/redirect')
            self.assertEqual(r.status_code, 200)
            self.assertEqual([h.status_code for h in r.history], [302])
        self.assertEqual(self.ctx.head(self.origin + '/asset.jpg').headers['Content-Length'], str(len(MEDIA)))

    def test_login_2fa_cookies_and_anonymous_copy(self):
        with self.assertRaises(TwoFactorAuthRequiredException):
            self.loader.login('fixture-user', 'fixture-password')
        self.loader.two_factor_login('123')
        self.assertEqual(self.loader.save_session()['sessionid'], 'abc')
        self.assertIn('sessionid=abc', self.ctx.get_json('echo', {})['cookie'])
        with self.ctx.anonymous_copy():
            self.assertFalse(self.ctx.get_json('echo', {})['cookie'])
        self.assertIn('sessionid=abc', self.ctx.get_json('echo', {})['cookie'])

    def test_pagination_resume_and_mobile_response_headers(self):
        def iterate():
            return NodeIterator(self.ctx, 'fixture', lambda j: j['data'], lambda n: n['id'])

        iterator = iterate()
        self.assertEqual(next(iterator), 1)
        frozen = iterator.freeze()
        self.assertEqual(list(iterator), [2])
        resumed = iterate()
        resumed.thaw(frozen)
        self.assertEqual(list(resumed), [1, 2])
        self.assertEqual(self.ctx.get_iphone_json('mobile', {})['status'], 'ok')
        self.assertEqual(self.ctx.iphone_headers['x-mid'], 'fixture-mid')

    def test_stories_highlights_and_reels(self):
        self.ctx.load_session('demo', {'csrftoken': 'fixture'})
        profile = Profile(self.ctx, {'id': '7', 'username': 'demo'})
        with tempfile.TemporaryDirectory() as directory:
            self.loader.dirname_pattern = str(Path(directory) / '{target}')
            self.loader.download_stories([7], filename_target='stories')
            self.loader.download_highlights(7, filename_target='highlights')
            self.loader.download_reels(profile)
            root = Path(directory)
            for target in ('stories', 'highlights'):
                self.assertEqual(len(list((root / target).glob('*.json.xz'))), 1)
            self.assertEqual(len(list((root / 'highlights').glob('*.jpg'))), 2)
            self.assertEqual((root / 'demo/REEL.mp4').read_bytes(), MEDIA)
            self.assertEqual((root / 'demo/REEL.jpg').read_bytes(), MEDIA)

    def test_login_reads_own_profile_control(self):
        with (patch('instaloader.camoufoxtransport._PROFILE_EDITOR', self.origin + '/accounts/edit/'),
              patch.object(self.ctx, 'graphql_query', side_effect=AssertionError('unexpected login query'))):
            with patch.object(self.ctx._transport, '_get_browser', side_effect=AssertionError('anonymous navigation')):
                self.assertIsNone(self.loader.test_login())
            self.ctx.username = 'not_the_signed_in_user'
            for cookie, expected in [('fixture', 'actual.user_1'), ('expired', None), ('denied', None), ('ambiguous', None)]:
                with self.subTest(cookie=cookie):
                    session_cookie = requests.cookies.create_cookie('sessionid', cookie, domain='127.0.0.1')
                    session_cookie.domain_specified = False
                    self.ctx._session.cookies.set_cookie(session_cookie)
                    self.assertEqual(self.loader.test_login(), expected)

    def test_legacy_session_domain_isolation(self):
        self.ctx.load_session('fixture', {'sessionid': 'fixture-only', 'csrftoken': 'csrf'})
        for host, authenticated in [('www.instagram.com', True), ('i.instagram.com', True),
                                    ('cdn.test', False), ('instagram.com.example', False)]:
            request = self.ctx._session.prepare_request(requests.Request('GET', 'https://' + host + '/'))
            self.assertEqual(any(c['name'] == 'sessionid' for c in _cookies(request)), authenticated)

    def test_original_sidecar_archive(self):
        image = self.origin + '/asset.jpg'
        post = Post(self.ctx, {'shortcode': 'ABC', 'id': '66', '__typename': 'GraphSidecar', 'is_video': False,
                              'date': 1700000000, 'caption': 'example', 'display_url': image,
                              'edge_sidecar_to_children': {'edges': [
                                  {'node': {'is_video': False, 'display_url': image}},
                                  {'node': {'is_video': True, 'display_url': image, 'video_url': self.origin + '/asset.mp4'}}]}})
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            self.assertTrue(self.loader.download_post(post, target))
            self.assertEqual({p.name for p in target.iterdir()}, {'ABC_1.jpg', 'ABC_2.jpg', 'ABC_2.mp4', 'ABC.json.xz', 'ABC.txt'})
            for p in target.glob('ABC_*'):
                self.assertEqual(p.read_bytes(), MEDIA)
                self.assertEqual(int(p.stat().st_mtime), 1700000000)
            self.assertEqual(load_structure_from_file(self.ctx, str(target / 'ABC.json.xz')).shortcode, 'ABC')
            self.assertFalse(self.loader.download_post(post, target))
