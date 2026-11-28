import json
import lzma
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import pickle
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from playwright.sync_api import BrowserContext

from instaloader import (AbortDownloadException, BadResponseException, Instaloader, InvalidArgumentException,
                         Hashtag, LoginException, LoginRequiredException, Post, PrivateProfileNotFollowedException,
                         Profile, TopSearchResults, TwoFactorAuthRequiredException)
from instaloader.__main__ import _main, get_cookies_from_instagram
from instaloader.camoufoxtransport import _cookies
from instaloader.lateststamps import LatestStamps


MEDIA = bytes(range(256)) * 8193
USER = {'id': '7', 'pk': '7', 'username': 'demo', 'is_private': True, 'full_name': 'Demo'}


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, data, mime='text/html', status=200, headers=()):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.posts.append(self.path)
        if self.path == self.server.async_submit:
            time.sleep(1.1)
            self.reply(b'Restricted', status=429); return
        if self.path == '/incidental':
            self.reply(b'OK'); return
        if self.path == '/form-login' and self.server.async_submit == 'rejected':
            self.reply(b'{"status":"fail","message":"feedback_required"}', 'application/json'); return
        if self.server.async_submit == 'success' and self.path in ('/form-login', '/form-code'):
            headers = [('Set-Cookie', 'sessionid=fixture; Path=/; HttpOnly')] if self.path == '/form-code' else []
            data = b'{"two_factor_required":true}' if self.path == '/form-login' else b'{"authenticated":true}'
            self.reply(data, 'application/json', headers=headers); return
        if self.path in self.server.post_redirects:
            self.reply(b'', status=self.server.post_redirects[self.path],
                       headers=[('Location', f'http://localhost:{self.server.server_port}/offsite')]); return
        if self.path in self.server.restricted_paths:
            self.reply(b'Restricted', status=429); return
        if self.path == '/form-login' and self.server.async_submit == 'unconfirmed':
            self.reply(b'{"status":"ok"}', 'application/json'); return
        if self.path == '/form-login':
            self.reply(b'', status=303, headers=[('Location', '/accounts/login/two_factor/')])
        elif self.path == '/form-code':
            self.reply(b'', status=303, headers=[('Location', '/welcome/'), ('Set-Cookie', 'sessionid=fixture; Path=/')])
        else:
            self.reply(b'', status=404)

    def do_GET(self):
        path = urlsplit(self.path).path
        cookie = self.headers.get('Cookie', '')
        self.server.seen.append((path, cookie))
        origin = f'http://127.0.0.1:{self.server.server_port}'
        image = {'image_versions2': {'candidates': [{'url': origin + '/asset.jpg'}]}}
        video = {**image, 'media_type': 2, 'video_versions': [{'url': origin + '/asset.mp4'}]}
        item = {**video, 'pk': '23', 'taken_at': 1700000000, 'user': USER}
        post = {**image, 'code': 'POST', 'pk': '33', 'taken_at': 1700000000, 'user': USER,
                'media_type': 8, 'carousel_media_count': 2, 'carousel_media': [image, video],
                'caption': {'text': 'example'}}
        group = {'id': '7', 'user': USER, 'items': [item]}
        records = []
        html = ''
        if path in self.server.restricted_paths:
            self.reply(b'Restricted', status=429); return
        if path == '/editor-validation':
            mode = self.server.editor_redirect
            mime, body = {
                'refusal': ('application/json', b'{"status":"fail","message":"challenge_required"}'),
                'wrapped-refusal': ('text/javascript', b'for (;;);{"errors":[{"message":"feedback_required"}]}'),
                'accepted': ('application/json', b'{"status":"ok"}'),
            }.get(mode, ('text/plain', b'complete'))
            self.send_response(200); self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body))); self.end_headers()
            time.sleep(1.1)
            self.wfile.write(body); return
        if path == '/accounts/edit/':
            if self.server.editor_redirect in ('refusal', 'wrapped-refusal', 'accepted'):
                self.reply(b'<nav><a href="/fixture/">Profile</a></nav><script>fetch("/editor-validation")</script>'); return
            if self.server.editor_redirect == 'late-name':
                self.reply(b'''<nav></nav><script>setTimeout(() => {
                    document.querySelector('nav').innerHTML = '<a href="/fixture/">Profile</a>';
                    setTimeout(() => location.assign('/challenge/'), 180);
                }, 1000)</script>'''); return
            if self.server.editor_redirect:
                check = ('setTimeout(() => location.assign("/challenge/"), 100)' if self.server.editor_redirect == 'timer'
                         else 'fetch("/editor-validation").then(r => r.text()).then(() => location.assign("/challenge/"))')
                self.reply(f'<nav><a href="/fixture/">Profile</a></nav><script>{check}</script>'.encode()); return
            if 'sessionid=restricted' in cookie:
                self.reply(b'Verification required', status=429); return
            if 'sessionid=fixture' not in cookie:
                self.reply(b'', status=302, headers=[('Location', '/accounts/login/')]); return
            headers = [('Set-Cookie', 'sessionid=rotated; Path=/; HttpOnly')] if self.server.rotate else []
            self.reply(b'<nav><a href="/fixture/">Profile</a></nav><main></main>', headers=headers); return
        elif path == '/accounts/login/':
            action = origin.replace('127.0.0.1', 'localhost') + '/offsite' if self.server.offsite_form else '/form-login'
            html = f'<form action="{action}" method="post"><input name="username"><input name="password" type="password"><button>Log in</button></form>'
            if self.server.async_submit in ('success', 'default-override', 'unrelated'):
                html = html.replace('</form>', '<button formaction="/incidental">Other</button></form>')
            if self.server.async_submit == 'default-override':
                html = html.replace('action="/form-login"', 'action="/not-selected"', 1).replace(
                    '<button>Log in', '<button formaction="/form-login">Log in')
            if self.server.async_submit == 'success':
                html += '''<form hidden action="/form-code" method="post"><input autocomplete="one-time-code"><button>OK</button></form>
                <script>for (const form of document.forms) form.onsubmit = async e => {
                    e.preventDefault(); await fetch(form.action, {method:'POST'}); form.hidden = true;
                    if (form === document.forms[0]) document.forms[1].hidden = false; };</script>'''
            if self.server.async_submit in ('/form-login', 'unrelated', 'rejected', 'unconfirmed'):
                target = '/incidental' if self.server.async_submit == 'unrelated' else '/form-login'
                html += f'''<input autocomplete="one-time-code" hidden><script>document.forms[0].onsubmit = e => {{
                    e.preventDefault(); document.querySelector('[hidden]').hidden = false;
                    fetch('{target}', {{method:'POST'}}); }};</script>'''
        elif path == '/accounts/login/two_factor/':
            html = '<form action="/form-code" method="post"><input autocomplete="one-time-code" name="verificationCode"><button>Confirm</button></form>'
            if self.server.async_submit == '/form-code':
                html += '''<script>document.forms[0].onsubmit = e => {
                    e.preventDefault(); document.forms[0].hidden = true; fetch('/form-code', {method:'POST'});
                    fetch('/incidental', {method:'POST'}); };</script>'''
                self.reply(html.encode(), headers=[('Set-Cookie', 'sessionid=fixture; Path=/; HttpOnly')]); return
        elif path in ('/challenge/', '/welcome/'):
            html = 'Fixture'
        elif path == '/blocked/':
            self.reply(b'', status=302, headers=[('Location', '/challenge/')]); return
        elif path == '/denied/':
            self.reply(b'', status=429); return
        elif path in ('/asset.jpg', '/asset.mp4'):
            self.server.transfers.append((self.command, self.headers.get('Range'), cookie))
            self.server.media_headers.append(dict(self.headers.items()))
            if self.path.endswith('?redirect'):
                self.reply(b'', status=302, headers=[('Location', '/asset.mp4')]); return
            if self.path.endswith('?offsite'):
                self.reply(b'', status=302, headers=[('Location', '/not-a-media-url')]); return
            headers = [('Set-Cookie', 'cdn_fixture=media; Path=/')] if self.path.endswith('?cdn-cookie') else []
            self.reply(MEDIA, 'image/jpeg' if path.endswith('jpg') else 'video/mp4', headers=headers); return
        elif path in ('/split/', '/prefixed/'):
            name = path.strip('/')
            records = [{'route': {'params': {'username': name}, 'rootView': {'props': {'id': '71'}}}}]
            html = (f'<script src="/{name}/bundle.js"></script><script>fetch("/{name}/jsonp");'
                    f'setTimeout(() => fetch("/{name}/profile-data"), 1600)</script>')
        elif path.endswith(('/bundle.js', '/jsonp', '/profile-data')):
            name, resource = path.strip('/').split('/')
            uid = '71' if resource == 'profile-data' else '99'
            data = json.dumps([{'data': {'user': {'username': name, 'pk': uid, 'full_name': 'Example'}}}]).encode()
            if resource == 'jsonp':
                data = b'callback(' + data + b');'
            elif resource == 'profile-data' and name == 'prefixed':
                data = b'for (;;);' + data
            self.reply(data, 'text/javascript; charset=utf-8'); return
        elif path in ('/noclips/', '/notab/', '/conflict/', '/partialtabs/', '/tabpresent/'):
            name = path.strip('/')
            user = dict(USER, username=name)
            if name != 'notab':
                user['has_clips'] = name == 'conflict'
            records = [user]
            html = f'<nav role="tablist"><a role="tab" href="/{name}/">Posts</a>'
            if name != 'partialtabs':
                html += f'<a role="tab" href="/{name}/tagged/">Tagged</a>'
            if name == 'tabpresent':
                html += f'<a role="tab" href="/{name}/reels/">Reels</a>'
            html += '</nav>'
        elif path in ('/conflict/reels/', '/partialtabs/reels/', '/tabpresent/reels/'):
            self.reply(b'', status=302, headers=[('Location', path[:-6])]); return
        elif path == '/lazy/':
            records = [dict(USER, username='lazy')]
            html = (''.join(f'<a href="/p/L{i}/">post</a>' for i in range(4)) +
                    '<div style="height:180vh"></div><script>onwheel=()=>{onwheel=null;fetch("/more-links");'
                    'document.querySelector("main").insertAdjacentHTML("beforeend",\'<a href="/p/L4/">post</a>\')}'
                    '</script>')
        elif path in [f'/p/L{i}/' for i in range(5)]:
            records = [dict(post, code=path.split('/')[2], user=dict(USER, username='lazy'))]
        elif path == '/more-links':
            self.reply(b'ok', 'text/plain'); return
        elif path == '/private/':
            records = [dict(USER, username='private', is_private=True, friendship_status={'following': False},
                            edge_felix_video_timeline={'count': 2}, business_category_name='Artist')]
        elif path == '/p/THREAD/':
            parent = dict(pk='11', media_id='33', created_at=20, comment_like_count=1, text='parent', user=USER)
            child = dict(parent, pk='12', text='preview')
            flat = dict(parent, pk='13', parent_comment_id='11', text='reply')
            graph = dict(id='14', created_at=20, owner=USER, text='graphql')
            records = [parent, dict(parent, preview_child_comments=[child]), flat,
                       dict(parent, child_comments=[child, dict(flat, media_id='other')]),
                       dict(post, code='THREAD', edge_media_to_parent_comment={'edges': [{'node': dict(
                           parent, edge_threaded_comments={'edges': [{'node': graph}]})}]})]
        elif path == '/demo/':
            records = [USER]
            html = ('<header><img alt="demo\'s profile picture" src="/asset.jpg"></header>'
                    '<a href="/p/POST/">Post</a><a href="/stories/highlights/42/">Fixture</a>'
                    '<a href="#" onclick="event.preventDefault();document.querySelector(\'dialog\').showModal()">'
                    '238 following</a>'
                    '<dialog><a href="/demo/">Demo</a></dialog>')
        elif path == '/demo/following/':
            html = '<a href="/unrelated/">Recommendation</a>'
        elif path == '/demo/followers/':
            html = '<a href="/unrelated/">Recommendation</a><div role="dialog"><a href="/demo/">Demo</a></div>'
        elif path.startswith('/explore/search/keyword/'):
            records = [{'users': [{'user': USER}], 'hashtags': [], 'places': []}]
        elif path in ('/explore/tags/demo/', '/explore/locations/7/', '/fixture/saved/all-posts/', '/demo/tagged/', '/'):
            records = [{'name': 'demo', 'media_count': 1}]
            html = '<a href="/p/POST/">Post</a>'
        elif path == '/demo/reels/':
            html = '<a href="/reel/REEL/">Reel</a>'
        elif path == '/demo/channel/':
            self.reply(b'', status=302, headers=[('Location', '/demo/')]); return
        elif path == '/p/TESTCODE123extra/':
            records = [dict(post, code='TESTCODE123', pk='34', user={'pk': '99', 'username': 'other'}),
                       dict(post, code='TESTCODE123')]
        elif path == '/p/MISMATCH/':
            records = [dict(post, code='MISMATCH', user=dict(USER, username='split'))]
        elif path == '/p/POST/':
            html = '<script>fetch("/site-provided-post-data").then(r=>r.json())</script>'
        elif path == '/site-provided-post-data':
            self.reply(json.dumps([post, dict(post, code='OTHER', user={'username': 'other'})]).encode(), 'application/json'); return
        elif path == '/reel/REEL/':
            records = [{**item, 'code': 'REEL'}]
        elif path == '/stories/empty/':
            html = 'No story data.'
        elif path == '/stories/demo/':
            records = [group]
        elif path == '/stories/highlights/42/':
            records = [dict(group, id='highlight:42', title='Trip', cover_media={'full_image_version': {'url': origin+'/asset.jpg'}})]
        elif path == '/incomplete/':
            records = [dict(post, carousel_media_count=3)]
        else:
            self.reply(b'<main>Page not found</main>', status=404); return
        if path.startswith('/accounts/login/') and self.server.async_submit in ('enable-after-input', 'change-action'):
            html = html.replace('<button>', '<button disabled>')
            change = "button.formAction = 'http://localhost:' + location.port + '/offsite';" if self.server.async_submit == 'change-action' else ''
            html += f'''<script>const form = document.forms[0], button = form.querySelector('button');
                form.oninput = () => {{ if ([...form.querySelectorAll('input')].every(i => i.value))
                    setTimeout(() => {{ {change} button.disabled = false; }}, 100); }};</script>'''
        self.reply(('<main>' + html + '</main><script type="application/json">' + json.dumps(records) + '</script>').encode())

    do_HEAD = do_GET


class BrowserPagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
        cls.origin = f'http://127.0.0.1:{cls.server.server_port}'
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.loader = Instaloader(quiet=True, sleep=False, max_connection_attempts=1, request_timeout=10,
                                  filename_pattern='{shortcode}', dirname_pattern=str(self.root / '{target}'))
        self.addCleanup(self.loader.close)
        self.ctx = self.loader.context
        self.ctx.load_session('fixture', {})
        self.server.seen = []
        self.server.transfers = []
        self.server.media_headers = []
        self.server.posts = []
        self.server.offsite_form = self.server.editor_redirect = self.server.rotate = False
        self.server.async_submit = None
        self.server.post_redirects = {}
        self.server.restricted_paths = set()
        cookie = requests.cookies.create_cookie('sessionid', 'fixture', domain='127.0.0.1')
        cookie.domain_specified = False
        self.ctx._session.cookies.set_cookie(cookie)
        for p in (patch('instaloader.browserpages.SITE', self.origin),
                  patch('instaloader.camoufoxtransport._PROFILE_EDITOR', self.origin+'/accounts/edit/'),
                  patch('instaloader.camoufoxtransport._media_url', lambda url: url.startswith(self.origin+'/asset.')),
                  patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=AssertionError('Python network'))):
            p.start(); self.addCleanup(p.stop)

    def test_original_archive_from_pages(self):
        rc = _main(self.loader, ['demo'], download_stories=True, download_highlights=True, download_reels=True,
                   sessionfile=str(self.root / 'session'))
        self.assertEqual(rc.value, 0)
        self.assertEqual(self.ctx.error_log, [])
        out = self.root / 'demo'
        for filename in ('POST_1.jpg', 'POST_2.jpg', 'POST_2.mp4', 'REEL.jpg', 'REEL.mp4', 'X.jpg', 'X.mp4',
                         'Trip/X.jpg', 'Trip/X.mp4'):
            self.assertEqual((out / filename).read_bytes(), MEDIA, filename)
        self.assertTrue((out/'POST.json.xz').is_file())
        self.assertEqual((out/'POST.txt').read_text().strip(), 'example')
        self.assertTrue(list((out/'Trip').glob('*cover*.jpg')))
        self.assertFalse(any('graphql' in p or '/api/' in p for p,_ in self.server.seen))
        self.assertTrue(all('sessionid=fixture' in c for p,c in self.server.seen if p.startswith('/stories/')))
        self.assertTrue(any(p == '/asset.mp4' and 'sessionid=fixture' in c for p, c in self.server.seen))
        self.assertEqual(self.loader.save_session()['sessionid'], 'fixture')

    def archive(self, name, codes, uid='7'):
        directory = self.root / name
        directory.mkdir()
        (directory / 'id').write_text(uid)
        for code in codes:
            data = {'instaloader': {'node_type': 'Post'},
                    'node': {'shortcode': code, 'owner': {'id': uid, 'username': name}}}
            with lzma.open(directory / f'{code}.json.xz', 'wt') as f:
                json.dump(data, f)
        return directory

    def test_unidentified_profile_recovers_through_archived_post(self):
        old = self.archive('welcome', ['A', 'B', 'POST', 'Q', 'R', 'S', 'T'])
        (old / 'Z.json.xz').write_bytes((old / 'T.json.xz').read_bytes())
        new = self.root / 'demo'
        profile = self.loader.check_profile_id('welcome')
        self.assertEqual((profile.username, profile.userid), ('demo', 7))
        self.assertFalse(old.exists())
        self.assertEqual((new / 'id').read_text(), '7')
        paths = [p for p, _ in self.server.seen]
        self.assertEqual([p for p in paths if p.startswith('/p/')], ['/p/T/', '/p/A/', '/p/B/', '/p/S/', '/p/POST/'])
        self.assertLess(paths.index('/p/POST/'), paths.index('/demo/'))

    def test_extended_archive_code_uses_short_page_code_only_for_matching_media_id(self):
        code = 'TESTCODE123extra'
        folder = self.archive('welcome', ['A'])
        path = folder / 'z.json'
        node = {'owner': {'id': '7'}, 'shortcode': code, 'id': '35'}
        data = {'instaloader': {'node_type': 'Post'}, 'node': node}
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(BadResponseException, 'Could not confirm'):
            self.loader.check_profile_id('welcome')
        node['id'] = '33'
        path.write_text(json.dumps(data))
        self.server.seen.clear()
        profile = self.loader.check_profile_id('welcome')
        self.assertEqual((profile.username, profile.userid), ('demo', 7))
        self.assertEqual([p for p, _ in self.server.seen if p.startswith('/p/')], [f'/p/{code}/'])

    def test_reused_name_updates_stamps_not_directory(self):
        old = self.archive('split', ['POST'])
        stamps = LatestStamps(str(self.root / 'stamps.ini'))
        stamps.save_profile_id('split', 7)
        stamps.data.set('split', stamps.REELS_TIMESTAMP, 'saved')
        profile = self.loader.check_profile_id('split', stamps)
        self.assertEqual((profile.username, profile.userid), ('demo', 7))
        stamps = LatestStamps(stamps.file)
        self.assertIsNone(stamps.get_profile_id('split'))
        self.assertEqual(stamps.get_profile_id('demo'), 7)
        self.assertEqual(stamps.data.get('demo', stamps.REELS_TIMESTAMP), 'saved')
        self.assertTrue(old.exists())
        self.assertFalse((self.root / 'demo').exists())

    def test_rename_refusals_leave_archive_untouched(self):
        self.archive('unknown', ['MISMATCH'])
        self.archive('blocked', ['POST'])
        self.archive('deleted', [f'MISSING{i}' for i in range(11)])
        self.archive('other', ['POST'], uid='42')
        self.archive('gone', ['POST'])
        self.archive('demo', [])
        for name, error in [('unknown', 'does not match'), ('deleted', 'after checking 10 archived post'),
                            ('other', 'Author ID'), ('gone', 'already exists')]:
            self.ctx.profile_id_cache.clear()
            with self.subTest(name=name), self.assertRaisesRegex(BadResponseException, error):
                self.loader.check_profile_id(name)
            self.assertTrue((self.root / name / 'id').exists())
        self.assertEqual(len([p for p, _ in self.server.seen if p.startswith('/p/MISSING')]), 10)
        self.server.seen.clear()
        with self.assertRaises(AbortDownloadException):
            self.loader.check_profile_id('blocked')
        self.assertNotIn('/p/POST/', [p for p, _ in self.server.seen])

    def test_stories_continue_only_when_identity_unavailable(self):
        for name, pk in [('gone', 8), ('empty', 9), ('demo', 7)]:
            self.ctx.profile_id_cache[pk] = Profile(self.ctx, {'id': str(pk), 'username': name})
        self.assertEqual([story.owner_username for story in self.loader.get_stories([8, 9, 7])], ['demo'])
        self.assertTrue(any('HTTP 404' in msg for msg in self.ctx.error_log))
        self.assertTrue(any('availability unknown' in msg for msg in self.ctx.error_log))
        self.server.restricted_paths.add('/stories/gone/')
        self.server.seen.clear()
        with self.assertRaises(AbortDownloadException):
            list(self.loader.get_stories([8, 7]))
        self.assertNotIn('/stories/demo/', [p for p, _ in self.server.seen])

    def test_fast_update_fills_missing_media_on_later_page(self):
        profile = Profile.from_username(self.ctx, 'lazy')
        target = self.root / 'lazy'
        target.mkdir(exist_ok=True)
        for i in range(5):
            for suffix in ('_1.jpg', '_2.jpg', '_2.mp4'):
                if (i, suffix) != (4, '_2.mp4'):
                    (target / f'L{i}{suffix}').touch()
        self.loader.posts_download_loop(profile.get_posts(), 'lazy', True, possibly_pinned=3)
        self.assertIn('/more-links', [p for p, _ in self.server.seen])
        self.assertEqual([p for p, _ in self.server.seen if p.startswith('/asset.')], ['/asset.mp4'])
        self.assertEqual((target / 'L4_2.mp4').read_bytes(), MEDIA)
        self.assertTrue((target / 'L0.json.xz').is_file())

    def test_takewhile_stops_before_scroll_and_resume_finds_later_links(self):
        profile = Profile.from_username(self.ctx, 'lazy')
        it = profile.get_posts()
        with patch.object(self.loader, 'download_post') as download:
            self.loader.posts_download_loop(it, 'lazy', True, takewhile=lambda _: False,
                                            possibly_pinned=3)
            download.assert_not_called()
        self.assertNotIn('/more-links', [p for p, _ in self.server.seen])
        resumed = profile.get_posts()
        resumed.thaw(it.freeze())
        self.assertEqual([post.shortcode for post in resumed], ['L3', 'L4'])
        self.assertIn('/more-links', [p for p, _ in self.server.seen])

    def test_private_access_and_observed_profile_metadata(self):
        p = Profile.from_username(self.ctx, 'private')
        self.assertEqual((p.igtvcount, p.business_category_name), (2, 'Artist'))
        with self.assertRaises(PrivateProfileNotFollowedException):
            p.get_posts()
        with self.ctx.anonymous_copy(), self.assertRaises(LoginRequiredException):
            p.get_posts()
        with patch.object(self.ctx, 'username', 'private'):
            p.check_viewer_access()
        p = Profile.from_username(self.ctx, 'demo')
        with patch.object(p, 'get_igtv_posts', return_value=[]), patch.object(self.loader, 'posts_download_loop') as loop:
            self.loader.download_igtv(p)
        self.assertIsNone(loop.call_args.kwargs['total_count'])

    def test_comment_archive_preserves_page_replies(self):
        post = Post(self.ctx, {'shortcode': 'THREAD', 'id': '33'})
        self.loader.update_comments(str(self.root / 'thread'), post)
        parent, = json.loads((self.root / 'thread_comments.json').read_text())
        self.assertEqual((parent['id'], parent['owner']['username']), (11, 'demo'))
        self.assertEqual([(r['id'], r['text']) for r in parent['answers']],
                         [(14, 'graphql'), (13, 'reply'), (12, 'preview')])

    def test_profile_from_javascript_labelled_data(self):
        for name in ('split', 'prefixed'):
            with self.subTest(name=name):
                profile = Profile.from_username(self.ctx, name)
                self.assertEqual((profile.username, profile.userid, profile.full_name), (name, 71, 'Example'))
                paths = [path for path, _ in self.server.seen]
                self.assertEqual(paths.count(f'/{name}/'), 1)
                self.assertEqual(paths.count(f'/{name}/profile-data'), 1)

    def test_session_tabs_and_domain_scoped_media_cookies(self):
        pages = []
        original = BrowserContext.new_page
        worker = self.ctx._transport._worker
        def counted(context):
            page = original(context)
            pages.append(page)
            return page

        with patch.object(BrowserContext, 'new_page', counted):
            def read_post():
                return self.ctx.browser_page('/p/POST/', lambda n: n.get('code') == 'POST')
            first = read_post()
            count = len(first.records)
            self.assertGreater(count, 0)
            self.assertEqual(len(read_post().records), count)
            self.assertEqual(len(first.records), count)
            self.assertEqual(len(pages), 1)
            self.assertEqual(pages[0].url, 'about:blank')

            url = self.origin + '/asset.jpg'
            with self.ctx._session.get(url, headers={'Range': 'bytes=0-42'}) as image:
                self.assertEqual(image.content, MEDIA)
            with self.ctx.head(url) as info:
                self.assertEqual(int(info.headers['Content-Length']), len(MEDIA))
            other = url.replace('127.0.0.1', 'localhost')
            with patch('instaloader.camoufoxtransport._media_url', lambda u: u.split('?')[0] == other):
                with self.ctx.get_raw(other + '?cdn-cookie') as image:
                    self.assertEqual(image.content, MEDIA)
                with self.ctx.head(other) as info:
                    self.assertEqual(info.status_code, 200)
            self.assertEqual(self.server.transfers[-4:], [('GET', 'bytes=0-42', 'sessionid=fixture'),
                                                         ('HEAD', None, 'sessionid=fixture'), ('GET', None, ''),
                                                         ('HEAD', None, 'cdn_fixture=media')])
            self.assertEqual(len(read_post().records), count)
            self.assertNotIn('cdn_fixture', self.loader.save_session())
            self.assertEqual(len(pages), 2)
            self.assertIs(pages[0].context, pages[1].context)
            self.assertTrue(worker.submit(pages[1].evaluate,
                                          "fetch('/asset.jpg').then(() => false, () => true)").result())
            self.assertEqual(len(self.server.transfers), 4)

            worker.submit(pages[1].close).result()
            with self.ctx.get_raw(url) as image:
                self.assertEqual(image.content, MEDIA)
            self.assertEqual(len(pages), 3)
            self.assertIs(pages[0].context, pages[2].context)
            with self.ctx.anonymous_copy():
                with self.ctx.get_raw(url) as image:
                    self.assertEqual(image.content, MEDIA)
                self.assertEqual(self.server.transfers[-1][-1], '')
                read_post()
            self.assertEqual(len(pages), 5)
            self.assertTrue(pages[0].is_closed() and pages[2].is_closed())
            self.assertIs(pages[3].context, pages[4].context)
            self.assertIsNot(pages[3].context, pages[0].context)
            with self.ctx.head(url) as info:
                self.assertEqual(info.status_code, 200)
            self.assertEqual(self.server.transfers[-1][-1], 'sessionid=fixture')
            self.assertTrue(pages[3].is_closed() and pages[4].is_closed())
            self.assertEqual([c for p,c in self.server.seen if p == '/p/POST/'],
                             ['sessionid=fixture', 'sessionid=fixture', 'sessionid=fixture', ''])

    def test_no_internal_referrer_or_injected_headers(self):
        url = self.origin + '/asset.jpg'
        self.ctx._session.headers.update({'Referer': 'https://example.invalid/private', 'X-Private': 'internal'})
        other = url.replace('127.0.0.1', 'localhost')
        with self.ctx.get_raw(url + '?redirect') as image:
            self.assertEqual(image.content, MEDIA)
            self.assertEqual([r.status_code for r in image.history], [302])
        with self.ctx.head(url) as info:
            self.assertEqual(info.status_code, 200)
        with patch('instaloader.camoufoxtransport._media_url', lambda u: u == other):
            with self.ctx.head(other) as info:
                self.assertEqual(info.status_code, 200)
        with self.assertRaises(InvalidArgumentException):
            self.ctx.get_raw(url + '?offsite')
        self.assertEqual([p for p, _ in self.server.seen],
                         ['/asset.jpg', '/asset.mp4', '/asset.jpg', '/asset.jpg', '/asset.jpg'])
        for h in self.server.media_headers:
            names = {k.lower() for k in h}
            self.assertFalse({'referer', 'x-private', 'authorization'} & names)
            self.assertFalse(any('/.instaloader-' in value for value in h.values()))

    def test_restricted_editor_and_untrusted_login_form(self):
        cookie = requests.cookies.create_cookie('sessionid', 'restricted', domain='127.0.0.1')
        cookie.domain_specified = False
        self.ctx._session.cookies.set_cookie(cookie)
        with self.assertRaises(LoginException):
            self.loader.test_login()
        self.server.offsite_form = True
        with self.assertRaises(LoginException):
            self.loader.login('demo', 'fixture-only')
        self.assertFalse(self.server.posts)

    def test_native_redirects_never_replay_credential_posts(self):
        for path, status in [('/form-login', 307), ('/form-code', 308)]:
            with self.subTest(path=path, status=status):
                self.server.posts.clear()
                self.server.post_redirects = {path: status}
                if path == '/form-code':
                    with self.assertRaises(TwoFactorAuthRequiredException):
                        self.loader.login('demo', 'fixture-only')
                with self.assertRaises(LoginException) as err:
                    if path == '/form-code':
                        self.loader.two_factor_login('123456')
                    else:
                        self.loader.login('demo', 'fixture-only')
                self.assertNotIsInstance(err.exception, TwoFactorAuthRequiredException)
                self.assertEqual(self.server.posts, ['/form-login', '/form-code'] if path == '/form-code' else [path])
                self.assertNotIn('/offsite', [p for p, _ in self.server.seen])

    def test_restriction_after_password_and_code_stops_login(self):
        for path in ('/accounts/login/two_factor/', '/form-code'):
            with self.subTest(path=path):
                self.server.restricted_paths = {path}
                if path == '/form-code':
                    with self.assertRaises(TwoFactorAuthRequiredException):
                        self.loader.login('demo', 'fixture-only')
                with self.assertRaises(LoginException) as err:
                    if path == '/form-code':
                        self.loader.two_factor_login('123456')
                    else:
                        self.loader.login('demo', 'fixture-only')
                self.assertNotIsInstance(err.exception, TwoFactorAuthRequiredException)

    def test_delayed_editor_challenge_and_cookie_rotation(self):
        for mode in ('timer', 'pending-fetch', 'late-name'):
            with self.subTest(mode=mode):
                self.server.seen.clear()
                self.server.editor_redirect = mode
                with self.assertRaises(LoginException):
                    self.loader.test_login()
                self.assertIn('/challenge/', [p for p, _ in self.server.seen])
        self.server.editor_redirect = False
        self.server.rotate = True
        self.assertEqual(self.loader.test_login(), 'fixture')
        self.assertEqual(self.loader.save_session()['sessionid'], 'rotated')
        with self.ctx.get_raw(self.origin + '/asset.jpg') as image:
            self.assertEqual(image.status_code, 200)
        self.assertEqual(self.server.transfers[-1][-1], 'sessionid=rotated')

    def test_editor_validation_body_precedes_visible_username(self):
        for mode in ('refusal', 'wrapped-refusal', 'accepted'):
            with self.subTest(mode=mode):
                self.server.seen.clear()
                self.server.editor_redirect = mode
                if mode == 'accepted':
                    self.assertEqual(self.loader.test_login(), 'fixture')
                else:
                    with self.assertRaisesRegex(LoginException, 'restricted'):
                        self.loader.test_login()
                self.assertIn('/editor-validation', [p for p, _ in self.server.seen])
                self.assertNotIn('/challenge/', [p for p, _ in self.server.seen])
                self.assertEqual(self.server.posts, [])

    def test_default_submitter_action_overrides_form_action(self):
        self.server.async_submit = 'default-override'
        with self.assertRaises(TwoFactorAuthRequiredException):
            self.loader.login('fixture', 'fixture-only')
        self.loader.two_factor_login('123456')
        self.assertEqual(self.server.posts, ['/form-login', '/form-code'])
        self.assertEqual(self.ctx.username, 'fixture')

    def test_async_post_must_finish_before_advancing(self):
        for path in ('/form-login', '/form-code'):
            with self.subTest(path=path):
                self.server.async_submit = path
                if path == '/form-code':
                    with self.assertRaises(TwoFactorAuthRequiredException):
                        self.loader.login('fixture', 'fixture-only')
                with self.assertRaisesRegex(LoginException, 'restricted') as err:
                    if path == '/form-code':
                        self.loader.two_factor_login('123456')
                    else:
                        self.loader.login('fixture', 'fixture-only')
                self.assertNotIsInstance(err.exception, TwoFactorAuthRequiredException)
                self.assertIn(path, self.server.posts)
                self.assertNotIn('/accounts/edit/', [p for p, _ in self.server.seen])

    def test_confirmed_async_form_can_advance(self):
        self.server.async_submit = 'success'
        with self.assertRaises(TwoFactorAuthRequiredException):
            self.loader.login('fixture', 'fixture-only')
        self.loader.two_factor_login('123456')
        self.assertEqual(self.server.posts, ['/form-login', '/form-code'])
        self.assertEqual(self.ctx.username, 'fixture')

    def test_http_ok_without_positive_auth_result_is_not_two_factor(self):
        for mode in ('rejected', 'unconfirmed'):
            with self.subTest(mode=mode):
                self.server.async_submit = mode
                with self.assertRaises(LoginException) as err:
                    self.loader.login('fixture', 'fixture-only')
                self.assertNotIsInstance(err.exception, TwoFactorAuthRequiredException)

    def test_unrelated_post_does_not_confirm_login_submission(self):
        self.server.async_submit = 'unrelated'
        self.ctx.request_timeout = 3
        with self.assertRaisesRegex(LoginException, 'confirmed result'):
            self.loader.login('fixture', 'fixture-only')
        self.assertEqual(self.server.posts, ['/incidental'])

    def test_imported_sqlite_integer_secure_accepted_by_firefox(self):
        self.ctx._session.cookies.set('extra', 'fixture', secure=1)
        cookie = requests.cookies.create_cookie('secure_cookie', 'value', domain='127.0.0.1', secure=1)
        cookie.domain_specified = False
        self.ctx._session.cookies.set_cookie(cookie)
        self.assertEqual(self.loader.test_login(), 'fixture')

    def test_login_and_access_gates(self):
        self.assertEqual(self.loader.test_login(), 'fixture')
        with self.assertRaises(AbortDownloadException):
            self.ctx.browser_page('/blocked/')
        with self.assertRaises(AbortDownloadException):
            self.ctx.browser_page('/denied/')
        with self.assertRaises(BadResponseException):
            self.ctx.browser_page('/demo/channel/')
        with self.ctx.anonymous_copy():
            self.assertIsNone(self.loader.test_login())
        with self.assertRaises(InvalidArgumentException):
            self.ctx.graphql_query('unused', {})

    def test_incomplete_and_resume(self):
        from instaloader import browserpages
        with self.assertRaises(BadResponseException):
            browserpages.post_data(self.ctx, '/incomplete/', 'POST', 'demo')
        p = Profile.from_username(self.ctx, 'demo')
        it = p.get_posts(); frozen = it.freeze()
        resumed = p.get_posts(); resumed.thaw(frozen)
        self.assertEqual(next(resumed).shortcode, 'POST')
        self.assertEqual(list(resumed), [])

    def test_reels_tab_evidence(self):
        for name in ('noclips', 'notab', 'conflict', 'partialtabs', 'tabpresent'):
            with self.subTest(name=name):
                p = Profile.from_username(self.ctx, name)
                if name in ('noclips', 'notab'):
                    self.assertEqual(list(p.get_reels()), [])
                    self.assertNotIn(f'/{name}/reels/', [path for path, _ in self.server.seen])
                else:
                    with self.assertRaises(BadResponseException):
                        next(p.get_reels())
                    self.assertIn(f'/{name}/reels/', [path for path, _ in self.server.seen])

    def test_secondary_page_collections(self):
        users = TopSearchResults(self.ctx, 'demo').get_profiles()
        self.assertEqual(next(users).username, 'demo')
        p = Profile.from_username(self.ctx, 'demo')
        self.assertEqual([u.username for u in p.get_followers()], ['demo'])
        self.assertEqual([u.username for u in p.get_followees()], ['demo'])
        self.assertEqual([post.shortcode for post in p.get_tagged_posts()], ['POST'])
        tag = Hashtag.from_name(self.ctx, 'demo')
        self.assertEqual([post.shortcode for post in tag.get_posts_resumable()], ['POST'])
        self.assertEqual([post.shortcode for post in self.loader.get_location_posts('7')], ['POST'])
        self.assertEqual([post.shortcode for post in self.loader.get_feed_posts()], ['POST'])

    def test_submitters_enabled_after_password_and_code_input(self):
        self.server.async_submit = 'enable-after-input'
        with self.assertRaises(TwoFactorAuthRequiredException):
            self.loader.login('fixture', 'fixture-only')
        self.loader.two_factor_login('123456')
        self.assertEqual(self.server.posts, ['/form-login', '/form-code'])
        self.assertEqual(self.ctx.username, 'fixture')

    def test_recheck_effective_destination_after_enable(self):
        self.server.async_submit = 'change-action'
        with self.assertRaisesRegex(LoginException, 'destination'):
            self.loader.login('fixture', 'fixture-only')
        self.assertEqual(self.server.posts, [])

    def test_browser_login_forms(self):
        with self.assertRaises(TwoFactorAuthRequiredException):
            self.loader.login('demo', 'fixture-only')
        self.loader.two_factor_login('123456')
        self.assertEqual(self.ctx.username, 'fixture')
        self.assertEqual(self.loader.save_session()['sessionid'], 'fixture')

    def test_import_only_scoped_site_cookies(self):
        def scoped(host, path):
            c = requests.cookies.create_cookie('login', path, domain=host, path=path,
                                               secure=True, rest={'HTTPOnly': ''})
            c.domain_specified = host.startswith('.')
            return c
        jar = [scoped('www.instagram.com', '/accounts'), scoped('.instagram.com', '/'),
               scoped('instagram.com.example', '/'), scoped('.cdninstagram.com', '/')]
        with patch('instaloader.__main__.browser_cookie3', create=True) as browsers:
            browsers.firefox.return_value = jar
            imported = get_cookies_from_instagram('instagram.com', 'firefox')
        self.ctx._session.cookies.clear()
        self.ctx.update_cookies(imported)
        def records(host):
            req = self.ctx._session.prepare_request(requests.Request('GET', 'https://' + host + '/'))
            return list(_cookies(req))
        self.assertEqual([(c['domain'], c['path']) for c in records('www.instagram.com')],
                         [('www.instagram.com', '/accounts'), ('.instagram.com', '/')])
        self.assertTrue(all(c['secure'] and c['httpOnly'] for c in records('www.instagram.com')))
        self.assertEqual([c['domain'] for c in records('i.instagram.com')], ['.instagram.com'])
        self.assertFalse(records('cdn.test'))

    def test_session_file_scope_roundtrip(self):
        self.ctx._session.cookies.clear()
        for path in ('/', '/accounts/'):
            cookie = requests.cookies.create_cookie('scoped', path, domain='127.0.0.1', path=path,
                                                    rest={'SameSite': 'Strict', 'HTTPOnly': ''})
            cookie.domain_specified = False
            self.ctx._session.cookies.set_cookie(cookie)
        self.ctx._session.cookies.set('cdn_secret', 'not-for-export', domain='other.test')
        f = BytesIO()
        self.ctx.save_session_to_file(f)
        self.assertNotIn(b'not-for-export', f.getvalue())
        f.seek(0)
        self.assertIsInstance(pickle.load(f), dict)
        f.seek(0)
        self.ctx.load_session_from_file('fixture', f)
        cookies = list(self.ctx._session.cookies)
        self.assertEqual(sorted((c.path, c.value) for c in cookies), [('/', '/'), ('/accounts/', '/accounts/')])
        self.assertTrue(all(not c.domain_specified and c.has_nonstandard_attr('HttpOnly') and
                            c.get_nonstandard_attr('SameSite') == 'Strict' for c in cookies))

    def test_legacy_session_isolation(self):
        self.ctx.load_session_from_file('saved', BytesIO(pickle.dumps({'sessionid': 'fixture'})))
        for host, expected in [('www.instagram.com', True), ('i.instagram.com', False),
                               ('instagram.com.example', False), ('cdn.test', False)]:
            req = self.ctx._session.prepare_request(requests.Request('GET', 'https://'+host+'/'))
            self.assertEqual(any(c['name']=='sessionid' for c in _cookies(req)), expected)
