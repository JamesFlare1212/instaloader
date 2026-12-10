import json
import os
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from instaloader import Instaloader, Post, Profile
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
        video = SimpleNamespace(shortcode='vid', typename='GraphVideo', is_video=True, video_url='video', url='thumbnail',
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

    def test_fast_shortcode_lookup_is_exact_and_does_not_open_a_known_post(self):
        self.base.with_suffix('.json').write_text('{"instaloader":{"node_type":"Post"},"node":{"code":"Ab_1"}}')
        self.base.with_suffix('.post-id').write_bytes(b'broken')
        with patch('instaloader.browserpages.post_data', side_effect=AssertionError('detail request')):
            post = Post.from_shortcode(self.loader.context, 'Ab_1', lazy=True)
            self.assertFalse(self.loader.download_post(post, 'target', fast_update=True))
            for code in ('ab_1', 'Ab'):
                with self.subTest(code=code), self.assertRaisesRegex(AssertionError, 'detail request'):
                    self.loader.download_post(Post.from_shortcode(self.loader.context, code, lazy=True), 'target',
                                              fast_update=True)

    def test_default_story_target_is_per_account(self):
        group = Mock(owner_username='demo', itemcount=1)
        group.get_items.return_value = ['story']
        with patch.object(self.loader, 'get_stories', return_value=[group]), \
             patch.object(self.loader, 'download_storyitem') as download:
            for userids in (None, [7]):
                self.loader.download_stories(userids)
                download.assert_called_with('story', Path('demo') / '：stories')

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
        post = Mock(shortcode='album', typename='GraphSidecar', is_video=False, mediacount=2, date_local=self.stamp)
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
        self.assertFalse(self.loader.download_post(post, 'target'))
        post.get_sidecar_nodes.assert_called_once_with(0, -1)
        self.loader.download_pic.assert_called_once_with(filename=str(self.base), url='video', mtime=self.stamp,
                                                         filename_suffix='2')
        post.get_sidecar_nodes.reset_mock()
        self.loader.download_pic.reset_mock()
        self.assertFalse(self.loader.download_post(post, 'target', fast_update=True))
        post.get_sidecar_nodes.assert_not_called()
        self.loader.download_pic.assert_not_called()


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
        from_shortcode.assert_called_once_with(loader.context, 'code', lazy=True)
        loader.check_profile_id.assert_called_once_with('name', None)
        loader.download_hashtag.assert_called_once_with(hashtag='test', max_count=7, fast_update=True,
                                                       post_filter=None, profile_pic=True, posts=True)
        loader.download_location.assert_called_once_with(location='123', max_count=7, fast_update=True, post_filter=None)
        for method in (loader.download_feed_posts, loader.download_saved_posts):
            method.assert_called_once_with(fast_update=True, max_count=7, post_filter=None)
        loader.download_stories.assert_called_once_with(fast_update=True, storyitem_filter=None)
        loader.download_post.assert_called_once_with('post', '-code', fast_update=True)
        loader.download_profiles.assert_called_once_with({loader.check_profile_id.return_value}, True, True,
                                                         False, False, False, False, True, None, None,
                                                         latest_stamps=None, reels=False)
        loader.save_session_to_file.assert_not_called()

    def test_scan_task_logs_in_and_combines_filtered_following_with_explicit_accounts(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / 'scan.toml'
        config.write_text(f'''
officals = [15] # Bob
stars = [
    15, 20, 25, # Bob, Carmen, Emma
]

[tasks.other]
login = "other"
sections = ["posts"]
include = ["elsewhere"]

[tasks.update]
login = "Reader"
sections = ["reels", "highlights"]
following = true
exclude_ids = ["officals", "stars", 35]
include = ["Carmen", "Dan", "dan"]
sessionfile = "reader.session"
dirname_pattern = "{directory.as_posix()}/{{target}}"
''', encoding='utf-8')

        def login(loader, username, _sessionfile):
            loader.context.username = username

        def followees(context, username):
            self.assertEqual(username, 'reader')
            self.assertEqual(context.username, 'reader')
            return [Profile(context, {'username': name, 'id': uid})
                    for name, uid in [('alice', 10), ('bob', 15), ('carmen', 20), ('emma', 25), ('frank', 35)]]

        def resolve(context, username):
            return Profile(context, {'username': username, 'id': {'carmen': 20, 'dan': 30}[username]})

        argv = ['instaloader', '--config', str(config), '--task', 'update', '--fast-update', '--quiet']
        with patch.object(cli.sys, 'argv', argv), \
             patch.object(Instaloader, 'load_session_from_file', autospec=True, side_effect=login) as load, \
             patch.object(Instaloader, 'test_login', return_value='reader'), \
             patch.object(Instaloader, 'save_session_to_file') as save, \
             patch.object(cli.browserpages, 'followees', side_effect=followees) as following, \
             patch.object(Profile, 'from_username', side_effect=resolve) as profile, \
             patch.object(Instaloader, 'download_profiles') as download, self.assertRaises(SystemExit) as result:
            cli.main()
        self.assertEqual(result.exception.code, cli.ExitCode.SUCCESS)
        self.assertEqual(load.call_args.args[1:], ('reader', 'reader.session'))
        save.assert_called_once_with('reader.session')
        following.assert_called_once()
        self.assertEqual([args.args[1] for args in profile.call_args_list], ['carmen', 'dan'])
        profiles, *options = download.call_args.args
        self.assertEqual({p.username: p.userid for p in profiles}, {'alice': 10, 'carmen': 20, 'dan': 30})
        self.assertEqual(options, [False, False, False, False, True, False, True, None, None])
        self.assertEqual(download.call_args.kwargs, {'latest_stamps': None, 'reels': True})
        for excluded in ('bob', 'emma', 'frank'):
            self.assertFalse((directory / excluded).exists())
        self.assertEqual((directory / 'alice' / 'id').read_text().strip(), '10')

    def test_runs_multiple_scan_tasks_in_order_with_separate_loaders(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / 'scan.toml'
        config.write_text('''
[tasks.second]
login = "bob"
sections = ["posts"]
include = ["nasa"]
sessionfile = "bob.session"
dirname_pattern = "bob/{target}"

[tasks.first]
login = "alice"
sections = ["reels"]
following = true
exclude_ids = [123]
sessionfile = "alice.session"
dirname_pattern = "alice/{target}"
''', encoding='utf-8')

        for first_result, remaining, overall in [
            (cli.ExitCode.SUCCESS, 1, cli.ExitCode.NON_FATAL_ERROR),
            (cli.ExitCode.DOWNLOAD_ABORTED, 0, cli.ExitCode.DOWNLOAD_ABORTED),
        ]:
            with self.subTest(first_result=first_result):
                log = directory / f'requests-{first_result}.jsonl'
                argv = ['instaloader', '--config', str(config), '--task', 'first', 'second', '--request-log', str(log)]
                first, second = Mock(has_stored_errors=True), Mock(has_stored_errors=False)

                def run(loader, *_targets, **_kwargs):
                    if loader is second:
                        first.close.assert_called_once_with()
                        return cli.ExitCode.SUCCESS
                    return first_result

                with patch.object(cli.sys, 'argv', argv), \
                     patch.object(cli, 'Instaloader', side_effect=[first, second]) as loader, \
                     patch.object(cli, '_main', side_effect=run) as execute, self.assertRaises(SystemExit) as result:
                    cli.main()
                self.assertEqual(result.exception.code, overall)
                self.assertEqual(loader.call_count, 1 + remaining)
                self.assertEqual(execute.call_count, 1 + remaining)
                self.assertEqual(loader.call_args_list[0].kwargs['dirname_pattern'], 'alice/{target}')
                first_call = execute.call_args_list[0]
                self.assertEqual(first_call.args, (first, ['@alice']))
                self.assertEqual(first_call.kwargs['username'], 'alice')
                self.assertEqual(first_call.kwargs['sessionfile'], 'alice.session')
                self.assertEqual(first_call.kwargs['exclude_followee_ids'], {123})
                self.assertTrue(first_call.kwargs['download_reels'])
                self.assertFalse(first_call.kwargs['download_posts'])
                first.close.assert_called_once_with()
                if remaining:
                    self.assertEqual(loader.call_args_list[1].kwargs['dirname_pattern'], 'bob/{target}')
                    second_call = execute.call_args_list[1]
                    self.assertEqual(second_call.args, (second, ['nasa']))
                    self.assertEqual(second_call.kwargs['username'], 'bob')
                    self.assertEqual(second_call.kwargs['sessionfile'], 'bob.session')
                    self.assertFalse(second_call.kwargs['exclude_followee_ids'])
                    self.assertFalse(second_call.kwargs['download_reels'])
                    self.assertTrue(second_call.kwargs['download_posts'])
                    self.assertIs(first.context._transport.request_log, second.context._transport.request_log)
                    second.close.assert_called_once_with()
                events = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual([event['event'] for event in events], ['run_start', 'run_end'])
                self.assertEqual(events[-1]['exit_code'], overall)

    def test_invalid_scan_tasks_and_list_requests_fail_before_loader_creation(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / 'scan.toml'
        daily = '[tasks.daily]\nlogin = "reader"\nfollowing = true\n'
        multi = daily + 'sections = ["posts"]\n[tasks.other]\nlogin = "other"\ninclude = ["nasa"]\nsections = ["posts"]'
        for contents, args, message in [
            ('', ['--task', 'daily'], 'expected one or more'),
            (daily + 'sections = ["reel"]', [], 'sections must be'),
            (daily + 'sections = ["posts"]\nexclude_ids = [true]', [], 'positive integer IDs'),
            (daily + 'sections = ["posts"]\nexclude_ids = ["missing"]', [], "unknown ID group 'missing'"),
            ('stars = [15, false]\n' + daily + 'sections = ["posts"]', [], "ID group 'stars' must be a list"),
            (daily + 'sections = ["posts"]\n[tasks.other]', [], 'select a task with --task'),
            (daily + 'sections = ["posts"]', ['--task', 'daily', 'missing'], "unknown task 'missing'"),
            (daily + 'sections = ["posts"]\n[tasks.other]', ['--task', 'daily', 'other'], 'task other: login'),
            (multi, ['--task', 'daily', 'other', '--sessionfile', 'shared'], 'across different login accounts'),
            (daily + 'sections = ["posts"]', ['nasa'], '--config cannot be combined'),
            (daily + 'sections = ["posts"]', ['--reels'], 'instead of using section flags'),
            (None, ['--list-following'], 'requires --login or --load-cookies'),
            (None, ['--list-followers', 'nasa'], 'requires --login or --load-cookies'),
            (None, ['--login', 'reader', '--list-following', 'nasa', 'natgeo'], 'at most one profile'),
            (None, ['--login', 'reader', '--list-followers', 'nasa/followers'], 'expects an Instagram username'),
            (None, ['--task', 'daily'], '--task requires --config'),
        ]:
            with self.subTest(args=args, contents=contents):
                argv = ['instaloader', *args]
                if contents is not None:
                    config.write_text(contents, encoding='utf-8')
                    argv.extend(('--config', str(config)))
                stderr = StringIO()
                with patch.object(cli.sys, 'argv', argv), patch.object(cli, 'Instaloader') as loader, \
                     redirect_stderr(stderr), self.assertRaises(SystemExit) as result:
                    cli.main()
                self.assertEqual(result.exception.code, cli.ExitCode.INIT_FAILURE)
                self.assertIn(message, stderr.getvalue())
                loader.assert_not_called()

    def test_conflicting_arguments_fail_before_loader_creation(self):
        stderr = StringIO()
        with patch.object(cli.sys, 'argv', ['instaloader', '--no-resume', '--resume-prefix', 'resume']), \
             patch.object(cli, 'Instaloader') as loader, redirect_stderr(stderr), self.assertRaises(SystemExit) as err:
            cli.main()
        self.assertEqual(err.exception.code, cli.ExitCode.INIT_FAILURE)
        self.assertEqual(stderr.getvalue(), '--no-resume and --resume-prefix given; That contradicts.\n')
        loader.assert_not_called()
