"""Read models from ordinary browser navigations. The site owns its network protocol."""

import json
import re
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from typing import Optional
from urllib.parse import quote, urlsplit

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout

from .exceptions import AbortDownloadException, BadResponseException, InvalidArgumentException

SITE = 'https://www.instagram.com'
NAME = r'[A-Za-z0-9_][A-Za-z0-9._]{0,29}'
CODE = r'[A-Za-z0-9_-]+'


class PageIdentityUnavailable(BadResponseException):
    pass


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

    def post_links(self, username=None, reels=False):
        result = {}
        for path in self.links:
            match = re.fullmatch(rf'/(?:({NAME})/)?(p|reel)/({CODE})/?', path)
            if not match or (reels and match[2] != 'reel'):
                continue
            if not username or not match[1] or match[1].lower() == username:
                result[match[3]] = path
        return result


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
class _FollowingPanel:
    username: str
    expected_id: Optional[int]
    hashtags: bool = False
    clicked: bool = False
    ids: dict = field(default_factory=dict)
    blocked: set = field(default_factory=set)

    def observe(self, node):
        name = node.get('username')
        if not isinstance(name, str) or not re.fullmatch(NAME, name):
            return False
        name = name.lower()
        if name != self.username and (not self.clicked or self.hashtags):
            return False
        if node.get('has_blocked_viewer'):
            self.blocked.add(name)
        for key in ('pk', 'id'):
            uid = str(node.get(key))
            if re.fullmatch('[1-9][0-9]*', uid):
                self.ids.setdefault(name, set()).add(uid)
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
            dialog_path = path + 'following/'
            actual = urlsplit(page.url).path.rstrip('/')
            check(dialog_path if self.clicked and actual == dialog_path.rstrip('/') else path)

        wait = min(timeout, 10000)
        deadline = time.monotonic() + min(2.5, wait / 1000)
        while self.username not in self.ids and time.monotonic() < deadline:
            check_path()
            page.wait_for_timeout(100)
        self.check_owner()
        main = page.get_by_role('main')
        label = re.compile(r'^[\d,.]+(?:[KMB])?\s+following$', re.I)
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
            raise BadResponseException(f'Could not open the following dialog for {self.username}.') from err

        subject = r"(?:you|[\w.]+) (?:aren['’]t|isn['’]t) following "
        empty_text = (rf"^(?:no hashtags(?: followed)?|{subject}any hashtags|"
                      r"[\w.]+ (?:don['’]t|doesn['’]t) follow any hashtags)(?: yet)?[.!]?$" if self.hashtags else
                      rf'^(?:no following|no accounts followed|not following anyone|{subject}anyone)(?: yet)?[.!]?$')
        empty = dialog.get_by_text(re.compile(empty_text, re.I))
        deadline = time.monotonic() + wait / 1000
        stable = 0
        for _ in range(150):
            check_path()
            self.check_owner()
            if not dialog.is_visible():
                raise BadResponseException('Following dialog closed before the collection was read.')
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
                    raise BadResponseException('Following dialog has no identifiable rows or confirmed empty state.')
                page.wait_for_timeout(150)
                continue
            bottom = _scroll_panel_bottom(dialog)
            stable = stable + 1 if bottom and len(view.links) == before else 0
            if stable >= 3:
                check_path()
                self.check_owner()
                return view
            page.wait_for_timeout(700)
        raise BadResponseException('Following dialog did not settle; refusing to report a complete listing.')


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


