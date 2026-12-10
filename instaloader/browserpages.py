"""Read models from ordinary browser navigations. The site owns its network protocol."""

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkdtemp
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from typing import Optional
from urllib.parse import quote, urlsplit

from playwright.sync_api import Error as BrowserError

from .exceptions import AbortDownloadException, BadResponseException, InvalidArgumentException, RateLimited

SITE = 'https://www.instagram.com'
NAME = r'[A-Za-z0-9_][A-Za-z0-9._]{0,29}'
CODE = r'[A-Za-z0-9_-]+'
_GRID_SCROLL_STEPS = 150
_MAX_GRID_REPLAY_STEPS = 1500


class PageIdentityUnavailable(BadResponseException):
    pass


class _StoryRedirect(PageIdentityUnavailable):
    def __init__(self, destination, view):
        super().__init__(f'viewer redirected to {destination}')
        self.view = view


def segment(value, pattern):
    if not re.fullmatch(pattern, str(value)):
        raise InvalidArgumentException('Invalid browser page identifier')
    return quote(str(value), safe='')


def objects(data):
    if isinstance(data, dict):
        yield data
        for child in data.values():
            yield from objects(child)
    elif isinstance(data, list):
        for child in data:
            yield from objects(child)


def owner(node):
    user = node.get('user') or node.get('owner')
    return str(user.get('username') or '').lower() if isinstance(user, dict) else ''


def identifier(node):
    return str(node.get('pk') or node.get('id') or '').partition('_')[0]


@dataclass
class View:
    records: list = field(default_factory=list)
    links: dict = field(default_factory=dict)
    avatar: str = ''
    reels_tab: Optional[bool] = None
    paused: bool = False
    story_targets: Optional[dict] = None
    page_path: str = ''
    empty_marker: str = ''

    def post_links(self, username=None, reels=False):
        result = {}
        for path in self.links:
            match = re.fullmatch(rf'/(?:({NAME})/)?(p|reel)/({CODE})/?', path)
            if not match or (reels and match[2] != 'reel'):
                continue
            if not username or not match[1] or match[1].lower() == username:
                result[match[3]] = path
        return result


class _GridBatch:
    def __init__(self, username, reels, observed, log=None):
        self.username, self.reels = username, reels
        self.log = log
        self.new_links = 0
        self.seen = set(observed)
        self.frontier = set(observed[-24:])
        self.size = max(1, min(24, len(self.seen)))

    def step_budget(self, continuing):
        if continuing or not self.seen:
            return _GRID_SCROLL_STEPS
        return min(_MAX_GRID_REPLAY_STEPS, _GRID_SCROLL_STEPS + len(self.seen))

    def __call__(self, view, at_limit):
        self.new_links = len(view.post_links(self.username, self.reels).keys() - self.seen)
        return self.new_links >= (1 if at_limit else self.size)

    def report_wait(self, path):
        if self.log:
            self.log(f'Waiting for grid batch on {path}: {len(self.seen)} previously seen, '
                     f'{self.new_links}/{self.size} new links observed.', flush=True)

    def check_end(self, view, path, continuing):
        if not continuing and self.frontier:
            links = view.post_links(self.username, self.reels).keys()
            if links <= self.seen and not self.frontier.intersection(links):
                raise BadResponseException(f'Browser grid ended before reaching the saved position on {path}.')


def _profile_link(path):
    match = re.fullmatch(rf'/({NAME})/?', path)
    if match and match[1].lower() not in ('explore', 'accounts', 'reels', 'direct', 'stories', 'p', 'reel'):
        return match[1].lower()
    return None


def _scroll_panel_bottom(scope):
    return scope.evaluate('''dialog => {
        const box = [dialog, ...dialog.querySelectorAll('*')].find(e =>
            /auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight);
        if (!box) return true;
        const end = box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
        box.scrollBy(0, Math.max(300, box.clientHeight * 0.85));
        return end;
    }''')


