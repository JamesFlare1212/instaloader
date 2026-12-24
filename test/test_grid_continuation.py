import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import chdir
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from instaloader import AbortDownloadException, BadResponseException, Instaloader, InvalidArgumentException, browserpages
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
        elif self.path == '/collab/reels/':
            body = '<main><a href="/collab/reel/Shared/">Shared</a></main>'
        elif self.path == '/collab/reel/Shared/':
            self.send_response(302)
            self.send_header('Location', '/creator/reel/Shared/')
            self.end_headers()
            return
        elif self.path == '/creator/reel/Shared/':
            data = dict(code='Shared', pk='55', media_type=2, taken_at=1700000000,
                        user={'username': 'creator', 'pk': '7'},
                        invited_coauthor_producers=[{'username': 'collab', 'pk': '8'}],
                        image_versions2={'candidates': [{'url': 'https://m.cdninstagram.com/cover.jpg'}]},
                        video_versions=[{'url': 'https://m.cdninstagram.com/video.mp4'}])
            body = f'<script type="application/json">{json.dumps(data)}</script>'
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

    def test_hung_grid_call_releases_worker_for_next_profile(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), GridHandler)
        server.paths = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        token = object()
        with patch.object(browserpages, 'SITE', origin):
            self.ctx.browser_page('/grid/', collection=token, scroll=lambda *_: True)
            browser = self.ctx._transport._browser
            with patch.object(self.ctx, 'request_timeout', 0.5), patch.object(
                    browserpages, 'read_view', lambda page, *_: page.evaluate('new Promise(() => {})')):
                with self.assertRaisesRegex(BadResponseException, 'Grid batch on /grid/ exceeded'):
                    self.ctx.browser_page('/grid/', collection=token)
            self.ctx.release_collection(token)
            self.assertFalse(browser.is_connected())
            self.assertEqual(self.ctx.browser_page('/replacement/').page_path, '/replacement/')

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

        with patch.object(browserpages, 'SITE', origin), patch('instaloader.camoucattransport._media_url',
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
            self.ctx.retry_429 = False
            with TemporaryDirectory() as tmp, chdir(tmp):
                with self.assertRaisesRegex(AbortDownloadException, 'HTTP 429') as error:
                    batch('/replacement/', replacement)
                logs = list(Path('.instaloader-diagnostics').glob('*/abort.json'))
                self.assertEqual(len(logs), 1, str(error.exception))
                log = logs[0]
                record = json.loads(log.read_text(encoding='utf-8'))
                self.assertEqual(record['page'], origin + '/replacement/')
                self.assertIn(origin + '/deny', record['reason'])
                self.assertIn(str(log.parent.resolve()), str(error.exception))
                self.assertTrue(log.with_name('page.png').read_bytes().startswith(b'\x89PNG'))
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

    def test_profile_reel_uses_confirmed_creator_after_redirect(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), GridHandler) as server:
            server.paths = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.object(browserpages, 'SITE', f'http://127.0.0.1:{server.server_port}'):
                    it = browserpages.grid(self.ctx, '/collab/reels/', 'collab', reels=True)
                    try:
                        post = next(it)
                        self.assertEqual(post.shortcode, 'Shared')
                        self.assertEqual(post.owner_username, 'creator')
                        self.assertEqual(post.video_url, 'https://m.cdninstagram.com/video.mp4')
                    finally:
                        it.close()
                    with self.assertRaisesRegex(BadResponseException, 'No complete direct media'):
                        browserpages.post_data(self.ctx, '/collab/reel/Shared/', 'Shared', 'collab')
            finally:
                server.shutdown()

    def test_invited_or_accepted_coauthor_is_eligible_under_each_target(self):
        record = dict(code='Shared', pk='55', media_type=2, taken_at=1700000000,
                      user={'username': 'creator', 'pk': '7'},
                      coauthor_producers=[{'username': 'accepted', 'pk': '9'}],
                      invited_coauthor_producers=[{'username': 'invited', 'pk': '8'}],
                      image_versions2={'candidates': [{'url': 'https://m.cdninstagram.com/cover.jpg'}]},
                      video_versions=[{'url': 'https://m.cdninstagram.com/video.mp4'}])
        view = browserpages.View(records=[record], page_path='/creator/reel/Shared/')
        with TemporaryDirectory() as tmp, patch.object(self.ctx, 'browser_page', return_value=view):
            self.loader.dirname_pattern = str(Path(tmp, '{target}'))

            def save(post, target):
                self.assertEqual(post.owner_username, 'creator')
                self.loader.save_metadata_json(str(Path(tmp, target, post.shortcode)), post)

            with patch.object(self.loader, 'download_post', side_effect=save) as download:
                for name in ('invited', 'accepted', 'invited'):
                    seed = browserpages.View(links={f'/{name}/reel/Shared/': None})
                    it = browserpages.grid(self.ctx, f'/{name}/reels/', name, reels=True, seed_view=seed)
                    self.loader.posts_download_loop(it, name, fast_update=True, max_count=1)
                self.assertEqual([call.kwargs['target'] for call in download.call_args_list], ['invited', 'accepted'])
            for name in ('invited', 'accepted'):
                self.assertTrue(Path(tmp, name, 'Shared.json.xz').is_file())
            with self.assertRaisesRegex(BadResponseException, 'Cannot confirm .* coauthor'):
                browserpages.post_data(self.ctx, '/other/reel/Shared/', 'Shared', 'other', profile_reel=True)
            self.assertEqual(browserpages.post_data(self.ctx, '/p/Shared/', 'Shared', 'accepted')['owner']['username'],
                             'creator')
            with self.assertRaises(BadResponseException):
                browserpages.post_data(self.ctx, '/p/Shared/', 'Shared', 'invited')
            view.records.append(dict(record, pk='56'))
            with self.assertRaisesRegex(BadResponseException, 'Cannot confirm .* coauthor'):
                browserpages.post_data(self.ctx, '/invited/reel/Shared/', 'Shared', 'invited', profile_reel=True)

    def test_carousel_placeholder_is_unavailable_unless_a_real_candidate_exists(self):
        placeholder = {'url': 'http://static.cdninstagram.com/rsrc.php/null.jpg'}
        real = {'url': 'https://m.cdninstagram.com/photo.jpg'}
        image = {'media_type': 1, 'image_versions2': {'candidates': [real]}}
        missing = {'media_type': 1, 'image_versions2': {'candidates': [placeholder]}}
        record = dict(code='Slides', pk='55', media_type=8, taken_at=1700000000,
                      user={'username': 'creator', 'pk': '7'}, carousel_media=[image, missing], carousel_media_count=2)
        with self.assertRaisesRegex(BadResponseException, 'unavailable slides: 2'):
            browserpages._post_from_records([record], 'Slides', 'creator')
        missing['image_versions2']['candidates'].append(real)
        resolved = browserpages._post_from_records([record], 'Slides', 'creator')
        self.assertEqual(resolved['edge_sidecar_to_children']['edges'][1]['node']['display_url'], real['url'])
        resolved['edge_sidecar_to_children']['count'] = 3
        with self.assertRaisesRegex(BadResponseException, '2/3 slides'):
            browserpages._post_from_records([resolved], 'Slides', 'creator')
        record['carousel_media_count'] = 3
        with self.assertRaisesRegex(BadResponseException, '2/3 slides'):
            browserpages._post_from_records([record], 'Slides', 'creator')

    def test_recreated_grid_has_bounded_replay_and_does_not_lose_the_saved_frontier(self):
        observed = [f'Code{i}' for i in range(3466)]
        batch = browserpages._GridBatch('creator', False, observed)
        self.assertEqual(batch.step_budget(continuing=False), browserpages._MAX_GRID_REPLAY_STEPS)
        self.assertEqual(batch.step_budget(continuing=True), browserpages._GRID_SCROLL_STEPS)
        initial = browserpages.View(links={'/creator/p/Code0/': None})
        with self.assertRaisesRegex(BadResponseException, 'before reaching the saved position'):
            batch.check_end(initial, '/creator/', continuing=False)
        initial.links[f'/creator/p/{observed[-1]}/'] = None
        batch.check_end(initial, '/creator/', continuing=False)
        initial.links['/creator/p/Fresh/'] = None
        self.assertTrue(batch(initial, at_limit=True))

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
