import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from instaloader import Instaloader, Profile, browserpages
from instaloader.exceptions import BadResponseException
from instaloader.lateststamps import LatestStamps


class PipelineEfficiency(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.loader = Instaloader(quiet=True, dirname_pattern=str(self.root / '{target}'), resume_prefix=None)
        self.addCleanup(self.loader.close)
        self.ctx = self.loader.context

    def test_count_never_hydrates_one_extra_item(self):
        def posts():
            yield 'first'
            self.fail('read past the count')
        with patch.object(self.loader, 'download_post') as download:
            self.loader.posts_download_loop(posts(), 'demo', max_count=1)
            self.loader.posts_download_loop(posts(), 'demo', max_count=0)
        download.assert_called_once_with('first', target='demo')

    def test_grid_media_requires_complete_records_and_explicit_media_mode(self):
        node = dict(pk='11', code='POST', user={'username': 'demo', 'pk': '7'}, caption=None,
                    taken_at=1, media_type=1, image_versions2={'candidates': [{'url': 'https://example.test/m.jpg'}]})
        view = browserpages.View(records=[node]); row = {'code': 'POST'}
        self.assertIsNone(browserpages.grid_post(self.ctx, view, row, 'demo'))
        self.ctx.use_grid_media = True
        self.assertEqual(browserpages.grid_post(self.ctx, view, row, 'demo')['id'], '11')
        self.assertIsNone(browserpages.grid_post(self.ctx, view, row, 'other'))
        view.records = [dict(node, media_type=2)]
        self.assertIsNone(browserpages.grid_post(self.ctx, view, row, 'demo'))
        view.records = [dict(node, media_type=8, carousel_media=[node], carousel_media_count=2)]
        self.assertIsNone(browserpages.grid_post(self.ctx, view, row, 'demo'))
        view.records = [node, dict(node, pk='12')]
        self.assertIsNone(browserpages.grid_post(self.ctx, view, row, 'demo'))
        view.records = [{k: v for k, v in node.items() if k != 'caption'}]
        self.assertIsNone(browserpages.grid_post(self.ctx, view, row, 'demo'))

    def test_profile_seed_is_one_shot_and_session_scoped(self):
        seed = browserpages.View()
        self.ctx.remember_profile_grid('demo', 7, seed)
        with self.ctx.anonymous_copy():
            self.assertIsNone(self.ctx.take_profile_grid('demo', 7))
        self.assertIsNone(self.ctx.take_profile_grid('demo', 8))
        self.assertIs(self.ctx.take_profile_grid('demo', 7), seed)
        self.assertIsNone(self.ctx.take_profile_grid('demo', 7))

    def test_failed_story_does_not_commit_timestamp(self):
        self.ctx.username = 'demo'
        story = Mock(owner_username='demo', itemcount=1)
        item = SimpleNamespace(date_local=LatestStamps(str(self.root/'none')).get_last_story_timestamp('demo'))
        story.get_items.return_value = [item]
        stamps = Mock(); stamps.get_last_story_timestamp.return_value = item.date_local.replace(year=1969)
        with patch.object(self.loader, 'get_stories', return_value=iter([story])), \
                patch.object(self.loader, 'download_storyitem', side_effect=BadResponseException('media incomplete')):
            self.loader.download_stories([7], latest_stamps=stamps)
        stamps.set_last_story_timestamp.assert_not_called()

    def test_missing_stamped_avatar_is_repaired_and_cover_uses_headers(self):
        profile = Profile(self.ctx, {'id': '7', 'username': 'demo', 'profile_pic_url_hd': 'https://example.test/p.jpg'})
        stamps = LatestStamps(str(self.root / 'stamps.ini'))
        def response(*args):
            r = requests.Response(); r.status_code = 200; r.raw = BytesIO(b'img')
            r.headers.update({'Last-Modified': 'Tue, 10 Jan 2023 15:45:00 GMT', 'Content-Length': '3'})
            return r
        with patch.object(self.ctx, 'get_raw', side_effect=response) as get, \
                patch.object(self.ctx, 'head', side_effect=response) as head:
            self.loader.download_profilepic_if_new(profile, stamps)
            self.loader.download_profilepic_if_new(profile, stamps)
            self.assertEqual(get.call_count, 1)
            next(self.root.rglob('*.jpg')).unlink()
            self.loader.download_profilepic_if_new(profile, stamps)
            self.assertEqual(get.call_count, 2)
            for _ in range(2):
                self.loader.download_title_pic('https://example.test/c.jpg', 'demo', 'cover', profile)
            self.assertEqual(get.call_count, 3)
            head.assert_called_once_with('https://example.test/c.jpg')
