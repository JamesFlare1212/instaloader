"""Download pictures (or videos) along with their captions and other metadata from Instagram."""

import ast
import datetime
import os
import re
import sys
from argparse import ArgumentParser, ArgumentTypeError, BooleanOptionalAction, Namespace, SUPPRESS
from contextlib import nullcontext, redirect_stdout
from enum import IntEnum
from io import TextIOWrapper
from typing import List, Optional, TextIO

from requests.cookies import RequestsCookieJar

from . import (AbortDownloadException, BadCredentialsException, BadResponseException,
               BrowserVerificationRequiredException, Instaloader, InstaloaderException, InvalidArgumentException,
               LoginException, Post, Profile, ProfileNotExistsException, StoryItem, TwoFactorAuthRequiredException,
               __version__, load_structure_from_file)
from . import browserpages
from .instaloader import (get_default_session_filename, get_default_stamps_filename)
from .lateststamps import LatestStamps
from .requestlog import RequestLog
from .scanconfig import ScanTask, load_scan_tasks
try:
    import browser_cookie3  # type: ignore[import-not-found,import-untyped]
    bc3_library = True
except ImportError:
    bc3_library = False


class ExitCode(IntEnum):
    SUCCESS = 0
    NON_FATAL_ERROR = 1
    INIT_FAILURE = 2
    LOGIN_FAILURE = 3
    DOWNLOAD_ABORTED = 4
    USER_ABORTED = 5
    UNEXPECTED_ERROR = 99

def usage_string():
    argv0 = os.path.basename(sys.argv[0])
    argv0 = "instaloader" if argv0 == "__main__.py" else argv0
    return """
{0} [--comments] [--geotags]
{2:{1}} [--stories] [--highlights] [--tagged] [--reels] [--igtv]
{2:{1}} [--login YOUR-USERNAME] [--fast-update]
{2:{1}} profile | "#hashtag" | %%location_id | :stories | :feed | :saved
{0} --login YOUR-USERNAME --list-following [PROFILE]
{0} --login YOUR-USERNAME --list-followers [PROFILE]
{0} --config FILE [--task NAME [NAME ...]]
{0} --help""".format(argv0, len(argv0), '')


def http_status_code_list(code_list_str: str) -> List[int]:
    codes = [int(s) for s in code_list_str.split(',')]
    for code in codes:
        if not 100 <= code <= 599:
            raise ArgumentTypeError("Invalid HTTP status code: {}".format(code))
    return codes


def filterstr_to_filterfunc(filter_str: str, item_type: type):
    """Takes an --post-filter=... or --storyitem-filter=... filter
     specification and makes a filter_func Callable out of it."""

    class TransformFilterAst(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name):
            if not isinstance(node.ctx, ast.Load):
                raise InvalidArgumentException("Invalid filter: Modifying variables ({}) not allowed.".format(node.id))
            if node.id == "datetime":
                return node
            if not hasattr(item_type, node.id):
                raise InvalidArgumentException("Invalid filter: {} not a {} attribute.".format(node.id,
                                                                                               item_type.__name__))
            new_node = ast.Attribute(ast.copy_location(ast.Name('item', ast.Load()), node), node.id,
                                     ast.copy_location(ast.Load(), node))
            return ast.copy_location(new_node, node)

    input_filename = '<command line filter parameter>'
    compiled_filter = compile(TransformFilterAst().visit(ast.parse(filter_str, filename=input_filename, mode='eval')),
                              filename=input_filename, mode='eval')

    def filterfunc(item) -> bool:
        return bool(eval(compiled_filter, {'item': item, 'datetime': datetime.datetime}))  # pylint: disable=eval-used

    return filterfunc


