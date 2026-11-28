import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import camoufox_archive as driver


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        url = f'http://127.0.0.1:{self.server.server_port}'
        if self.path == '/file':
            mime, body = 'image/jpeg', b'\xff\xd8\xff\xe0' + bytes(range(256)) * 2048
        elif self.path == '/partial':
            self.send_response(206)
            self.send_header('Content-Type', 'video/mp4')
            self.end_headers()
            self.wfile.write(b'incomplete')
            return
        else:
            node = {'code': 'A', 'user': {'username': 'sample'}, 'media_type': 8, 'carousel_media_count': 3, 'carousel_media': [
                {'pk': '123', 'display_url': url + '/file'}, {'pk': '456', 'media_type': 2, 'display_url': url + '/file', 'video_url': url + '/partial'}]}
            noise = dict(node, user={'username': 'other'}, carousel_media=[{'display_url': url + '/wrong'}])
            reel = {'id': 'highlight:4', 'user': {'username': 'sample'}, 'items': [
                {'pk': 55, 'display_url': url + '/file'}]}
            payload = json.dumps([node, noise, reel, dict(reel, id='highlight:5', items=[{'pk': 66}])])
            mime, body = 'text/html', f'<main>Fixture</main><script type="application/json">{payload}</script>'.encode()
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ArchiveTest(unittest.TestCase):
    def test_camoufox_download_and_isolation(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server, tempfile.TemporaryDirectory() as tmp:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            site = f'http://127.0.0.1:{server.server_port}'
            profile = Path(tmp) / 'profile'
            try:
                with (driver.open_profile(profile, headless=True) as ctx, patch.object(driver, 'SITE', site),
                      patch.object(driver, 'allowed_media', lambda u: u.startswith(site + '/'))):
                    a = driver.Archive(ctx, 'sample', Path(tmp))
                    a.visit('posts', 'A', '/p/A/')
                    a.flush()
                    folder = a.root / 'posts/item-A'
                    self.assertEqual((folder / 'media-123-image.jpg').read_bytes(), b'\xff\xd8\xff\xe0' + bytes(range(256)) * 2048)
                    manifest = json.loads((folder / 'item.json').read_text())
                    self.assertEqual(manifest['files'], ['media-123-image.jpg', 'media-456-poster.jpg'])
                    self.assertEqual([s['media_id'] for s in manifest['slides']], ['123', '456'])
                    self.assertEqual((manifest['status'], manifest['declared_count']), ('partial', 3))
                    self.assertIn('206', (folder / 'item.json').read_text())
                    self.assertFalse(any(folder.glob('*.part')))
                    self.assertFalse(any(folder.glob('*.mp4')))
                    mtime = (folder / 'media-123-image.jpg').stat().st_mtime_ns
                    parts, meta = a.records['A']
                    a.records['A'] = (parts[::-1], meta)
                    a.flush()
                    self.assertEqual(mtime, (folder / 'media-123-image.jpg').stat().st_mtime_ns)
                    self.assertEqual(json.loads((folder / 'item.json').read_text())['slides'][0]['assets'], {'poster': 'media-456-poster.jpg'})
                    a.visit('highlights', '4', '/stories/highlights/4/')
                    self.assertEqual(list(a.records), ['55'])
                    a.page.evaluate("localStorage.setItem('fixture-session', 'saved')")
                    device = '() => [navigator.userAgent, navigator.platform, navigator.hardwareConcurrency]'
                    observed = a.page.evaluate(device)
                with driver.open_profile(profile, headless=True) as ctx:
                    page = ctx.new_page()
                    page.goto(site)
                    self.assertEqual(page.evaluate("localStorage.getItem('fixture-session')"), 'saved')
                    self.assertEqual(page.evaluate(device), observed)
            finally:
                server.shutdown()


if __name__ == '__main__':
    unittest.main()
