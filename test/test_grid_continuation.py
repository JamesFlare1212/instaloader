import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from instaloader import AbortDownloadException, Instaloader, InvalidArgumentException, browserpages
from instaloader.nodeiterator import resumable_iteration


class GridHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        status, mime = 200, 'text/html'
        if self.path in ('/grid/', '/replacement/'):
            body = '''<main style="min-height:180vh"><a href="/p/A/">A</a></main><script>
                let stage = 0;
                document.body.dataset.ready = 'yes';
                onwheel = () => { if (document.body.dataset.ready && stage < 3) {
                    delete document.body.dataset.ready;
                    const code = ['B', 'C', 'D'][stage++];
                    document.querySelector('main').innerHTML = `<a href="/p/${code}/">${code}</a>`;
                }};
            </script>'''
        elif self.path == '/metadata':
            mime, body = 'application/json', '{"code":"B","owner":{"username":"example"}}'
        elif self.path == '/deny':
            status, body = 429, 'refused'
        elif self.path == '/asset':
            mime, body = 'image/jpeg', 'fixture'
        else:
            body = '<main>detail</main>'
        body = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.loader = Instaloader(quiet=True, sleep=False, request_timeout=10, headless=True)
        self.addCleanup(self.loader.close)
        self.ctx = self.loader.context

    def test_retained_document_and_idle_response_guard(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), GridHandler)
        server.paths = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        token = object()
        seen = set()

        def batch(path='/grid/', lease=token):
            view = self.ctx.browser_page(path, select=browserpages.grid_media_record, collection=lease,
                                         scroll=lambda view, _: bool(view.post_links().keys() - seen))
            seen.update(view.post_links())
            return view

        with patch.object(browserpages, 'SITE', origin), patch('instaloader.camoufoxtransport._media_url',
                                                              lambda url: url == origin + '/asset'):
            first = batch()
            transport = self.ctx._transport
            page = transport._tabs.collection.page
            self.assertEqual(list(first.post_links()), ['A'])
            self.ctx.browser_page('/detail/')
            with self.ctx.get_raw(origin + '/asset') as asset:
                self.assertEqual(asset.content, b'fixture')
            self.assertIsNot(page, transport._tabs.view)
            self.assertIsNot(page, transport._tabs.media)
            transport._worker.submit(page.evaluate, "fetch('/metadata').then(r=>r.json())").result()
            second = batch()
            self.assertEqual([r['code'] for r in second.records], ['B'])
            self.assertEqual(first.records, [])
            self.assertEqual(list(first.post_links()), ['A'])
            self.assertEqual(list(second.post_links()), ['A', 'B'])
            for code in ('C', 'D'):
                transport._worker.submit(page.evaluate, "document.body.dataset.ready = 'yes'").result()
                previous = set(seen)
                found = batch().post_links().keys()
                self.assertEqual(found - previous, {code}, (list(found), previous, list(server.paths)))
            self.assertFalse(batch().paused)
            self.assertEqual(server.paths.count('/grid/'), 1)
            self.assertTrue(page.is_closed())
            self.assertIsNone(transport._tabs.collection)

            seen.clear()
            batch()
            old = transport._tabs.collection.page
            replacement = object()
            seen.clear()
            batch('/replacement/', replacement)
            self.assertTrue(old.is_closed())
            self.ctx.release_collection(token)
            page = transport._tabs.collection.page
            transport._worker.submit(page.evaluate, "fetch('/deny').then(r=>r.text())").result()
            with self.assertRaises(AbortDownloadException):
                batch('/replacement/', replacement)
            self.assertTrue(page.is_closed())
            self.assertIsNone(transport._tabs.collection)
            seen.clear()
            batch()
            page = transport._tabs.collection.page
            self.ctx.load_session('next', {})
            self.assertTrue(page.is_closed())

    def test_lazy_freeze_thaw_and_code_only_rows(self):
        self.ctx.use_grid_media = True
        initial = browserpages.View(links={'/p/A/': None, '/p/B/': None}, records=[{'signed': 'sensitive'}])
        later = browserpages.View(links={'/p/B/': None, '/p/C/': None})

        def post(_, view, row, _username):
            return {'shortcode': row['code'], 'date': 1700000000, 'display_url': 'sensitive'}

        with patch.object(self.ctx, 'browser_page', return_value=later) as read, \
                patch.object(browserpages, 'grid_post', side_effect=post):
            it = browserpages.grid(self.ctx, '/grid/', seed_view=initial)
            self.assertIsNone(it.count)
            self.assertFalse(it.freeze().remaining_data['edges'])
            self.assertEqual(next(it).shortcode, 'A')
            frozen = it.freeze()
            self.assertNotIn('sensitive', json.dumps(frozen))
            self.assertEqual(frozen.remaining_data['page_info']['observed_codes'], ['A', 'B'])
            resumed = browserpages.grid(self.ctx, '/grid/')
            resumed.thaw(frozen)
            self.assertEqual([next(resumed).shortcode for _ in range(2)], ['A', 'B'])
            read.assert_not_called()
            self.assertEqual([p.shortcode for p in resumed], ['C'])
            self.assertEqual(read.call_count, 1)
            self.assertIs(read.call_args.kwargs['select'], browserpages.grid_media_record)

    def test_early_exit_release_and_session_pin(self):
        view = browserpages.View(links={'/p/A/': None, '/p/B/': None}, paused=True)
        with patch.object(self.ctx, 'browser_page', return_value=view) as read, \
                patch.object(self.ctx, 'release_collection') as release, \
                patch.object(browserpages, 'grid_post', return_value={'shortcode': 'A', 'date': 1}):
            it = browserpages.grid(self.ctx, '/grid/')
            with resumable_iteration(self.ctx, it, None, None, None, enabled=False):
                self.assertEqual(next(it).shortcode, 'A')
            release.assert_called_once_with(read.call_args.kwargs['collection'])
            with self.ctx.anonymous_copy(), self.assertRaises(InvalidArgumentException):
                next(it)
            self.assertEqual(read.call_count, 1)