@contextmanager
def _observe_view(page, path, select, viewer, fatal_codes):
    view = View()
    blocked = False
    site = urlsplit(SITE)
    hosts = {site.netloc, 'i.instagram.com'} if site.netloc == 'www.instagram.com' else {site.netloc}

    def accept(data):
        nonlocal blocked
        restricted = ('login_required', 'feedback_required', 'checkpoint_required', 'challenge_required')
        for node in objects(data):
            if node.get('message') in restricted:
                blocked = True
                return
            if select and select(node):
                view.records.append(node)

    def observe(response):
        nonlocal blocked
        url = urlsplit(response.url)
        if url.scheme != site.scheme or url.netloc not in hosts:
            return
        if response.status in (401, 403, 429) or response.status in fatal_codes:
            blocked = True
        mime = response.headers.get('content-type', '').partition(';')[0].strip().lower()
        json_mime = mime == 'application/json' or mime.endswith('+json')
        js_data = (response.request.resource_type in ('xhr', 'fetch') and
                   mime in ('text/javascript', 'application/javascript', 'application/x-javascript'))
        if json_mime or js_data:
            try:
                body = response.body().lstrip().removeprefix(b'for (;;);')
                accept(json.loads(body))
            except (ValueError, BrowserError):
                pass

    def check(expected_path=path):
        location = urlsplit(page.url)
        if (blocked or (location.scheme, location.netloc) != (site.scheme, site.netloc) or
                location.path.startswith(('/accounts/login', '/challenge', '/checkpoint', '/accounts/suspended'))):
            raise AbortDownloadException('Login, verification, or access restriction on browser page; stopping.')
        actual = location.path.rstrip('/')
        expected = urlsplit(expected_path).path.rstrip('/')
        story_slide = viewer and re.fullmatch(re.escape(expected) + r'/\d+', actual)
        canonical_post = (re.fullmatch(rf'/(?:{NAME}/)?(?:p|reel)/{CODE}', expected) and
                          re.fullmatch(rf'/(?:{NAME}/)?(?:p|reel)/' + re.escape(expected.split('/')[-1]), actual))
        if actual != expected and not story_slide and not canonical_post:
            if (viewer and re.fullmatch(rf'/stories/{NAME}', expected) and
                    actual in ('', '/' + expected.rsplit('/', 1)[-1])):
                raise PageIdentityUnavailable(f'Browser left {expected}/; story availability unknown.')
            raise BadResponseException(f'Browser did not display {expected}/; collection unavailable.')

    page.on('response', observe)
    try:
        yield view, accept, check
    finally:
        page.remove_listener('response', observe)


def read_view(page, path, select, scroll, viewer, timeout, fatal_codes, panel, collection=None):
    with ExitStack() as visit:
        continuing = collection is not None and collection.observation is not None
        if continuing:
            observation = collection.observation
        else:
            lifetime = visit if collection is None else collection
            observation = lifetime.enter_context(_observe_view(page, path, select, viewer, fatal_codes))
            if collection is not None:
                collection.observation = observation
        view = _read_document(page, path, select, scroll, viewer, timeout, panel, *observation,
                              collection=collection, continuing=continuing)
        if collection is None:
            return view
        snapshot = replace(view)
        view.records, view.links, view.paused = [], {}, False
        return snapshot