def get_cookies_from_instagram(domain: str, browser: str, cookie_file: Optional[str] = None):
    supported_browsers = {
        "brave": browser_cookie3.brave,
        "chrome": browser_cookie3.chrome,
        "chromium": browser_cookie3.chromium,
        "edge": browser_cookie3.edge,
        "firefox": browser_cookie3.firefox,
        "librewolf": browser_cookie3.librewolf,
        "opera": browser_cookie3.opera,
        "opera_gx": browser_cookie3.opera_gx,
        "safari": browser_cookie3.safari,
        "vivaldi": browser_cookie3.vivaldi,
    }

    if browser not in supported_browsers:
        raise InvalidArgumentException("Loading cookies from the specified browser failed\n"
                                       "Supported browsers are Brave, Chrome, Chromium, Edge, Firefox, LibreWolf, "
                                       "Opera, Opera_GX, Safari and Vivaldi")

    cookies = RequestsCookieJar()
    browser_cookies = supported_browsers[browser](cookie_file=cookie_file, domain_name=domain)

    for cookie in browser_cookies:
        if cookie.domain.lstrip('.').lower() in (domain, 'www.' + domain) and not cookie.is_expired():
            cookies.set_cookie(cookie)

    if cookies:
        print(f"Cookies loaded successfully from {browser}")
    else:
        raise LoginException(f"No cookies found for Instagram in {browser}, "
                             f"Are you logged in successfully in {browser}?")

    return cookies


def import_session(browser: str, instaloader: Instaloader, cookiefile: Optional[str]):
    cookie = get_cookies_from_instagram('instagram.com', browser, cookiefile)
    if cookie is not None:
        instaloader.context.update_cookies(cookie)
        username = instaloader.test_login()
        if not username:
            raise LoginException(f"Not logged in. Are you logged in successfully in {browser}?")
        instaloader.context.username = username
        print(f"{username} has been successfully logged in.")
        print(f"Next time use --login={username} to reuse the same session.")


def _print_relations(instaloader: Instaloader, relation: str, target: str, output: TextIO) -> None:
    context = instaloader.context
    if not context.username:
        raise LoginException(f'Login is required to list {relation}.')
    target = target or context.username
    read_profiles = browserpages.followers if relation == 'followers' else browserpages.followees
    with context.error_catcher(f'{relation.capitalize()} list of {target}'):
        profiles = read_profiles(context, target)
        print('id\tusername\tnickname', file=output)
        for profile in profiles:
            nickname = ''
            with context.error_catcher(f'Nickname of {profile.username}'):
                nickname = re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', profile.full_name or '')
            print(f'{profile.userid}\t{profile.username}\t{nickname}', file=output)