@dataclass
class _ProfileRelationPanel:
    username: str
    expected_id: Optional[int]
    relation: str
    hashtags: bool = False
    clicked: bool = False
    ids: dict = field(default_factory=dict)
    full_names: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    blocked: set = field(default_factory=set)

    def reset(self):
        self.clicked = False
        self.ids.clear()
        self.full_names.clear()
        self.blocked.clear()

    def observe(self, node):
        name = node.get('username')
        if not isinstance(name, str) or not re.fullmatch(NAME, name):
            return False
        name = name.lower()
        if name != self.username and (not self.clicked or self.hashtags):
            return False
        if node.get('has_blocked_viewer'):
            self.blocked.add(name)
        full_name = node.get('full_name')
        for key in ('pk', 'id'):
            uid = str(node.get(key))
            if re.fullmatch('[1-9][0-9]*', uid):
                self.ids.setdefault(name, set()).add(uid)
                if self.clicked and not self.hashtags and isinstance(full_name, str):
                    self.full_names.setdefault((name, uid), set()).add(full_name)
        return False

    def check_owner(self):
        if self.username in self.blocked:
            raise AbortDownloadException('This profile is not accessible to the current session.')
        ids = self.ids.get(self.username)
        if not ids:
            raise PageIdentityUnavailable(f'The profile page did not identify {self.username}.')
        if len(ids) != 1 or (self.expected_id is not None and str(self.expected_id) not in ids):
            raise BadResponseException(f'Conflicting profile ID for {self.username}.')

    def read(self, page, path, timeout, view, check):
        def check_path():
            dialog_path = f'{path}{self.relation}/'
            actual = urlsplit(page.url).path.rstrip('/')
            check(dialog_path if self.clicked and actual == dialog_path.rstrip('/') else path)

        wait = min(timeout, 10000)
        deadline = time.monotonic() + min(2.5, wait / 1000)
        while self.username not in self.ids and time.monotonic() < deadline:
            check_path()
            page.wait_for_timeout(100)
        self.check_owner()
        main = page.get_by_role('main')
        label_suffix = r'followers?' if self.relation == 'followers' else 'following'
        label = re.compile(rf'^[\d,.]+(?:[KMB])?\s+{label_suffix}$', re.I)
        counter = main.get_by_role('link', name=label).or_(main.get_by_role('button', name=label))
        dialog = page.get_by_role('dialog')
        try:
            counter.wait_for(timeout=wait)
            self.clicked = True
            counter.click(timeout=wait)
            dialog.wait_for(timeout=wait)
            check_path()
            if self.hashtags:
                dialog.get_by_role('tab', name=re.compile(r'^hashtags$', re.I)).click(timeout=wait)
        except BrowserError as err:
            check_path()
            raise BadResponseException(f'Could not open the {self.relation} dialog for {self.username}.') from err

        subject = r"(?:you|[\w.]+) (?:aren['’]t|isn['’]t) following "
        if self.hashtags:
            empty_text = (rf"no hashtags(?: followed)?|{subject}any hashtags|"
                          r"[\w.]+ (?:don['’]t|doesn['’]t) follow any hashtags")
        elif self.relation == 'followers':
            empty_text = r'no followers|(?:you|this account|[\w.]+) (?:have|has) no followers'
        else:
            empty_text = rf'no following|no accounts followed|not following anyone|{subject}anyone'
        empty = dialog.get_by_text(re.compile(rf'^(?:{empty_text})(?: yet)?[.!]?$', re.I))
        label = self.relation.capitalize()
        deadline = time.monotonic() + wait / 1000
        stable = 0
        while True:
            check_path()
            self.check_owner()
            if not dialog.is_visible():
                raise BadResponseException(f'{label} dialog closed before the collection was read.')
            before = len(view.links)
            links = dialog.locator('a[href]:visible').evaluate_all('''els => els.filter(e => e.origin === location.origin
                && !/^[?#]|^$/.test(e.getAttribute('href').trim())).map(e => e.pathname)''')
            for link in links:
                if (re.fullmatch(r'/explore/tags/\w+/?', link) if self.hashtags else _profile_link(link)):
                    view.links[link] = None
            if not view.links:
                if empty.first.is_visible():
                    return view
                if time.monotonic() >= deadline:
                    raise BadResponseException(f'{label} dialog has no identifiable rows or confirmed empty state.')
                page.wait_for_timeout(150)
                continue
            if len(view.links) != before:
                deadline = time.monotonic() + wait / 1000
            bottom = _scroll_panel_bottom(dialog)
            stable = stable + 1 if bottom and len(view.links) == before else 0
            if stable >= 3:
                check_path()
                self.check_owner()
                return view
            if time.monotonic() >= deadline:
                raise BadResponseException(f'{label} dialog stopped advancing; listing incomplete.')
            page.wait_for_timeout(700)


def panel_links(page, panel):
    """Only read links inside the specific user-facing collection, never recommendations elsewhere."""
    if panel == 'similar':
        region = page.get_by_role('region', name=re.compile(r'^(similar accounts|suggested for you)$', re.I))
        if region.count() == 1:
            return region
    elif panel == 'top':
        root = page.get_by_role('main')
        tab = root.get_by_role('tab', name=re.compile(r'^top( posts)?$', re.I))
        if tab.count() == 1 and tab.is_visible():
            tab.click()
            return root
    elif panel.startswith('comment:'):
        comment = segment(panel.partition(':')[2], '[0-9]+')
        row = page.get_by_role('listitem').filter(has=page.locator(f'a[href*="/c/{comment}/"]'))
        likes = row.get_by_role('button', name=re.compile(r'^\d[\d,.]* likes?$', re.I))
        if likes.count() == 1 and likes.is_visible():
            likes.click()
            dialog = page.get_by_role('dialog')
            dialog.wait_for(timeout=5000)
            return dialog
    raise BadResponseException(f'Browser page does not expose the requested {panel.partition(":")[0]} list.')


def page_address(url):
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rsplit('@', 1)[-1], query='', fragment='').geturl()


