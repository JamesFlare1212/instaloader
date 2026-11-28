import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from camoufox.pkgman import launch_path
from playwright.sync_api import sync_playwright

from instaloader import (AbortDownloadException, BadResponseException, Instaloader, InvalidArgumentException,
                         Profile, get_json_structure)
from instaloader import browserpages
from instaloader.__main__ import ExitCode, _main
from instaloader.camoufoxtransport import browser_dir


class FollowingDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.firefox.launch(executable_path=launch_path(browser_dir()), headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.loader = Instaloader(quiet=True, sleep=False, dirname_pattern=str(self.directory / '{target}'))
        self.addCleanup(self.loader.close)
        self.paths = []
        self.source = {'id': '1', 'username': 'origin'}
        self.rows = '<a href="/Alice/">Alice</a><a href="/alice">Alice</a><a href="/bob">Bob</a>'
        self.page.route('**/*', self.route)
        self.enterContext(patch.object(browserpages, 'SITE', 'http://following.localhost'))
        self.enterContext(patch.object(self.loader.context, 'browser_page', self.read_page))

    def route(self, route):
        path = urlsplit(route.request.url).path
        self.paths.append(path)
        if path == '/rows':
            return route.fulfill(json=[{'username': 'Alice', 'pk': 10}, {'username': 'BOB', 'pk': 11, 'id': '12'},
                                       {'username': 'suggested', 'id': 9}])
        if path in ('/bob/', '/alice/'):
            name = path.strip('/')
            records = [{'username': name, 'id': 15 if name == 'bob' else 10, 'full_name': name.title()}]
            html = f'<script type="application/json">{json.dumps(records)}</script>'
            return route.fulfill(content_type='text/html', body=html)
        if path != '/origin/':
            return route.fulfill(status=404, body='not found')
        records = [self.source, {'username': 'alice', 'id': 800}]
        route.fulfill(content_type='text/html', body=f'''
            <main><a href="/suggested/">Suggested</a><a href="#" onclick="openList()">2 following</a></main>
            <script type="application/json">{json.dumps(records)}</script>
            <dialog><a href="#">Menu</a><a href="/hidden/" hidden>Hidden</a>
            <button role="tab" onclick="showTags()">Hashtags</button><div id="rows"></div></dialog>
            <script>
            function openList() {{ document.querySelector('dialog').showModal(); fetch('/rows');
                setTimeout(() => document.querySelector('#rows').innerHTML = {json.dumps(self.rows)}, 400); }}
            function showTags() {{ document.querySelector('dialog').insertAdjacentHTML('beforeend',
                '<a href="/explore/tags/fixture/">#fixture</a>'); }}
            </script>''')

    def read_page(self, path, select=None, *, scroll=False, viewer=False, panel=None):
        return browserpages.read_view(self.page, path, select, scroll, viewer, 2500, (), panel)

    def test_cli_one_source_visit_dialog_scoped_ids_lazy_verified_metadata(self):
        with patch.object(self.loader, 'download_profiles') as download:
            self.assertEqual(_main(self.loader, ['@Origin']), ExitCode.SUCCESS)
        profiles = {p.username: p for p in download.call_args.args[0]}
        self.assertEqual({k: p.userid for k, p in profiles.items()}, {'alice': 10, 'bob': 15})
        self.assertEqual(self.paths.count('/origin/'), 1)
        self.assertEqual(self.paths.count('/rows'), 1)
        self.assertEqual(self.paths.count('/bob/'), 1)
        self.assertNotIn('/origin/following/', self.paths)
        self.assertNotIn('/alice/', self.paths)
        self.assertEqual(get_json_structure(profiles['alice'])['node']['full_name'], 'Alice')
        self.assertEqual(profiles['alice'].full_name, 'Alice')
        self.assertEqual(self.paths.count('/alice/'), 1)
        self.assertEqual((self.directory / 'alice/id').read_text().strip(), '10')

    def test_cli_preserves_conflicting_archive_identity(self):
        row = Profile._from_following_row(self.loader.context, {'username': 'alice', 'id': '10'})
        target = self.directory / 'alice'
        target.mkdir()
        (target / 'id').write_text('999')
        with patch.object(browserpages, 'followees', return_value=[row]), \
             patch.object(self.loader, 'download_profiles') as download:
            _main(self.loader, ['@origin'])
        self.assertEqual((target / 'id').read_text(), '999')
        self.assertEqual(download.call_args.args[0], set())
        self.assertTrue(any('archive unchanged' in msg for msg in self.loader.context.error_log))

    def test_hashtags_click_and_confirmed_or_unknown_empty(self):
        p = Profile(self.loader.context, self.source)
        self.assertEqual([tag.name for tag in p.get_followed_hashtags()], ['fixture'])
        self.rows = 'Not following anyone yet.'
        self.assertEqual(list(p.get_followees()), [])
        self.rows = 'Loading…'
        with self.assertRaisesRegex(BadResponseException, 'confirmed empty'):
            p.get_followees()
        self.assertEqual(self.paths.count('/origin/'), 3)
        self.assertNotIn('/origin/following/', self.paths)

    def test_source_identity_and_blocked_before_click(self):
        p = Profile(self.loader.context, {'username': 'origin', 'id': '2'})
        with self.assertRaisesRegex(BadResponseException, 'Conflicting profile ID'):
            p.get_followees()
        self.source['has_blocked_viewer'] = True
        with self.assertRaises(AbortDownloadException):
            p.get_followed_hashtags()
        self.assertNotIn('/rows', self.paths)
        with self.assertRaises(InvalidArgumentException):
            self.read_page('/origin/following/')
        self.assertNotIn('/origin/following/', self.paths)

    def test_reassigned_name_does_not_change_lightweight_identity(self):
        profile = Profile._from_following_row(self.loader.context, {'username': 'bob', 'id': '11'})
        with self.assertRaisesRegex(BadResponseException, 'expected ID 11'):
            get_json_structure(profile)
        self.assertEqual(profile.userid, 11)
        self.assertNotIn('full_name', profile._node)