def _main(instaloader: Instaloader, targetlist: List[str],
          username: Optional[str] = None, password: Optional[str] = None,
          sessionfile: Optional[str] = None,
          download_profile_pic: bool = True, download_posts=True,
          download_stories: bool = False,
          download_highlights: bool = False,
          download_tagged: bool = False,
          download_reels: bool = False,
          download_igtv: bool = False,
          fast_update: bool = False,
          latest_stamps_file: Optional[str] = None,
          max_count: Optional[int] = None, post_filter_str: Optional[str] = None,
          storyitem_filter_str: Optional[str] = None,
          browser: Optional[str] = None,
          cookiefile: Optional[str] = None,
          relation_listing: tuple[str, str, TextIO] | None = None,
          exclude_followee_ids: frozenset[int] = frozenset()) -> ExitCode:
    """Download set of profiles, hashtags etc. and handle logging in and session files if desired."""
    post_filter = None
    if post_filter_str is not None:
        post_filter = filterstr_to_filterfunc(post_filter_str, Post)
        instaloader.context.log('Only download posts with property "{}".'.format(post_filter_str))
    storyitem_filter = None
    if storyitem_filter_str is not None:
        storyitem_filter = filterstr_to_filterfunc(storyitem_filter_str, StoryItem)
        instaloader.context.log('Only download storyitems with property "{}".'.format(storyitem_filter_str))
    latest_stamps = None
    if latest_stamps_file is not None:
        latest_stamps = LatestStamps(latest_stamps_file)
        instaloader.context.log(f"Using latest stamps from {latest_stamps_file}.")
    if browser and bc3_library:
        import_session(browser.lower(), instaloader, cookiefile)
    elif browser and not bc3_library:
        raise InvalidArgumentException("browser_cookie3 library is needed to load cookies from browsers")
    if username is not None:
        if not re.match(r"^[A-Za-z0-9._]+$", username):
            instaloader.context.error("Warning: Parameter \"{}\" for --login is not a valid username.".format(username))
        try:
            instaloader.load_session_from_file(username, sessionfile)
        except FileNotFoundError as err:
            if sessionfile is not None:
                print(err, file=sys.stderr)
            instaloader.context.log("Session file does not exist yet - Logging in.")
        if not instaloader.context.is_logged_in or username != instaloader.test_login():
            if password is not None:
                try:
                    instaloader.login(username, password)
                except BrowserVerificationRequiredException:
                    instaloader.finish_browser_login()
                except TwoFactorAuthRequiredException:
                    instaloader.context.error("Warning: There have been reports of 2FA currently not working. "
                                              "Consider importing session cookies from your browser with "
                                              "--load-cookies.")
                    while True:
                        try:
                            code = input("Enter 2FA verification code: ")
                            instaloader.two_factor_login(code)
                            break
                        except BadCredentialsException as err:
                            print(err, file=sys.stderr)
                            pass
            else:
                try:
                    instaloader.interactive_login(username)
                except KeyboardInterrupt:
                    print("\nInterrupted by user.", file=sys.stderr)
                    return ExitCode.USER_ABORTED
        instaloader.context.log("Logged in as %s." % username)
    if instaloader.download_geotags and not instaloader.context.is_logged_in:
        instaloader.context.error("Warning: Login is required to download geotags of posts.")
    profiles = set()

    exit_code = ExitCode.SUCCESS
    try:
        if relation_listing is not None:
            _print_relations(instaloader, *relation_listing)
        for target in targetlist:
            if (target.endswith('.json') or target.endswith('.json.xz')) and os.path.isfile(target):
                with instaloader.context.error_catcher(target):
                    structure = load_structure_from_file(instaloader.context, target)
                    if isinstance(structure, Post):
                        if post_filter is not None and not post_filter(structure):
                            instaloader.context.log("<{} ({}) skipped>".format(structure, target), flush=True)
                            continue
                        instaloader.context.log("Downloading {} ({})".format(structure, target))
                        instaloader.download_post(structure, os.path.dirname(target), fast_update=fast_update)
                    elif isinstance(structure, StoryItem):
                        if storyitem_filter is not None and not storyitem_filter(structure):
                            instaloader.context.log("<{} ({}) skipped>".format(structure, target), flush=True)
                            continue
                        instaloader.context.log("Attempting to download {} ({})".format(structure, target))
                        instaloader.download_storyitem(structure, os.path.dirname(target))
                    elif isinstance(structure, Profile):
                        raise InvalidArgumentException("Profile JSON are ignored. Pass \"{}\" to download that profile"
                                                       .format(structure.username))
                    else:
                        raise InvalidArgumentException("{} JSON file not supported as target"
                                                       .format(structure.__class__.__name__))
                continue
            target = target.rstrip('/')
            with instaloader.context.error_catcher(target):
                if re.match(r"^@[A-Za-z0-9._]+$", target):
                    instaloader.context.log("Retrieving followees of %s..." % target[1:])
                    for followee in browserpages.followees(instaloader.context, target[1:]):
                        if followee.userid in exclude_followee_ids:
                            continue
                        with instaloader.context.error_catcher(followee.username):
                            stored = instaloader.load_profile_id(followee.username)
                            stamped = latest_stamps.get_profile_id(followee.username) if latest_stamps else None
                            if any(uid not in (None, followee.userid) for uid in (stored, stamped)):
                                raise BadResponseException('Following dialog and stored profile IDs differ; '
                                                           'archive unchanged.')
                            if stored is None:
                                instaloader.save_profile_id(followee)
                            profiles.add(followee)
                elif re.match(r"^#\w+$", target):
                    instaloader.download_hashtag(hashtag=target[1:], max_count=max_count, fast_update=fast_update,
                                                 post_filter=post_filter,
                                                 profile_pic=download_profile_pic, posts=download_posts)
                elif re.match(r"^-[A-Za-z0-9-_]+$", target):
                    post = Post.from_shortcode(instaloader.context, target[1:], lazy=fast_update)
                    instaloader.download_post(post, target, fast_update=fast_update)
                elif re.match(r"^%[0-9]+$", target):
                    instaloader.download_location(location=target[1:], max_count=max_count, fast_update=fast_update,
                                                  post_filter=post_filter)
                elif target == ":feed":
                    instaloader.download_feed_posts(fast_update=fast_update, max_count=max_count,
                                                    post_filter=post_filter)
                elif target == ":stories":
                    instaloader.download_stories(fast_update=fast_update, storyitem_filter=storyitem_filter)
                elif target == ":saved":
                    instaloader.download_saved_posts(fast_update=fast_update, max_count=max_count,
                                                     post_filter=post_filter)
                elif re.match(r"^[A-Za-z0-9._]+$", target):
                    profiles.add(instaloader.check_profile_id(target, latest_stamps))
                else:
                    target_type = {
                        '#': 'hashtag',
                        '%': 'location',
                        '-': 'shortcode',
                    }.get(target[0], 'username')
                    raise ProfileNotExistsException('Invalid {} {}'.format(target_type, target))
        if len(profiles) > 1:
            instaloader.context.log("Downloading {} profiles: {}".format(len(profiles),
                                                                         ' '.join([p.username for p in profiles])))
        if instaloader.context.iphone_support and profiles and (download_profile_pic or download_posts) and \
           not instaloader.context.is_logged_in:
            instaloader.context.log("Hint: Login to download higher-quality versions of pictures.")
        if relation_listing is None:
            instaloader.download_profiles(
                profiles,
                download_profile_pic,
                download_posts,
                download_tagged,
                download_igtv,
                download_highlights,
                download_stories,
                fast_update,
                post_filter,
                storyitem_filter,
                latest_stamps=latest_stamps,
                reels=download_reels,
            )

    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        exit_code = ExitCode.USER_ABORTED
    except AbortDownloadException as exc:
        print("\nDownload aborted: {}.".format(exc), file=sys.stderr)
        exit_code = ExitCode.DOWNLOAD_ABORTED
    if instaloader.context.is_logged_in:
        instaloader.save_session_to_file(sessionfile)
    if not targetlist and relation_listing is None:
        if instaloader.context.is_logged_in:
            instaloader.context.log("No targets were specified, thus nothing has been downloaded.")
        else:
            instaloader.context.log("usage:" + usage_string())
            exit_code = ExitCode.INIT_FAILURE
    return exit_code


