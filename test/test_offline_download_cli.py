import os
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from instaloader import Instaloader
from instaloader import __main__ as cli


class DownloadPaths(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name) / 'media'
        with patch('instaloader.instaloader.InstaloaderContext'):
            self.loader = Instaloader(dirname_pattern=directory.name, filename_pattern='media',
                                      post_metadata_txt_pattern='', save_metadata=False)
        self.loader.context.max_connection_attempts = 1
        self.loader.context.error_catcher.side_effect = lambda *_: nullcontext()
        self.stamp = datetime(2020, 5, 2, tzinfo=timezone.utc)

    def test_pic_uses_suffix_and_checks_url_then_response_extension(self):
        response = SimpleNamespace(headers={'Content-Type': 'image/JPEG; charset=binary'})
        self.loader.context.get_raw.return_value = response
        self.loader.context.write_raw.side_effect = lambda _, p: Path(p).write_bytes(b'picture')
        expected = str(self.base) + '_2.jpg'
        nominal = str(self.base) + '_2.png'
        args = str(self.base), 'https://media.invalid/file.png?q=1', self.stamp, '2'
        self.assertTrue(self.loader.download_pic(*args))
        self.assertEqual(Path(expected).read_bytes(), b'picture')
        self.assertEqual(os.stat(expected).st_mtime, self.stamp.timestamp())
        self.assertFalse(self.loader.download_pic(*args))
        Path(nominal).touch()
        self.assertFalse(self.loader.download_pic(*args))
        self.assertEqual(self.loader.context.get_raw.call_args_list, [call(args[1])] * 2)
        self.loader.context.write_raw.assert_called_once_with(response, expected)
        self.assertEqual(self.loader.context.log.call_args_list, [
            call(expected + ' exists', end=' ', flush=True), call(nominal + ' exists', end=' ', flush=True)])

    def test_post_and_story_cache_hits_and_mixed_video_results(self):
        video = SimpleNamespace(typename='GraphVideo', is_video=True, video_url='video', url='thumbnail',
                                date_local=self.stamp)
        self.loader.download_pic = Mock(return_value=True)
        jpg, mp4 = (self.base.with_suffix(ext) for ext in ('.jpg', '.mp4'))
        jpg.touch()
        for download in (self.loader.download_post, self.loader.download_storyitem):
            with self.subTest(download=download.__name__):
                self.assertIs(download(video, 'target'), False)
                self.loader.download_pic.assert_called_once_with(filename=str(self.base), url='video', mtime=self.stamp)
                self.loader.download_pic.reset_mock()
                self.assertEqual(self.loader.context.log.call_args_list, [call(str(jpg) + ' exists', end=' ', flush=True),
                                                                          call()])
                self.loader.context.log.reset_mock()
        jpg.unlink()
        mp4.touch()
        self.assertIs(self.loader.download_post(video, 'target'), False)
        self.assertIs(self.loader.download_storyitem(video, 'target'), True)
        self.assertEqual(self.loader.download_pic.call_args_list,
                         [call(filename=str(self.base), url='thumbnail', mtime=self.stamp)] * 2)

    def test_fast_update_continues_stories_and_highlights_after_cached_item(self):
        group = Mock(owner_username='demo', title='Trip', itemcount=2)
        group.get_items.return_value = ['cached', 'missing']
        for source, download, args in [('get_stories', self.loader.download_stories, ()),
                                       ('get_highlights', self.loader.download_highlights, (7,))]:
            with self.subTest(source=source), patch.object(self.loader, source, return_value=[group]), \
                 patch.object(self.loader, 'download_highlight_cover'), \
                 patch.object(self.loader, 'download_storyitem', side_effect=[False, True]) as item:
                download(*args, fast_update=True, filename_target='target')
                self.assertEqual(item.call_args_list, [call('cached', 'target'), call('missing', 'target')])

    def test_sidecar_short_circuit_requires_all_enabled_files(self):
        post = Mock(typename='GraphSidecar', is_video=False, mediacount=2, date_local=self.stamp)
        post.get_is_videos.return_value = [False, True]
        post.get_sidecar_nodes.return_value = [SimpleNamespace(display_url='picture', video_url=None),
                                              SimpleNamespace(display_url='thumbnail', video_url='video')]
        files = [self.base.with_name(name) for name in ('media_1.jpg', 'media_2.jpg', 'media_2.mp4')]
        for path in files:
            path.touch()
        self.loader.download_pic = Mock(return_value=True)
        self.assertFalse(self.loader.download_post(post, 'target'))
        self.assertEqual(self.loader.context.log.call_args_list,
                         [call(str(p) + ' exists', end=' ', flush=True) for p in files] + [call()])
        post.get_sidecar_nodes.assert_not_called()
        self.loader.download_pic.assert_not_called()
        files[-1].unlink()
        self.assertTrue(self.loader.download_post(post, 'target'))
        post.get_sidecar_nodes.assert_called_once_with(0, -1)
        self.assertEqual(self.loader.download_pic.call_args_list, [
            call(filename=str(self.base), url=url, mtime=self.stamp, filename_suffix=suffix)
            for url, suffix in [('picture', '1'), ('thumbnail', '2'), ('video', '2')]])


