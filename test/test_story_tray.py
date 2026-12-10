import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from instaloader import BadResponseException, Instaloader, Profile, browserpages


TRAY = 'xdt_api__v1__feed__reels_tray'


def row(name, uid):
    return {'id': uid, 'reel_type': 'user_reel', 'user': {'username': name, 'id': uid, 'pk': uid}}


def button(name, text=None):
    return f'<li><div role="button" aria-label="Story by {name}, not seen">{text or name}</div></li>'


class Home(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != '/':
            self.send_error(404)
            return
        body = self.server.page.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class StoryTrayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Home)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.site = patch.object(browserpages, 'SITE', f'http://127.0.0.1:{cls.server.server_port}')
        cls.site.start()
        cls.addClassCleanup(cls.site.stop)
        cls.loader = Instaloader(quiet=True, sleep=False, request_timeout=10)
        cls.addClassCleanup(cls.loader.close)
        cls.loader.context.load_session('fixture', {})

    def home(self, html, records=()):
        self.server.page = f'<main>{html}</main><script type="application/json">{json.dumps(records)}</script>'

    def test_home_tray_validates_visible_and_virtualized_rows(self):
        self.home(f'<ul aria-hidden="true">{button("Demo")}</ul><article><ul>{button("not_in_tray")}</ul></article>'
                  f'<ul aria-label="Suggested for you">{button("suggested")}</ul>'
                  '<div role="button" aria-label="Story by random, seen">random</div>',
                  [{TRAY: {'tray': [row('demo', '7'), row('another', '8')]}}, {'tray': [row('extra', '9')]}])
        with patch.object(Profile, 'from_username', side_effect=AssertionError('Extra profile visit')), \
             patch.object(browserpages, 'story_group', side_effect=lambda ctx, p: {
                 'id': str(p.userid), 'user': {'id': str(p.userid), 'username': p.username}, 'items': []}):
            self.assertEqual([s.owner_username for s in self.loader.get_stories()], ['demo', 'another'])

    def test_verified_controls_and_legacy_links_without_payload(self):
        self.home(f'<ul>{button("seen.name")}</ul><section aria-label="Stories">'
                  '<a href="/stories/Demo/">Open story</a><a href="/stories/demo">Same account</a>'
                  '<a href="/stories/highlights/123/">Highlight</a>'
                  '<a href="https://example.com/stories/foreign/">Other site</a></section>'
                  '<aside><a href="/stories/unrelated/">unrelated</a></aside>'
                  '<a href="/stories/legacy/">legacy</a>')
        self.assertEqual(browserpages.story_tray(self.loader.context), {'seen.name': None, 'demo': None, 'legacy': None})

    def test_late_tray_data_is_not_lost_to_early_dom(self):
        data = json.dumps({TRAY: {'tray': [row('demo', '7'), row('second', '8')]}})
        self.home(f'<ul>{button("demo")}</ul><script>setTimeout(() => {{const s = document.createElement("script");'
                  f's.type="application/json"; s.textContent=JSON.stringify({data}); document.body.append(s);'
                  '}, 1500)</script>')
        self.assertEqual(browserpages.story_tray(self.loader.context), {'demo': '7', 'second': '8'})

    def test_unknown_is_not_empty(self):
        self.home('<article><a href="/stories/suggestion/">suggestion</a></article>'
                  '<div role="button" aria-label="Story by random, seen">random</div>', [{'tray': []}])
        with self.assertRaisesRegex(BadResponseException, 'Incomplete home story scan'):
            list(self.loader.get_stories())
        self.home('<section aria-label="Stories"></section>', [{TRAY: {'tray': []}}])
        self.assertEqual(list(self.loader.get_stories()), [])
        with patch.object(self.loader.context, 'browser_page', side_effect=AssertionError('Unrequested tray visit')):
            self.assertEqual(list(self.loader.get_stories([])), [])

    def test_conflicting_control_and_payload_never_succeed(self):
        for html, rows in [(button('demo', 'another'), [row('demo', '7')]), (button('demo'), []),
                           (button('demo'), [row('demo', '7'), row('Demo', '8')]),
                           (button('demo'), [dict(row('demo', '7'), id='9')]),
                           (button('demo'), [row('demo', '7'), dict(row('suggested', '9'), is_suggested=True)])]:
            with self.subTest(html=html, rows=rows):
                self.home(f'<ul>{html}</ul>', [{TRAY: {'tray': rows}}])
                with self.assertRaises(BadResponseException):
                    list(self.loader.get_stories())