def _relation_from_args(args: Namespace) -> tuple[str, str] | None:
    for relation in ('following', 'followers'):
        target = getattr(args, f'list_{relation}')
        if target is None:
            continue
        if args.profile or not (args.login or args.load_cookies):
            raise InvalidArgumentException(f'--list-{relation} requires --login or --load-cookies '
                                           'and accepts at most one profile.')
        if target:
            target = target.removeprefix('@')
            if not re.fullmatch(browserpages.NAME, target):
                raise InvalidArgumentException(f'--list-{relation} expects an Instagram username.')
        return relation, target.lower()
    return None


def _scan_tasks_from_args(args: Namespace) -> list[tuple[str, ScanTask]]:
    if args.config is None:
        if args.task is not None:
            raise InvalidArgumentException('--task requires --config.')
        return []
    if any((args.relation, args.profile, args.login is not None, args.load_cookies is not None)):
        raise InvalidArgumentException('--config cannot be combined with targets, --login, --load-cookies, '
                                       '--list-following or --list-followers.')
    if any((args.no_profile_pic, args.profile_pic_only, args.no_posts, args.stories_only, args.stories,
            args.highlights, args.tagged, args.reels, args.igtv)):
        raise InvalidArgumentException('Select profile sections in the scan config instead of using section flags.')
    tasks = load_scan_tasks(args.config, args.task)
    if len({task.login for _, task in tasks}) > 1 and (args.sessionfile is not None or args.password is not None):
        raise InvalidArgumentException('Cannot share --sessionfile or --password across different login accounts.')
    return tasks


def _task_args(args: Namespace, task: ScanTask) -> Namespace:
    sections = task.sections
    return Namespace(**(vars(args) | {
        'login': task.login,
        'profile': task.targets,
        'sessionfile': task.sessionfile if args.sessionfile is None else args.sessionfile,
        'dirname_pattern': task.dirname_pattern if args.dirname_pattern is None else args.dirname_pattern,
        'no_profile_pic': 'profile-pic' not in sections,
        'no_posts': 'posts' not in sections,
        'stories': 'stories' in sections,
        'highlights': 'highlights' in sections,
        'tagged': 'tagged' in sections,
        'reels': 'reels' in sections,
        'igtv': 'igtv' in sections,
    }))