class CliContracts(unittest.TestCase):
    def test_headless_flag_overrides_headed_environment(self):
        for argv, headed, expected in [([], '', True), ([], '1', False),
                                       (['--headless', 'true'], '1', True), (['--headless', 'false'], '', False)]:
            def check(loader, *_args, **_kwargs):
                self.assertIs(loader.context._transport.headless, expected)
                with loader.anonymous_copy() as copy:
                    self.assertIs(copy.context._transport.headless, expected)
                return cli.ExitCode.SUCCESS

            with self.subTest(argv=argv, headed=headed), patch.dict(os.environ, {'INSTALOADER_CAMOUFOX_HEADED': headed}), \
                 patch.object(cli.sys, 'argv', ['instaloader', *argv, 'fixture']), patch.object(cli, '_main', check), \
                 self.assertRaises(SystemExit) as result:
                cli.main()
            self.assertEqual(result.exception.code, cli.ExitCode.SUCCESS)

    def test_target_dispatch_and_profile_batch(self):
        loader = Mock(download_geotags=False)
        loader.context.is_logged_in = loader.context.iphone_support = False
        loader.context.error_catcher.side_effect = lambda *_: nullcontext()
        targets = ['name/', '#test', '%123', ':feed', ':stories', ':saved', '-code']
        with patch.object(cli.Post, 'from_shortcode', return_value='post') as from_shortcode:
            self.assertEqual(cli._main(loader, targets, fast_update=True, max_count=7), cli.ExitCode.SUCCESS)
        from_shortcode.assert_called_once_with(loader.context, 'code')
        loader.check_profile_id.assert_called_once_with('name', None)
        loader.download_hashtag.assert_called_once_with(hashtag='test', max_count=7, fast_update=True,
                                                       post_filter=None, profile_pic=True, posts=True)
        loader.download_location.assert_called_once_with(location='123', max_count=7, fast_update=True, post_filter=None)
        for method in (loader.download_feed_posts, loader.download_saved_posts):
            method.assert_called_once_with(fast_update=True, max_count=7, post_filter=None)
        loader.download_stories.assert_called_once_with(fast_update=True, storyitem_filter=None)
        loader.download_post.assert_called_once_with('post', '-code')
        loader.download_profiles.assert_called_once_with({loader.check_profile_id.return_value}, True, True,
                                                         False, False, False, False, True, None, None,
                                                         latest_stamps=None, reels=False)
        loader.save_session_to_file.assert_not_called()

    def test_conflicting_arguments_fail_before_loader_creation(self):
        stderr = StringIO()
        with patch.object(cli.sys, 'argv', ['instaloader', '--fast-update', '--no-pictures']), \
             patch.object(cli, 'Instaloader') as loader, redirect_stderr(stderr), self.assertRaises(SystemExit) as err:
            cli.main()
        self.assertEqual(err.exception.code, cli.ExitCode.INIT_FAILURE)
        self.assertEqual(stderr.getvalue(), '--no-pictures and --fast-update cannot be used together.\n')
        loader.assert_not_called()