def _read_document(page, path, select, scroll, viewer, timeout, panel, view, accept, check, *,
                   collection=None, continuing=False):
    site = urlsplit(SITE)
    if not continuing:
        if re.fullmatch(rf'/{NAME}/following/?', urlsplit(path).path, re.I):
            raise InvalidArgumentException('Open the following counter on the profile, not the following URL.')
        try:
            response = page.goto(SITE + path, wait_until='domcontentloaded', timeout=timeout)
        except BrowserError as err:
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
    profile_relation = re.fullmatch(rf'/({NAME})/followers/', path)
    profile_path = f'/{profile_relation[1]}/' if profile_relation else None
    on_profile = profile_path and urlsplit(page.url).path.rstrip('/') == profile_path.rstrip('/')
    display_path = profile_path if on_profile else path
    check(display_path)
    if not continuing:
        if response and response.status in (404, 410):
            raise PageIdentityUnavailable(f'Browser page unavailable (HTTP {response.status}).')
        if not response or not response.ok:
            raise BadResponseException('Browser page unavailable')
    if isinstance(panel, _FollowingPanel):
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
    relation = path.rstrip('/').endswith(('/followers', '/liked_by'))
    if relation and scope is None:
        dialog = page.get_by_role('dialog').first
        wait = min(timeout, 5000)
        try:
            if not on_profile:
                try:
                    dialog.wait_for(timeout=wait)
                except BrowserTimeout:
                    check()
                    if not profile_path:
                        raise
                    profile_response = page.goto(SITE + profile_path, wait_until='domcontentloaded', timeout=timeout)
                    display_path = profile_path
                    check(display_path)
                    if not profile_response or not profile_response.ok:
                        raise BadResponseException('Profile page unavailable.')
            if display_path == profile_path:
                link = page.locator(f'a[href="{path}"], a[href="{path.rstrip("/")}"]')
                label = re.compile(r'^[\d,.]+(?:[KM])?\s+followers$', re.I)
                counter = page.get_by_role('main').get_by_role('link', name=label)
                link.or_(counter).first.click(timeout=min(timeout, 15000))
                dialog.wait_for(timeout=wait)
                if urlsplit(page.url).path.rstrip('/') == path.rstrip('/'):
                    display_path = path
            check(display_path)
        except BrowserError as err:
            check(path if urlsplit(page.url).path.rstrip('/') == path.rstrip('/') else display_path)
            raise BadResponseException(f'Could not open the list dialog for {path}.') from err
        scope = dialog
    stable = 0
    for step in range(150):
        check(display_path)
        before = len(view.links)
        if relation and not scope.is_visible():
            raise BadResponseException('List dialog closed before the collection was read.')
        selector = 'main a[href], [role=main] a[href], header a[href]'
        links = scope.locator('a[href]') if scope is not None else page.locator(selector)
        for url in links.evaluate_all('(els) => els.map(e => e.href)'):
            parsed = urlsplit(url)
            if (parsed.scheme, parsed.netloc) == (site.scheme, site.netloc):
                view.links[parsed.path] = None
        if callable(scroll) and scroll(view, step == 149):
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
            break
        if not relation:
            page.mouse.wheel(0, page.evaluate('Math.max(1, Math.round(innerHeight * 0.85))'))
        page.wait_for_timeout(700)
    else:
        raise BadResponseException('Browser grid did not settle; refusing to report a complete listing.')
    if re.fullmatch(rf'/{NAME}/', path):
        tablists = page.get_by_role('tablist').evaluate_all('''lists => lists
            .filter(l => l.getClientRects().length && !l.closest('[aria-busy=true]'))
            .map(l => [...l.querySelectorAll('a[href]')].filter(a => a.getClientRects().length &&
                a.origin === location.origin).map(a => a.pathname.replace(/\\/+$/, '').toLowerCase()))''')
        base = path.rstrip('/').lower()
        siblings = {base + suffix for suffix in ('/reels', '/tagged', '/reposts')}
        states = {base + '/reels' in links for links in tablists if base in links and siblings.intersection(links)}
        if len(states) == 1:
            view.reels_tab = states.pop()
        alt = re.compile(rf"^{re.escape(path.strip('/'))}['’]s profile picture$", re.I)
        avatar = page.locator('header').get_by_alt_text(alt)
        if avatar.count():
            view.avatar = avatar.first.evaluate('img => img.currentSrc || img.src')
    check(display_path)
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
        if not any(n.get('carousel_media_count') == count for n in records):
            return None
    return result


def post_data(context, path, code, username=None):
    view = context.browser_page(path, lambda n: (n.get('code') or n.get('shortcode')) == code and bool(owner(n)))
    return _post_from_records(view.records, code, username)