def save_diagnostics(page, path, reason, event=None):
    details = reason
    try:
        now = datetime.now(timezone.utc)
        root = Path('.instaloader-diagnostics').resolve()
        root.mkdir(mode=0o700, exist_ok=True)
        directory = Path(mkdtemp(prefix=now.strftime('%Y%m%dT%H%M%SZ-'), dir=root))
        details += f' Diagnostics: {directory}'
        record = {'time_utc': now.isoformat(), 'reason': reason, 'requested': page_address(path),
                  'page': page_address(page.url)}
        if event:
            record['event'] = event
        try:
            page.screenshot(path=directory / 'page.png', timeout=3000, mask=[page.locator('input, textarea')])
        except (BrowserError, OSError) as capture_error:
            record['screenshot_error'] = type(capture_error).__name__
            details += ' (screenshot unavailable)'
        (directory / 'abort.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception as capture_error:
        details += f' (diagnostics incomplete: {type(capture_error).__name__})'
    return details


@contextmanager
def abort_diagnostics(page, path):
    try:
        yield
    except AbortDownloadException as err:
        event = None
        if isinstance(err, RateLimited):
            event = {'status': 429, 'responses': [dict(url=url, retry_after=value, date=date)
                                                  for url, value, date in err.notices]}
        err.args = (save_diagnostics(page, path, str(err), event),)
        raise


@contextmanager
def _observe_view(page, path, select, viewer, fatal_codes):
    view = View()
    blocked = ''
    rate_limits = []
    site = urlsplit(SITE)
    hosts = {site.netloc, 'i.instagram.com'} if site.netloc == 'www.instagram.com' else {site.netloc}

    def accept(data, source=None):
        nonlocal blocked
        restricted = ('login_required', 'feedback_required', 'checkpoint_required', 'challenge_required')
        for node in objects(data):
            if node.get('message') in restricted:
                blocked = blocked or f"{node['message']} at {page_address(source or page.url)}"
                return
            if select and select(node):
                view.records.append(node)

    def observe(response):
        nonlocal blocked
        url = urlsplit(response.url)
        if url.scheme != site.scheme or url.netloc not in hosts:
            return
        if response.status in (401, 403) or response.status in fatal_codes:
            blocked = blocked or f'HTTP {response.status} at {page_address(response.url)}'
        elif response.status == 429:
            headers = response.headers
            rate_limits.append((page_address(response.url), headers.get('retry-after'), headers.get('date')))
        mime = response.headers.get('content-type', '').partition(';')[0].strip().lower()
        json_mime = mime == 'application/json' or mime.endswith('+json')
        js_data = (response.request.resource_type in ('xhr', 'fetch') and
                   mime in ('text/javascript', 'application/javascript', 'application/x-javascript'))
        if json_mime or js_data:
            try:
                body = response.body().lstrip().removeprefix(b'for (;;);')
                accept(json.loads(body), response.url)
            except (ValueError, BrowserError):
                pass

    def check(expected_path=path, *, access_only=False):
        location = urlsplit(page.url)
        wrong_origin = (location.scheme, location.netloc) != (site.scheme, site.netloc)
        if (blocked or (wrong_origin and not ((rate_limits or access_only) and location.scheme == 'about')) or
                location.path.startswith(('/accounts/login', '/challenge', '/checkpoint', '/accounts/suspended'))):
            reason = blocked or f'unexpected page: {page_address(page.url)}'
            raise AbortDownloadException(f'Login, verification, or access restriction on browser page ({reason}); stopping.')
        if rate_limits:
            raise RateLimited(*rate_limits[0], additional=rate_limits[1:])
        if access_only:
            return
        actual = location.path.rstrip('/')
        expected = urlsplit(expected_path).path.rstrip('/')
        story_slide = viewer and re.fullmatch(re.escape(expected) + r'/\d+', actual)
        canonical_post = (re.fullmatch(rf'/(?:{NAME}/)?(?:p|reel)/{CODE}', expected) and
                          re.fullmatch(rf'/(?:{NAME}/)?(?:p|reel)/' + re.escape(expected.split('/')[-1]), actual))
        if actual != expected and not story_slide and not canonical_post:
            if (viewer and re.fullmatch(rf'/stories/{NAME}', expected) and
                    actual in ('', '/' + expected.rsplit('/', 1)[-1])):
                raise _StoryRedirect(location.path, view)
            raise BadResponseException(f'Browser did not display {expected}/; collection unavailable.')
        view.page_path = location.path

    page.on('response', observe)
    try:
        yield view, accept, check
    finally:
        page.remove_listener('response', observe)


def read_view(page, path, select, scroll, viewer, timeout, fatal_codes, panel, collection=None):
    with abort_diagnostics(page, path), ExitStack() as visit:
        continuing = collection is not None and collection.observation is not None
        if continuing:
            observation = collection.observation
        else:
            lifetime = visit if collection is None else collection
            observation = lifetime.enter_context(_observe_view(page, path, select, viewer, fatal_codes))
            if collection is not None:
                collection.observation = observation
        try:
            view = _read_document(page, path, select, scroll, viewer, timeout, panel, *observation,
                                  collection=collection, continuing=continuing)
        except BrowserError:
            observation[2](access_only=True)
            raise
        if collection is None:
            return view
        snapshot = replace(view)
        view.records, view.links, view.paused = [], {}, False
        return snapshot


def _profile_reels_tab(page, path):
    tablists = page.get_by_role('tablist').evaluate_all('''lists => lists
        .filter(l => l.getClientRects().length && !l.closest('[aria-busy=true]'))
        .map(l => [...l.querySelectorAll('a[href]')].filter(a => a.getClientRects().length &&
            a.origin === location.origin).map(a => a.pathname.replace(/\\/+$/, '').toLowerCase()))''')
    base = path.rstrip('/').lower()
    siblings = {base + suffix for suffix in ('/reels', '/tagged', '/reposts')}
    states = {base + '/reels' in links for links in tablists if base in links and siblings.intersection(links)}
    if len(states) == 1:
        return states.pop()
    return None


def _read_document(page, path, select, scroll, viewer, timeout, panel, view, accept, check, *,
                   collection=None, continuing=False):
    site = urlsplit(SITE)
    if not continuing:
        if re.fullmatch(rf'/{NAME}/(?:following|followers)/?', urlsplit(path).path, re.I):
            raise InvalidArgumentException('Open the relation counter on the profile, not its list URL.')
        try:
            response = page.goto(SITE + path, wait_until='domcontentloaded', timeout=timeout)
        except BrowserError as err:
            check(access_only=True)
            raise AbortDownloadException('Browser navigation failed; stopping without a retry.') from err
    def read_scripts():
        for raw in page.locator('script[type="application/json"]').all_text_contents():
            try:
                accept(json.loads(raw))
            except ValueError:
                continue

    if not continuing:
        page.wait_for_timeout(1000)
        read_scripts()
        if isinstance(scroll, _GridBatch) and scroll.reels and response and response.ok:
            profile = f'/{scroll.username}/'
            if path == profile + 'reels/' and urlsplit(page.url).path.rstrip('/') == profile.rstrip('/'):
                check(profile)
                if _profile_reels_tab(page, profile) is False:
                    check(profile)
                    return View(page_path=profile, reels_tab=False)
    check(path)
    if not continuing:
        if response and response.status in (404, 410):
            raise PageIdentityUnavailable(f'Browser page unavailable (HTTP {response.status}).')
        if not response or not response.ok:
            raise BadResponseException('Browser page unavailable')
    if isinstance(panel, _ProfileRelationPanel):
        return panel.read(page, path, timeout, view, check)
    if panel == 'story_tray' and path == '/':
        deadline = time.monotonic() + min(2.5, timeout / 1000)
        while True:
            check()
            expired = time.monotonic() >= deadline
            if view.records or expired:
                if not view.records:
                    read_scripts()
                view.story_targets = _read_story_tray(page, view.records)
                check()
                if view.story_targets is not None or expired:
                    return view
            page.wait_for_timeout(200)
    if viewer:
        button = page.get_by_role('button', name=re.compile(r'^(view|watch) story$', re.I))
        if button.count() and button.first.is_visible():
            button.first.click()
            page.wait_for_timeout(800)
            read_scripts()
            check()
    if select and not scroll and not view.records:
        deadline = time.monotonic() + min(2.5, timeout / 1000)
        while not view.records and time.monotonic() < deadline:
            check()
            page.wait_for_timeout(100)
    if continuing:
        scope = collection.scope
    else:
        scope = panel_links(page, panel) if panel else None
        if collection is not None:
            collection.scope = scope
    relation = path.rstrip('/').endswith('/liked_by')
    if relation and scope is None:
        scope = page.get_by_role('dialog').first
        try:
            scope.wait_for(timeout=min(timeout, 5000))
            check(path)
        except BrowserError as err:
            check(path)
            raise BadResponseException(f'Could not open the list dialog for {path}.') from err
    stable = stalled = 0
    grid_batch = scroll if isinstance(scroll, _GridBatch) else None
    step_budget = grid_batch.step_budget(continuing) if grid_batch is not None else _GRID_SCROLL_STEPS
    for step in range(step_budget):
        check(path)
        before = len(view.links)
        if relation and not scope.is_visible():
            raise BadResponseException('List dialog closed before the collection was read.')
        selector = 'main a[href], [role=main] a[href], header a[href]'
        links = scope.locator('a[href]') if scope is not None else page.locator(selector)
        for url in links.evaluate_all('(els) => els.map(e => e.href)'):
            parsed = urlsplit(url)
            if (parsed.scheme, parsed.netloc) == (site.scheme, site.netloc):
                view.links[parsed.path] = None
        stalled = stalled + 1 if len(view.links) == before else 0
        if callable(scroll) and scroll(view, step == step_budget - 1 or stalled >= _GRID_SCROLL_STEPS):
            view.paused = True
            break
        if not scroll:
            break
        if scope is not None:
            bottom = _scroll_panel_bottom(scope)
        else:
            bottom = page.evaluate('innerHeight + scrollY >= document.documentElement.scrollHeight - 4')
        stable = stable + 1 if bottom and len(view.links) == before else 0
        if stable >= 3:
            if grid_batch is not None:
                grid_batch.check_end(view, path, continuing)
            break
        if stalled >= _GRID_SCROLL_STEPS:
            raise BadResponseException(f'Browser grid did not advance on {path}; listing incomplete.')
        if not relation:
            page.mouse.wheel(0, page.evaluate('Math.max(1, Math.round(innerHeight * 0.85))'))
        page.wait_for_timeout(700)
    else:
        raise BadResponseException('Browser grid did not settle; refusing to report a complete listing.')
    if grid_batch is not None and not grid_batch.seen and not view.post_links(grid_batch.username, grid_batch.reels):
        route = re.fullmatch(rf'/{NAME}/(tagged/)?', path)
        if route:
            label = 'No Photos' if route[1] else 'No posts yet'
            heading = page.locator('main, [role=main]').get_by_role('heading', name=label, exact=True, level=1)
            if heading.filter(visible=True).count():
                view.empty_marker = label
    if re.fullmatch(rf'/{NAME}/', path):
        view.reels_tab = _profile_reels_tab(page, path)
        alt = re.compile(rf"^{re.escape(path.strip('/'))}['’]s profile picture$", re.I)
        avatar = page.locator('header').get_by_alt_text(alt)
        if avatar.count():
            view.avatar = avatar.first.evaluate('img => img.currentSrc || img.src')
    check(path)
    return view


def profile_data(context, username):
    name = segment(username.lower(), NAME)
    candidates = []

    def select(node):
        if context.collect_grid_media and grid_media_record(node) and owner(node) == name:
            candidates.append(node)
        return str(node.get('username', '')).lower() == name and identifier(node).isdigit()

    view = context.browser_page(f'/{name}/', select)
    if not view.records:
        raise PageIdentityUnavailable(f'The profile page did not identify {name}.')
    ids = {identifier(n) for n in view.records if n.get('pk')} or {identifier(n) for n in view.records}
    if len(ids) != 1:
        raise BadResponseException(f'Ambiguous profile ID for {name}.')
    uid = ids.pop()
    data = {'id': uid, 'username': name}
    for node in view.records:
        if identifier(node) != uid:
            continue
        if node.get('has_blocked_viewer'):
            raise AbortDownloadException('This profile is not accessible to the current session.')
        if isinstance(node.get('has_clips'), bool):
            data['has_clips'] = data.get('has_clips', False) or node['has_clips']
        if isinstance(friendship := node.get('friendship_status'), dict):
            data.setdefault('friendship_status', {}).update(friendship)
        for k in ('full_name', 'biography', 'is_private', 'media_count', 'all_media_count',
                  'profile_pic_url', 'profile_pic_url_hd', 'hd_profile_pic_url_info', 'follower_count',
                  'following_count', 'is_verified', 'external_url', 'is_business_account', 'is_business',
                  'business_category_name', 'category', 'has_blocked_viewer', 'followed_by_viewer', 'follows_viewer',
                  'blocked_by_viewer', 'has_requested_viewer', 'requested_by_viewer'):
            if node.get(k) is not None:
                data[k] = node[k]
        for k in ('edge_felix_video_timeline', 'edge_owner_to_timeline_media', 'edge_followed_by', 'edge_follow'):
            edge = node.get(k)
            if isinstance(edge, dict) and isinstance(edge.get('count'), int):
                data[k] = {'count': edge['count']}
    if view.avatar and not data.get('profile_pic_url_hd'):
        data['profile_pic_url_hd'] = view.avatar
    visible = view.post_links(name)
    view.records = [node for node in candidates if (node.get('code') or node.get('shortcode')) in visible]
    context.remember_profile_grid(name, int(uid), view)
    return data, list(view.links), view.reels_tab


def archived_post_owner(context, code, profile_id, media_id):
    def matches_post(node):
        short = node.get('code') or node.get('shortcode')
        canonical = (len(code) > 11 and isinstance(short, str) and 0 < len(short) <= 11 and code.startswith(short)
                     and media_id.isdecimal() and identifier(node) == media_id)
        return (short == code or canonical) and bool(owner(node))

    view = context.browser_page(f'/p/{segment(code, CODE)}/', matches_post)
    names = set()
    for node in view.records:
        user = node.get('user') or node['owner']
        if user.get('has_blocked_viewer'):
            raise AbortDownloadException('This profile is not accessible to the current session.')
        uid = user.get('pk') or user.get('id')
        if uid is None:
            continue
        if str(uid) != str(profile_id):
            raise BadResponseException(f'Author ID on post {code} conflicts with stored ID {profile_id}.')
        names.add(owner(node))
    if not names:
        return None
    if len(names) != 1 or not re.fullmatch(NAME, name := names.pop()):
        raise BadResponseException(f'Ambiguous author on post {code}.')
    return name


def grid_media_record(node):
    return isinstance(node.get('code') or node.get('shortcode'), str) and bool(owner(node))


def grid_post(context, view, row, username):
    if not context.use_grid_media or view is None:
        return None
    code = row['code']
    records = [n for n in view.records if (n.get('code') or n.get('shortcode')) == code
               and (username is None or owner(n) == username)]
    identities = {(identifier(n), owner(n), identifier(n.get('user') or n.get('owner') or {})) for n in records}
    if len(identities) != 1 or not all(identities.pop()):
        return None
    if context.grid_needs_caption:
        records = [n for n in records if 'caption' in n or 'edge_media_to_caption' in n]
    try:
        result = _post_from_records(records, code, username)
    except (BadResponseException, KeyError, IndexError, TypeError, ValueError):
        return None
    if result['__typename'] == 'GraphSidecar':
        count = len(result['edge_sidecar_to_children']['edges'])
        if count not in _carousel_sizes(records):
            return None
    return result


def _carousel_sizes(records):
    return [size for n in records
            for size in (n.get('carousel_media_count'), (n.get('edge_sidecar_to_children') or {}).get('count'))
            if isinstance(size, int)]


def _coauthor(node, username, *fields):
    return any(isinstance(user, dict) and str(user.get('username', '')).lower() == username and identifier(user).isdigit()
               for field in fields if isinstance(users := node.get(field), list) for user in users)


def post_data(context, path, code, username=None, *, profile_reel=False):
    view = context.browser_page(path, lambda n: (n.get('code') or n.get('shortcode')) == code and bool(owner(n)))
    canonical = re.fullmatch(rf'/({NAME})/reel/{re.escape(code)}/?', view.page_path) if profile_reel else None
    if canonical and canonical[1].lower() != username:
        source = re.fullmatch(rf'/({NAME})/reel/{re.escape(code)}/?', path)
        if not source or source[1].lower() != username:
            raise BadResponseException(f'Unexpected Reel source for {code}.')
        actual = canonical[1].lower()
        records = [n for n in view.records if owner(n) == actual]
        identities = {(identifier(n), identifier(n.get('user') or n.get('owner') or {})) for n in records
                      if n.get('media_type') in (1, 2, 8) or n.get('taken_at_timestamp')}
        coauthor_fields = ('coauthor_producers', 'invited_coauthor_producers')
        confirmed = [n for n in records if _coauthor(n, username, *coauthor_fields)]
        if len(identities) == 1:
            media_id, owner_id = next(iter(identities))
            if media_id.isdigit() and owner_id.isdigit():
                verified = [n for n in confirmed if identifier(n) == media_id and
                            identifier(n.get('user') or n.get('owner') or {}) == owner_id]
                if verified:
                    return _post_from_records(verified, code, actual)
        raise BadResponseException(f'Cannot confirm {username} as a coauthor of Reel {code} by {actual}.')
    records = view.records
    if username and not any(owner(n) == username for n in records):
        records = [n for n in records if _coauthor(n, username, 'coauthor_producers')]
        return _post_from_records(records, code, None)
    return _post_from_records(records, code, username)


def usable_post_url(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        url = urlsplit(value)
        return url.hostname != 'static.cdninstagram.com' or url.path != '/rsrc.php/null.jpg'
    except ValueError:
        return False


def first_post_url(versions):
    return next((url for item in versions if isinstance(item, dict) and usable_post_url(url := item.get('url'))),
                None)


def _post_from_records(records, code, username):
    from .structures import Post
    if not username and len({owner(n) for n in records}) > 1:
        raise BadResponseException(f'Ambiguous owner on the page for {code}.')
    choices = []
    missing_slides = set()
    for n in records:
        if username and owner(n) != username:
            continue
        if n.get('media_type') in (1, 2, 8):
            try:
                data = Post._normalize_post_data(n)
            except (KeyError, TypeError):
                continue
        elif str(n.get('__typename')).removeprefix('XDT') in Post.supported_graphql_types():
            data = dict(n, __typename=n['__typename'].removeprefix('XDT'))
        else:
            continue
        children = (data.get('edge_sidecar_to_children') or {}).get('edges', [])
        media = [edge['node'] for edge in children] if data['__typename'] == 'GraphSidecar' else [data]
        taken = data.get('taken_at_timestamp') or data.get('date')
        if not (identifier(data).isdigit() and isinstance(taken, (int, float)) and media):
            continue
        missing = {i for i, item in enumerate(media, 1) if not usable_post_url(item.get('display_url')) or
                   (item.get('is_video') and not usable_post_url(item.get('video_url')))}
        if not missing:
            choices.append((len(media), data))
        elif data['__typename'] == 'GraphSidecar':
            missing_slides.update(missing)
    if not choices:
        if missing_slides:
            slides = ', '.join(map(str, sorted(missing_slides)))
            raise BadResponseException(f'Incomplete carousel on the page for {code} (unavailable slides: {slides}).')
        raise BadResponseException(f'No complete direct media on the page for {code}.')
    count, result = max(choices, key=lambda pair: pair[0])
    declared = _carousel_sizes(n for n in records if not username or owner(n) == username)
    if declared and max(declared) > count:
        raise BadResponseException(f'Incomplete carousel on the page for {code} ({count}/{max(declared)} slides).')
    return result


def comment_threads(context, code, mediaid):
    uid = str(mediaid)

    def is_post(n):
        return (n.get('code') or n.get('shortcode')) == code and identifier(n) in ('', uid)

    def relevant(n):
        return is_post(n) or ('text' in n and (str(n.get('media_id')) == uid or
                                               ('media_id' not in n and n.get('parent_comment_id'))))

    view = context.browser_page(f'/p/{segment(code, CODE)}/', relevant)
    roots, replies = {}, {}

    def collect(n, parent=None):
        if not isinstance(n, dict) or str(n.get('media_id', uid)) != uid:
            return
        key = identifier(n)
        user = n.get('user') or n.get('owner') or {}
        at = n.get('created_at', n.get('created_at_utc'))
        if not (key.isdigit() and isinstance(user, dict) and identifier(user).isdigit() and user.get('username') and
                isinstance(at, (int, float)) and isinstance(n.get('text'), str)):
            return
        declared = n.get('parent_comment_id')
        if declared and parent and str(declared) != parent:
            return
        parent = str(declared) if declared else parent
        likes = n.get('comment_like_count', (n.get('edge_liked_by') or {}).get('count', 0))
        node = dict(id=int(key), owner=dict(user, id=identifier(user)), created_at=at, text=n['text'],
                    edge_liked_by={'count': likes})
        if n.get('user') and user.get('pk'):
            node['iphone_struct'] = n
        if parent:
            replies.setdefault(parent, {})[key] = node
        else:
            roots[key] = node
            for field_name in ('preview_child_comments', 'child_comments'):
                for child in n.get(field_name) or []:
                    collect(child, key)
            for edge in (n.get('edge_threaded_comments') or {}).get('edges', []):
                collect(edge.get('node'), key)

    for record in view.records:
        if is_post(record):
            if isinstance(record.get('comments'), list):
                for comment in record['comments']:
                    collect(comment)
            for field_name in ('edge_media_to_comment', 'edge_media_to_parent_comment'):
                for edge in (record.get(field_name) or {}).get('edges', []):
                    collect(edge.get('node'))
        else:
            collect(record)
    for parent, children in replies.items():
        if parent in roots:
            for key in children:
                roots.pop(key, None)
    for key, node in roots.items():
        yield node, replies.get(key, {}).values()


def snapshot_iterator(context, path, rows, wrap, newest=None):
    from .nodeiterator import NodeIterator
    data = {'edges': [{'node': row} for row in rows], 'page_info': {'has_next_page': False}}
    return NodeIterator(context, None, lambda d: d, wrap, {'browser_path': path, 'version': 1},
                        first_data=data, is_first=newest)


def grid(context, path, username=None, reels=False, panel=None, seed_view=None, profile_id=None):
    from .structures import Post
    from .nodeiterator import NodeIterator

    token = object()
    check_session = context.browser_session_guard()
    current_view = None
    current_links = {}

    def release():
        nonlocal current_view, seed_view
        current_view = seed_view = None
        current_links.clear()
        context.release_collection(token)

    route = re.fullmatch(rf'/({NAME})/(tagged/)?', path) if profile_id is not None else None

    def profile_record(node):
        return (route and node.get('username', '') == route[1] and identifier(node) == str(profile_id))

    def select(node):
        return profile_record(node) or (context.use_grid_media and grid_media_record(node))

    def batch(observed):
        nonlocal current_view, current_links, seed_view
        check_session()
        seen = set(observed)
        pause = _GridBatch(username, reels, observed, context.log)
        seeded = not observed and seed_view is not None and bool(seed_view.post_links(username, reels))
        current_view = seed_view if seeded else context.browser_page(
            path, select=select if route else grid_media_record if context.use_grid_media else None, scroll=pause, panel=panel,
            collection=token)
        seed_view = None
        current_links = current_view.post_links(username, reels)
        rows = [{'node': {'code': code, 'path': link}} for code, link in current_links.items() if code not in seen]
        if reels and current_view.reels_tab is False and current_view.page_path == f'/{username}/':
            context.log(f'{username}: no Reels tab on the visible profile; skipping Reels.')
        elif not rows and not seen:
            counts = set()
            for node in current_view.records:
                if profile_record(node):
                    edge = 'edge_user_to_photos_of_you' if route[2] else 'edge_owner_to_timeline_media'
                    count = node[edge].get('count') if isinstance(node.get(edge), dict) else None
                    for value in (count, None if route[2] else node.get('media_count')):
                        if type(value) is int and value >= 0:
                            counts.add(value)
            if any(counts):
                raise BadResponseException(f'Incomplete grid {path}: profile reports count(s) {sorted(counts)}, '
                                           'but no matching post links were read.')
            if counts != {0} and not (route and current_view.empty_marker):
                raise BadResponseException(f'Incomplete grid {path}: read 0 matching links; '
                                           'no confirmed empty state. Recheck this collection.')
            evidence = ['collection count = 0'] if counts else []
            if current_view.empty_marker:
                evidence.append(f'page heading "{current_view.empty_marker}"')
            section = 'Tagged' if route[2] else 'Posts'
            context.log(f'{section} empty on {path}: {"; ".join(evidence)}.')
        return {'edges': rows, 'page_info': {'has_next_page': seeded or current_view.paused,
                                             'observed_codes': observed + [r['node']['code'] for r in rows]}}

    def wrap(row):
        check_session()
        view = current_view if current_links.get(row['code']) == row['path'] else None

        def load():
            check_session()
            if reels and username and path.rstrip('/') == f'/{username}/reels':
                return post_data(context, row['path'], row['code'], username, profile_reel=True)
            return post_data(context, row['path'], row['code'], username)

        if context.archived_post_date is not None:
            stamp = context.archived_post_date(row['code'])
            if stamp is not None:
                return Post(context, {'shortcode': row['code'], 'date': stamp}, load_node=load)
        node = grid_post(context, view, row, username)
        return Post(context, load() if node is None else node)
    return NodeIterator(context, None, lambda d: d, wrap, {'browser_path': path + '#grid:' + (panel or ''),
                                                           'version': 1}, load_page=batch, release=release,
                        is_first=lambda post, first: first is None or post.date_local > first.date_local)


def people(context, path, panel=None):
    from .structures import Profile
    view = context.browser_page(path, scroll=True, panel=panel)
    rows = [{'username': m[1]} for link in view.links if (m := re.fullmatch(rf'/({NAME})/', link))
            and m[1] not in ('explore', 'accounts', 'reels', 'direct', 'stories')]
    return snapshot_iterator(context, path + '#people:' + (panel or ''), rows,
                             lambda r: Profile.from_username(context, r['username']))


def _relation_view(context, username, userid, relation, *, hashtags=False):
    name = segment(username.lower(), NAME)
    path = f'/{name}/'
    panel = _ProfileRelationPanel(name, userid, relation, hashtags)
    return path, panel, context.browser_page(path, panel.observe, scroll=True, panel=panel)


def _relation_profiles(context, username, userid, relation):
    from .structures import Profile
    path, panel, view = _relation_view(context, username, userid, relation)
    names = dict.fromkeys(name for link in view.links if (name := _profile_link(link)))
    if panel.blocked.intersection(names):
        raise AbortDownloadException(f'A profile in the {relation} dialog is not accessible to the current session.')
    owners = {}
    for name in names:
        for uid in panel.ids.get(name, ()):
            owners.setdefault(uid, set()).add(name)
    rows = []
    for name in names:
        row = {'username': name}
        ids = panel.ids.get(name, set())
        if len(ids) == 1 and len(owners[uid := next(iter(ids))]) == 1:
            row['id'] = uid
            full_names = panel.full_names.get((name, uid))
            if full_names and len(full_names) == 1:
                row['full_name'] = next(iter(full_names))
        rows.append(row)
    return snapshot_iterator(context, f'{path}#{relation}', rows, lambda r: Profile._from_relation_row(context, r)
                             if 'id' in r else Profile.from_username(context, r['username']))


def followees(context, username, userid=None):
    return _relation_profiles(context, username, userid, 'following')


def followers(context, username, userid=None):
    return _relation_profiles(context, username, userid, 'followers')


def followed_hashtags(context, username, userid):
    from .structures import Hashtag
    path, _, view = _relation_view(context, username, userid, 'following', hashtags=True)
    tags = dict.fromkeys(link.strip('/').split('/')[-1] for link in view.links)
    return snapshot_iterator(context, path + '#hashtags', [{'name': tag} for tag in tags],
                             lambda n: Hashtag(context, n))


_TRAY = 'xdt_api__v1__feed__reels_tray'


def story_tray(context):
    view = context.browser_page('/', lambda n: _TRAY in n, panel='story_tray')
    if view.story_targets is None:
        raise BadResponseException('Incomplete home story scan: no verified tray data or story controls.')
    return view.story_targets


def _tray_users(records):
    result = None
    for record in records:
        envelope = record[_TRAY]
        if not isinstance(envelope, dict) or not isinstance(envelope.get('tray'), list):
            raise BadResponseException('Unrecognized home story tray data.')
        if any(envelope.get(k) for k in ('more_available', 'has_more', 'next_max_id')):
            raise BadResponseException('The home story tray is incomplete.')
        users, names = {}, {}
        for row in envelope['tray']:
            user = row.get('user') if isinstance(row, dict) else None
            if (not isinstance(user, dict) or row.get('reel_type') != 'user_reel' or
                    row.get('is_suggested') or row.get('is_recommended')):
                raise BadResponseException('Unrecognized entry in the home story tray.')
            name = user.get('username')
            uid = str(row.get('id'))
            ids = {str(user[k]) for k in ('pk', 'id') if user.get(k) is not None}
            if user.get('has_blocked_viewer'):
                raise AbortDownloadException('A home story tray profile is not accessible to the current session.')
            if (not isinstance(name, str) or not re.fullmatch(NAME, name) or not re.fullmatch('[1-9][0-9]*', uid)
                    or ids != {uid}):
                raise BadResponseException('Unverified identity in the home story tray.')
            name = name.lower()
            if users.setdefault(name, uid) != uid or names.setdefault(uid, name) != name:
                raise BadResponseException('Conflicting identities in the home story tray.')
        if result is not None and users != result:
            raise BadResponseException('Conflicting home story tray snapshots.')
        result = users
    return result


def _read_story_tray(page, records):
    users = _tray_users(records)
    controls = page.locator('main, [role=main], header').evaluate_all('''roots => {
        const named = '[aria-label="Stories" i]', row = ':is(ul,ol,[role=list]) > :is(li,[role=listitem])';
        const link = 'a[href*="/stories/"]', button = ':is(button,[role=button])[aria-label*="story" i]';
        const selector = [`${named} ${link}`, `${named} ${button}`, `${row} ${link}`, `${row} > ${button}`,
            `:scope > ${link}`].join(',');
        const found = new Set(roots.flatMap(root => [...root.querySelectorAll(selector)]));
        const groups = new Map();
        return [...found].filter(e => e.checkVisibility({visibilityProperty: true}) && e.getClientRects().length &&
            !e.closest('article,aside,nav,[role=article],[role=complementary],[role=dialog],[inert]') &&
            !e.closest(':is(ul,ol,section,[role=list],[role=region],[role=group])[aria-label]:not(' + named + ')') &&
            (!e.matches('a') || e.origin === location.origin)).map(e => {
                const group = e.closest(named + ',ul,ol,[role=list]') || e;
                if (!groups.has(group)) groups.set(group, groups.size);
                return [e.pathname || '', e.ariaLabel || '', e.innerText.trim(), !!e.closest(named), groups.get(group),
                    roots.includes(e.parentElement)];
            });
    }''')
    groups = {}
    for path, label, text, named, group, direct in controls:
        route = re.fullmatch(rf'/stories/({NAME})/?', path)
        if path and (not route or route[1].lower() == 'highlights'):
            continue
        by = re.fullmatch(rf'Story by ({NAME})(?:, (?:not seen|seen))?', label, re.I | re.ASCII)
        name = (route or by)[1].lower() if route or by else None
        labelled = label.lower().startswith('story by ')
        coherent = (not labelled or (by is not None and by[1].lower() == name)) and (
            bool(path) or not text or text.lower() == name)
        evidence = named or (users is not None and name in users) or (text.lower() == name and (labelled or direct))
        groups.setdefault(group, []).append((name if coherent else None, evidence))
    found = {}
    for rows in groups.values():
        if any(evidence for _, evidence in rows):
            for name, evidence in rows:
                if name is None or not evidence or (users is not None and name not in users):
                    raise BadResponseException('Unverified story control in the home story tray.')
                found[name] = None
    if users is not None and (found or not users):
        return users
    return found or None


def story_group(context, profile, highlight=None):
    name = segment(profile.username, NAME)
    path = f'/stories/highlights/{segment(highlight, "[0-9]+")}/' if highlight else f'/stories/{name}/'
    group_id = 'highlight:' + highlight if highlight else str(profile.userid)
    def collection(n):
        return (str(n.get('id') or n.get('pk')) == group_id and owner(n) == name and isinstance(n.get('items'), list))

    def status(n):
        return (not highlight and n.get('username') == name and identifier(n) == group_id and
                ('latest_reel_media' in n or 'has_active_story' in n))

    records = []

    def observe(n):
        if status(n):
            records.append(n)
        return collection(n)

    reason = 'viewer returned no matching collection'
    try:
        view = context.browser_page(path, observe, viewer=True)
    except _StoryRedirect as err:
        view, reason = err.view, str(err)
    groups = [n for n in view.records if collection(n)]
    if not groups:
        if highlight:
            raise PageIdentityUnavailable(f'Incomplete highlight {path}: {reason}.')
        if not records:
            try:
                records = context.browser_page(f'/{name}/', status).records
            except PageIdentityUnavailable as err:
                raise PageIdentityUnavailable(f'Incomplete story scan for {name}: {reason}; profile check: {err}') from err
        signals = set()
        for record in records:
            if record.get('has_blocked_viewer'):
                raise AbortDownloadException('This profile is not accessible to the current session.')
            if isinstance(value := record.get('has_active_story'), bool):
                signals.add(value)
            if type(value := record.get('latest_reel_media')) is int and value >= 0:
                signals.add(value > 0)
        if signals == {False}:
            context.log(f'No active story for {name}: matching profile reports no active reel.')
            return None
        evidence = ('conflicting profile story indicators' if len(signals) > 1 else
                    'profile reports an active reel' if signals else 'no activity indicator for the matching profile')
        raise PageIdentityUnavailable(f'Incomplete story scan for {name}: {reason}; {evidence}. Recheck Stories.')
    group = max(groups, key=lambda n: len(n['items'])).copy()
    if not group['items'] and not highlight:
        context.log(f'No active story for {name}: matching viewer collection contains 0 items.')
    items = []
    for item in group['items']:
        if owner(item) not in ('', name) or not identifier(item).isdigit():
            raise BadResponseException('Unidentified story item in viewer.')
        n = dict(item, id=identifier(item))
        n['taken_at_timestamp'] = n.get('taken_at_timestamp') or n.get('taken_at')
        if 'expiring_at' in n:
            n.setdefault('expiring_at_timestamp', n['expiring_at'])
        n['is_video'] = (n.get('is_video') is True or n.get('media_type') == 2 or
                         n.get('__typename') in ('GraphStoryVideo', 'StoryVideo'))
        n['__typename'] = 'GraphStoryVideo' if n['is_video'] else 'GraphStoryImage'
        images = (n.get('image_versions2') or {}).get('candidates')
        for key, versions, direct in [('display_resources', images, 'display_url'),
                                      ('video_resources', n.get('video_versions'), 'video_url')]:
            url = n.get(direct) or next((v['url'] for v in versions or [] if v.get('url')), None)
            if not n.get(key) and url:
                n[key] = [{'src': url}]
        if (not n['taken_at_timestamp'] or not n.get('display_resources') or
                (n['is_video'] and not n.get('video_resources'))):
            raise BadResponseException('Story viewer did not supply the complete media.')
        items.append(n)
    group.update(items=items, user={'id': str(profile.userid), 'username': name})
    if highlight:
        cover = group.get('cover_media') or {}
        url = next((v.get('url') for k in ('full_image_version', 'cropped_image_version')
                    if isinstance(v := cover.get(k), dict) and v.get('url')), cover.get('thumbnail_src'))
        group.update(id=highlight, owner=group['user'], title=group.get('title') or highlight,
                     cover_media={'thumbnail_src': url})
    return group