def _run_download(args: Namespace, request_log: Optional[RequestLog], *, task_name: Optional[str] = None,
                  exclude_followee_ids: frozenset[int] = frozenset()) -> ExitCode:
    loader = Instaloader(sleep=not args.no_sleep, quiet=args.quiet, user_agent=args.user_agent,
                         headless=None if args.headless is None else args.headless == 'true',
                         dirname_pattern=args.dirname_pattern, filename_pattern=args.filename_pattern,
                         download_pictures=not args.no_pictures,
                         download_videos=not args.no_videos, download_video_thumbnails=not args.no_video_thumbnails,
                         download_geotags=args.geotags,
                         download_comments=args.comments, save_metadata=not args.no_metadata_json,
                         compress_json=not args.no_compress_json,
                         post_metadata_txt_pattern=args.post_metadata_txt_pattern,
                         storyitem_metadata_txt_pattern=args.storyitem_metadata_txt_pattern,
                         max_connection_attempts=args.max_connection_attempts,
                         request_timeout=args.request_timeout,
                         resume_prefix=args.resume_prefix,
                         check_resume_bbd=not args.use_aged_resume_files,
                         slide=args.slide,
                         fatal_status_codes=args.abort_on,
                         iphone_support=not args.no_iphone,
                         title_pattern=args.title_pattern,
                         sanitize_paths=args.sanitize_paths)
    try:
        if request_log is not None:
            loader.context._transport.request_log = request_log
        if task_name is not None:
            loader.context.log(f'Running scan task {task_name!r}.')
        loader.context.retry_429 = args.retry_429
        relation: tuple[str, str] | None = args.relation
        listing = None if relation is None else (*relation, sys.stdout)
        if listing and isinstance(listing[2], TextIOWrapper) and not listing[2].isatty():
            listing[2].reconfigure(encoding='utf-8')
        with (redirect_stdout(sys.stderr) if listing else nullcontext()):
            exit_code = _main(loader,
                              args.profile,
                              username=args.login.lower() if args.login is not None else None,
                              password=args.password,
                              sessionfile=args.sessionfile,
                              download_profile_pic=not args.no_profile_pic or args.profile_pic_only,
                              download_posts=not (args.no_posts or args.stories_only or args.profile_pic_only),
                              download_stories=args.stories or args.stories_only,
                              download_highlights=args.highlights,
                              download_tagged=args.tagged,
                              download_reels=args.reels,
                              download_igtv=args.igtv,
                              fast_update=args.fast_update,
                              latest_stamps_file=args.latest_stamps,
                              max_count=args.count,
                              post_filter_str=args.post_filter,
                              storyitem_filter_str=args.storyitem_filter,
                              browser=args.load_cookies,
                              cookiefile=args.cookiefile,
                              relation_listing=listing,
                              exclude_followee_ids=exclude_followee_ids)
        if exit_code == ExitCode.SUCCESS and loader.has_stored_errors:
            return ExitCode.NON_FATAL_ERROR
        return exit_code
    finally:
        loader.close()