def _post_from_records(records, code, username):
    from .structures import Post
    if not username and len({owner(n) for n in records}) > 1:
        raise BadResponseException(f'Ambiguous owner on the page for {code}.')
    choices = []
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
        if (identifier(data).isdigit() and isinstance(taken, (int, float)) and media and
                all(m.get('display_url') and (not m.get('is_video') or m.get('video_url')) for m in media)):
            choices.append((len(media), data))
    if not choices:
        raise BadResponseException(f'No complete direct media on the page for {code}.')
    count, result = max(choices, key=lambda pair: pair[0])
    declared = [n['carousel_media_count'] for n in records if isinstance(n.get('carousel_media_count'), int)
                and (not username or owner(n) == username)]
    if declared and max(declared) > count:
        raise BadResponseException(f'Incomplete carousel on the page for {code}.')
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


def grid(context, path, username=None, reels=False, panel=None, seed_view=None):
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

    def batch(observed):
        nonlocal current_view, current_links, seed_view
        check_session()
        seen = set(observed)
        size = max(1, min(24, len(seen)))

        def pause(view, at_limit):
            return len(view.post_links(username, reels).keys() - seen) >= (1 if at_limit else size)

        seeded = not observed and seed_view is not None and bool(seed_view.post_links(username, reels))
        current_view = seed_view if seeded else context.browser_page(
            path, select=grid_media_record if context.use_grid_media else None, scroll=pause, panel=panel,
            collection=token)
        seed_view = None
        current_links = current_view.post_links(username, reels)
        rows = [{'node': {'code': code, 'path': link}} for code, link in current_links.items() if code not in seen]
        if not rows and not seen:
            context.log(f'No visible post links on {path}; not proof of an empty collection.')
        return {'edges': rows, 'page_info': {'has_next_page': seeded or current_view.paused,
                                             'observed_codes': observed + [r['node']['code'] for r in rows]}}

    def wrap(row):
        check_session()
        view = current_view if current_links.get(row['code']) == row['path'] else None
        node = grid_post(context, view, row, username)
        if node is None:
            node = post_data(context, row['path'], row['code'], username)
        return Post(context, node)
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


def _following_view(context, username, userid, hashtags=False):
    name = segment(username.lower(), NAME)
    path = f'/{name}/'
    panel = _FollowingPanel(name, userid, hashtags)
    return path, panel, context.browser_page(path, panel.observe, scroll=True, panel=panel)


def followees(context, username, userid=None):
    from .structures import Profile
    path, panel, view = _following_view(context, username, userid)
    names = dict.fromkeys(name for link in view.links if (name := _profile_link(link)))
    if panel.blocked.intersection(names):
        raise AbortDownloadException('A profile in the following dialog is not accessible to the current session.')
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
        rows.append(row)
    return snapshot_iterator(context, path + '#following', rows, lambda r: Profile._from_following_row(context, r)
                             if 'id' in r else Profile.from_username(context, r['username']))


def followed_hashtags(context, username, userid):
    from .structures import Hashtag
    path, _, view = _following_view(context, username, userid, hashtags=True)
    tags = dict.fromkeys(link.strip('/').split('/')[-1] for link in view.links)
    return snapshot_iterator(context, path + '#hashtags', [{'name': tag} for tag in tags],
                             lambda n: Hashtag(context, n))


_TRAY = 'xdt_api__v1__feed__reels_tray'


def story_tray(context):
    view = context.browser_page('/', lambda n: _TRAY in n, panel='story_tray')
    if view.story_targets is None:
        raise BadResponseException('Could not identify the home story tray; story availability unknown.')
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
    view = context.browser_page(path, lambda n: str(n.get('id') or n.get('pk')) == group_id and
                                owner(n) == name and isinstance(n.get('items'), list), viewer=True)
    if not view.records:
        raise PageIdentityUnavailable(f'No matching story collection on {path}; availability unknown.')
    group = max(view.records, key=lambda n: len(n['items'])).copy()
    items = []
    for item in group['items']:
        if owner(item) not in ('', name) or not identifier(item).isdigit():
            raise BadResponseException('Unidentified story item in viewer.')
        n = dict(item, id=identifier(item))
        n['taken_at_timestamp'] = n.get('taken_at_timestamp') or n.get('taken_at')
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