def main():
    parser = ArgumentParser(description=__doc__, add_help=False, usage=usage_string(),
                            epilog="Camoucat fork. See docs/usage.md in this checkout.",
                            fromfile_prefix_chars='+')

    g_targets = parser.add_argument_group("What to Download",
                                          "Specify a list of targets. For each of these, Instaloader creates a folder "
                                          "and downloads posts exposed by the page:")
    g_targets.add_argument('profile', nargs='*',
                           help="Download posts visible on a profile.")
    g_targets.add_argument('_at_profile', nargs='*', metavar="@profile",
                           help="Download all followees of profile. Requires login. "
                                "Consider using :feed rather than @yourself.")
    g_targets.add_argument('_hashtag', nargs='*', metavar='"#hashtag"', help="Download #hashtag.")
    g_targets.add_argument('_location', nargs='*', metavar='%location_id',
                           help="Download %%location_id. Requires login.")
    g_targets.add_argument('_feed', nargs='*', metavar=":feed",
                           help="Download pictures from your feed. Requires login.")
    g_targets.add_argument('_stories', nargs='*', metavar=":stories",
                           help="Download the stories of your followees. Requires login.")
    g_targets.add_argument('_saved', nargs='*', metavar=":saved",
                           help="Download the posts that you marked as saved. Requires login.")
    g_targets.add_argument('_singlepost', nargs='*', metavar="-- -shortcode",
                           help="Download the post with the given shortcode")
    g_targets.add_argument('_json', nargs='*', metavar="filename.json[.xz]",
                           help="Re-Download the given object.")
    g_targets.add_argument('_fromfile', nargs='*', metavar="+args.txt",
                           help="Read targets (and options) from given textfile.")
    g_rel = g_targets.add_mutually_exclusive_group()
    g_rel.add_argument('--list-following', nargs='?', const='', metavar='PROFILE',
                       help='Print accounts followed by PROFILE (default: your login account). Requires login.')
    g_rel.add_argument('--list-followers', nargs='?', const='', metavar='PROFILE',
                       help='Print accounts following PROFILE (default: your login account). Requires login.')
    g_targets.add_argument('--config', metavar='FILE', help='Read a profile scan task from a TOML file.')
    g_targets.add_argument('--task', nargs='+', action='extend', metavar='NAME',
                           help='Run the selected tasks from --config in the given order.')

    g_post = parser.add_argument_group("What to Download of each Post")

    g_prof = parser.add_argument_group("What to Download of each Profile")

    g_prof.add_argument('-P', '--profile-pic-only', action='store_true',
                        help=SUPPRESS)
    g_prof.add_argument('--no-posts', action='store_true',
                        help="Do not download regular posts.")
    g_prof.add_argument('--no-profile-pic', action='store_true',
                        help='Do not download profile picture.')
    g_post.add_argument('--slide', action='store',
                        help='Set what image/interval of a sidecar you want to download.')
    g_post.add_argument('--no-pictures', action='store_true',
                        help='Do not download post pictures. '
                             'Implies --no-video-thumbnails, does not imply --no-videos.')
    g_post.add_argument('-V', '--no-videos', action='store_true',
                        help='Do not download videos.')
    g_post.add_argument('--no-video-thumbnails', action='store_true',
                        help='Do not download thumbnails of videos.')
    g_post.add_argument('-G', '--geotags', action='store_true',
                        help='Download geotags when available. Geotags are stored as a '
                             'text file with the location\'s name and a Google Maps link. '
                             'This requires an additional request to the Instagram '
                             'server for each picture. Requires login.')
    g_post.add_argument('-C', '--comments', action='store_true',
                        help='Download and update comments for each post. '
                             'This requires an additional request to the Instagram '
                             'server for each post, which is why it is disabled by default. Requires login.')
    g_post.add_argument('--no-captions', action='store_true',
                        help='Do not create txt files.')
    g_post.add_argument('--post-metadata-txt', action='append',
                        help='Template to write in txt file for each Post.')
    g_post.add_argument('--storyitem-metadata-txt', action='append',
                        help='Template to write in txt file for each StoryItem.')
    g_post.add_argument('--no-metadata-json', action='store_true',
                        help='Do not create a JSON file containing the metadata of each post.')
    g_post.add_argument('--metadata-json', action='store_true',
                        help=SUPPRESS)
    g_post.add_argument('--no-compress-json', action='store_true',
                        help='Do not xz compress JSON files, rather create pretty formatted JSONs.')
    g_prof.add_argument('-s', '--stories', action='store_true',
                        help='Also download stories of each profile that is downloaded. Requires login.')
    g_prof.add_argument('--stories-only', action='store_true',
                        help=SUPPRESS)
    g_prof.add_argument('--highlights', action='store_true',
                        help='Also download highlights of each profile that is downloaded. Requires login.')
    g_prof.add_argument('--tagged', action='store_true',
                        help='Also download posts where each profile is tagged.')
    g_prof.add_argument('--reels', action='store_true',
                        help='Also download Reels videos.')
    g_prof.add_argument('--igtv', action='store_true',
                        help='Also download IGTV videos.')

    g_cond = parser.add_argument_group("Which Posts to Download")

    g_cond.add_argument('-F', '--fast-update', action='store_true',
                        help='Skip locally archived posts by shortcode and continue scanning. Existing media files '
                             'are skipped in all modes.')
    g_cond.add_argument('--latest-stamps', nargs='?', metavar='STAMPSFILE', const=get_default_stamps_filename(),
                        help='Store the timestamps of latest media scraped for each profile. This allows updating '
                             'your personal Instagram archive even if you delete the destination directories. '
                             'If STAMPSFILE is not provided, defaults to ' + get_default_stamps_filename())
    g_cond.add_argument('--post-filter', '--only-if', metavar='filter',
                        help='Expression that, if given, must evaluate to True for each post to be downloaded. Must be '
                             'a syntactically valid python expression. Variables are evaluated to '
                             'instaloader.Post attributes. Example: --post-filter=viewer_has_liked.')
    g_cond.add_argument('--storyitem-filter', metavar='filter',
                        help='Expression that, if given, must evaluate to True for each storyitem to be downloaded. '
                             'Must be a syntactically valid python expression. Variables are evaluated to '
                             'instaloader.StoryItem attributes.')

    g_cond.add_argument('-c', '--count', type=int,
                        help='Do not attempt to download more than COUNT posts. '
                             'Applies to #hashtag, %%location_id, :feed, and :saved.')

    g_login = parser.add_argument_group('Login (Download Private Profiles)',
                                        'Instaloader can login to Instagram. This allows downloading private profiles. '
                                        'To login, pass the --login option. Your session cookie (not your password!) '
                                        'will be saved to a local file to be reused next time you want Instaloader '
                                        'to login. Instead of --login, the --load-cookies option can be used to '
                                        'import a session from a browser.')
    g_login.add_argument('-l', '--login', metavar='YOUR-USERNAME',
                         help='Login name (profile name) for your Instagram account.')
    g_login.add_argument('-b', '--load-cookies', metavar='BROWSER-NAME',
                         help='Browser name to load cookies from Instagram')
    g_login.add_argument('-B', '--cookiefile', metavar='COOKIE-FILE',
                         help='Cookie file of a profile to load cookies')
    g_login.add_argument('-f', '--sessionfile',
                         help='Path for loading and storing session key file. '
                              'Defaults to ' + get_default_session_filename("<login_name>"))
    g_login.add_argument('-p', '--password', metavar='YOUR-PASSWORD',
                         help='Password for your Instagram account. Without this option, '
                              'you\'ll be prompted for your password interactively if '
                              'there is not yet a valid session file.')

    g_how = parser.add_argument_group('How to Download')
    g_how.add_argument('--headless', choices=('true', 'false'),
                       help='Hide the Camoucat window (true) or show it (false), overriding INSTALOADER_CAMOUCAT_HEADED.')
    g_how.add_argument('--dirname-pattern',
                       help='Name of directory where to store posts. {profile} is replaced by the profile name, '
                            '{target} is replaced by the target you specified, i.e. either :feed, #hashtag or the '
                            'profile name. Defaults to \'{target}\'.')
    g_how.add_argument('--filename-pattern',
                       help='Prefix of filenames for posts and stories, relative to the directory given with '
                            '--dirname-pattern. {profile} is replaced by the profile name,'
                            '{target} is replaced by the target you specified, i.e. either :feed'
                            '#hashtag or the profile name. Defaults to \'{date_utc}_UTC\'')
    g_how.add_argument('--title-pattern',
                       help='Prefix of filenames for profile pics, hashtag profile pics, and highlight covers. '
                            'Defaults to \'{date_utc}_UTC_{typename}\' if --dirname-pattern contains \'{target}\' '
                            'or \'{dirname}\', or if --dirname-pattern is not specified. Otherwise defaults to '
                            '\'{target}_{date_utc}_UTC_{typename}\'.')
    g_how.add_argument('--resume-prefix', metavar='PREFIX',
                       help='Prefix for filenames that are used to save the information to resume an interrupted '
                            'download.')
    g_how.add_argument('--sanitize-paths', action='store_true',
                       help='Sanitize paths so that the resulting file and directory names are valid on both '
                            'Windows and Unix.')
    g_how.add_argument('--no-resume', action='store_true',
                       help='Do not resume a previously-aborted download iteration, and do not save such information '
                            'when interrupted.')
    g_how.add_argument('--use-aged-resume-files', action='store_true', help=SUPPRESS)
    g_how.add_argument('--user-agent',
                       help='Optional browser User-Agent. By default Camoucat uses its own.')
    g_how.add_argument('-S', '--no-sleep', action='store_true', help=SUPPRESS)
    g_how.add_argument('--max-connection-attempts', metavar='N', type=int, default=3,
                       help='Maximum number of connection attempts until a request is aborted. Defaults to 3. If a '
                            'connection fails, it can be manually skipped by hitting CTRL+C. Set this to 0 to retry '
                            'infinitely.')
    g_how.add_argument('--commit-mode', action='store_true', help=SUPPRESS)
    g_how.add_argument('--request-timeout', metavar='N', type=float, default=300.0,
                       help='Seconds to wait before timing out a connection request. Defaults to 300.')
    g_how.add_argument('--abort-on', type=http_status_code_list, metavar="STATUS_CODES",
                       help='Comma-separated list of HTTP status codes that cause Instaloader to abort, bypassing all '
                            'retry logic.')
    g_how.add_argument('--retry-429', action=BooleanOptionalAction, default=True,
                       help='Retry temporary HTTP 429 responses by default after 5, 10, 20, 40 and 60 minutes '
                            'or longer if requested by Retry-After. '
                            'Does not retry credential submissions or override --abort-on 429.')
    g_how.add_argument('--no-iphone', action='store_true',
                        help='Compatibility option. The browser backend does not use a mobile API.')

    g_misc = parser.add_argument_group('Miscellaneous Options')
    g_misc.add_argument('-q', '--quiet', action='store_true',
                        help='Disable user interaction, i.e. do not print messages (except errors) and fail '
                             'if login credentials are needed but not given. This makes Instaloader suitable as a '
                             'cron job.')
    g_misc.add_argument('--request-log', metavar='FILE',
                        help='Write sanitized browser request/response events to a new JSON Lines file.')
    g_misc.add_argument('-h', '--help', action='help', help='Show this help message and exit.')
    g_misc.add_argument('--version', action='version', help='Show version number and exit.',
                        version=__version__)

    args = parser.parse_args()
    request_log = None
    exit_code = ExitCode.UNEXPECTED_ERROR
    try:
        args.relation = _relation_from_args(args)
        tasks = _scan_tasks_from_args(args)
        if (args.login is None and args.load_cookies is None) and (args.stories or args.stories_only):
            print("Login is required to download stories.", file=sys.stderr)
            args.stories = False
            if args.stories_only:
                raise InvalidArgumentException()

        if ':feed-all' in args.profile or ':feed-liked' in args.profile:
            raise InvalidArgumentException(":feed-all and :feed-liked were removed. Use :feed as target and "
                                           "eventually --post-filter=viewer_has_liked.")

        post_metadata_txt_pattern = '\n'.join(args.post_metadata_txt) if args.post_metadata_txt else None
        storyitem_metadata_txt_pattern = '\n'.join(args.storyitem_metadata_txt) if args.storyitem_metadata_txt else None

        if args.no_captions:
            if not (post_metadata_txt_pattern or storyitem_metadata_txt_pattern):
                post_metadata_txt_pattern = ''
                storyitem_metadata_txt_pattern = ''
            else:
                raise InvalidArgumentException("--no-captions and --post-metadata-txt or --storyitem-metadata-txt "
                                               "given; That contradicts.")

        if args.no_resume and args.resume_prefix:
            raise InvalidArgumentException("--no-resume and --resume-prefix given; That contradicts.")
        args.resume_prefix = None if args.no_resume else (args.resume_prefix or 'iterator')
        args.post_metadata_txt_pattern = post_metadata_txt_pattern
        args.storyitem_metadata_txt_pattern = storyitem_metadata_txt_pattern

        if args.login and args.load_cookies:
            raise InvalidArgumentException('--load-cookies and --login cannot be used together.')

        if args.request_log:
            try:
                request_log = RequestLog(args.request_log)
            except OSError as err:
                raise InvalidArgumentException(f'Cannot create request log: {err}') from err
            request_log.event('run_start')
        if not tasks:
            exit_code = _run_download(args, request_log)
        else:
            task_exit_code = ExitCode.SUCCESS
            for name, task in tasks:
                result = _run_download(_task_args(args, task), request_log, task_name=name,
                                       exclude_followee_ids=task.exclude_ids)
                if result != ExitCode.SUCCESS:
                    task_exit_code = result
                if result not in (ExitCode.SUCCESS, ExitCode.NON_FATAL_ERROR):
                    break
            exit_code = task_exit_code
    except InvalidArgumentException as err:
        print(err, file=sys.stderr)
        exit_code = ExitCode.INIT_FAILURE
    except LoginException as err:
        print(err, file=sys.stderr)
        exit_code = ExitCode.LOGIN_FAILURE
    except AbortDownloadException as err:
        print(f'Download aborted: {err}', file=sys.stderr)
        exit_code = ExitCode.DOWNLOAD_ABORTED
    except KeyboardInterrupt:
        print('\nInterrupted by user.', file=sys.stderr)
        exit_code = ExitCode.USER_ABORTED
    except InstaloaderException as err:
        print("Fatal error: %s" % err, file=sys.stderr if args.relation else None)
        exit_code = ExitCode.UNEXPECTED_ERROR
    finally:
        if request_log is not None:
            try:
                request_log.event('run_end', exit_code=int(exit_code))
            finally:
                request_log.close()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
