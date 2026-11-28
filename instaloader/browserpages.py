"""Read models from ordinary browser navigations. The site owns its network protocol."""

import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote, urlsplit

from playwright.sync_api import Error as BrowserError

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

    def post_links(self, username=None, reels=False):
        result = {}
        for path in self.links:
            match = re.fullmatch(rf'/(?:({NAME})/)?(p|reel)/({CODE})/?', path)
            if not match or (reels and match[2] != 'reel'):
                continue
            if not username or not match[1] or match[1].lower() == username:
                result[match[3]] = path
        return result


def panel_links(page, panel):
    """Only read links inside the specific user-facing collection, never recommendations elsewhere."""
    if panel == 'similar':
        region = page.get_by_role('region', name=re.compile(r'^(similar accounts|suggested for you)$', re.I))
        if region.count() == 1:
            return region
    elif panel in ('hashtags', 'top'):
        root = page.get_by_role('dialog') if panel == 'hashtags' else page.get_by_role('main')
        label = r'^hashtags$' if panel == 'hashtags' else r'^top( posts)?$'
        tab = root.get_by_role('tab', name=re.compile(label, re.I))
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


def read_view(page, path, select, scroll, viewer, timeout, fatal_codes, panel):
    view = View()
    blocked = False
    site = urlsplit(SITE)
    hosts = {site.netloc, 'i.instagram.com'} if site.netloc == 'www.instagram.com' else {site.netloc}

    def accept(data):
        nonlocal blocked
        restricted = ('feedback_required', 'checkpoint_required', 'challenge_required')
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

    def check():
        location = urlsplit(page.url)
        if (blocked or (location.scheme, location.netloc) != (site.scheme, site.netloc) or
                location.path.startswith(('/accounts/login', '/challenge', '/checkpoint', '/accounts/suspended'))):
            raise AbortDownloadException('Login, verification, or access restriction on browser page; stopping.')
        actual = location.path.rstrip('/')
        expected = urlsplit(path).path.rstrip('/')
        story_slide = viewer and re.fullmatch(re.escape(expected) + r'/\d+', actual)
        canonical_post = (re.fullmatch(rf'/(?:{NAME}/)?(?:p|reel)/{CODE}', expected) and
                          re.fullmatch(rf'/(?:{NAME}/)?(?:p|reel)/' + re.escape(expected.split('/')[-1]), actual))
        if actual != expected and not story_slide and not canonical_post:
            raise BadResponseException(f'Browser did not display {expected}/; collection unavailable.')

    page.on('response', observe)
    try:
        return _read_document(page, path, select, scroll, viewer, timeout, panel, view, accept, check)
    finally:
        page.remove_listener('response', observe)


def _read_document(page, path, select, scroll, viewer, timeout, panel, view, accept, check):
    site = urlsplit(SITE)
    try:
        response = page.goto(SITE + path, wait_until='domcontentloaded', timeout=timeout)
    except BrowserError as err:
        raise AbortDownloadException('Browser navigation failed; stopping without a retry.') from err
    page.wait_for_timeout(1000)
    check()
    if response and response.status in (404, 410):
        raise PageIdentityUnavailable(f'Browser page unavailable (HTTP {response.status}).')
    if not response or not response.ok:
        raise BadResponseException('Browser page unavailable')
    if viewer:
        button = page.get_by_role('button', name=re.compile(r'^(view|watch) story$', re.I))
        if button.count() and button.first.is_visible():
            button.first.click()
            page.wait_for_timeout(800)
            check()
    if select:
        for raw in page.locator('script[type="application/json"]').all_text_contents():
            try:
                accept(json.loads(raw))
            except ValueError:
                continue
        if not scroll and not view.records:
            deadline = time.monotonic() + min(2.5, timeout / 1000)
            while not view.records and time.monotonic() < deadline:
                check()
                page.wait_for_timeout(100)
    scope = panel_links(page, panel) if panel else None
    stable = 0
    for _ in range(150):
        check()
        before = len(view.links)
        relation = path.rstrip('/').endswith(('/followers', '/following', '/liked_by'))
        if relation and not page.get_by_role('dialog').count():
            raise BadResponseException('No identifiable list dialog on browser page.')
        selector = '[role=dialog] a[href]' if relation else 'main a[href], [role=main] a[href], header a[href]'
        links = scope.locator('a[href]') if scope is not None else page.locator(selector)
        for url in links.evaluate_all('(els) => els.map(e => e.href)'):
            parsed = urlsplit(url)
            if (parsed.scheme, parsed.netloc) == (site.scheme, site.netloc):
                view.links[parsed.path] = None
        if not scroll:
            break
        if relation or scope is not None:
            container = scope if scope is not None else page.get_by_role('dialog').first
            bottom = container.evaluate('''dialog => {
                const box = [dialog, ...dialog.querySelectorAll('*')].find(e =>
                    /auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight);
                if (!box) return true;
                const end = box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
                box.scrollBy(0, Math.max(300, box.clientHeight * 0.85));
                return end;
            }''')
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
    check()
    return view


def profile_data(context, username):
    name = segment(username.lower(), NAME)
    view = context.browser_page(f'/{name}/', lambda n: str(n.get('username', '')).lower() == name
                                and identifier(n).isdigit())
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
        if isinstance(node.get('has_clips'), bool):
            data['has_clips'] = data.get('has_clips', False) or node['has_clips']
        for k in ('full_name', 'biography', 'is_private', 'friendship_status', 'media_count', 'all_media_count',
                  'profile_pic_url', 'profile_pic_url_hd', 'hd_profile_pic_url_info', 'follower_count',
                  'following_count', 'is_verified', 'external_url', 'is_business_account', 'has_blocked_viewer'):
            if node.get(k) is not None:
                data[k] = node[k]
    if data.get('has_blocked_viewer'):
        raise AbortDownloadException('This profile is not accessible to the current session.')
    if view.avatar and not data.get('profile_pic_url_hd'):
        data['profile_pic_url_hd'] = view.avatar
    return data, list(view.links), view.reels_tab


def archived_post_owner(context, code, profile_id):
    view = context.browser_page(f'/p/{segment(code, CODE)}/', lambda n: (n.get('code') or n.get('shortcode')) == code
                                and bool(owner(n)))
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


def post_data(context, path, code, username=None):
    from .structures import Post  # pylint:disable=import-outside-toplevel
    view = context.browser_page(path, lambda n: (n.get('code') or n.get('shortcode')) == code and bool(owner(n)))
    if not username and len({owner(n) for n in view.records}) > 1:
        raise BadResponseException(f'Ambiguous owner on the page for {code}.')
    choices = []
    for n in view.records:
        if username and owner(n) != username:
            continue
        if n.get('media_type') in (1, 2, 8):
            try:
                data = Post._normalize_post_data(n)  # pylint:disable=protected-access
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
    declared = [n['carousel_media_count'] for n in view.records if isinstance(n.get('carousel_media_count'), int)
                and (not username or owner(n) == username)]
    if declared and max(declared) > count:
        raise BadResponseException(f'Incomplete carousel on the page for {code}.')
    return result


def snapshot_iterator(context, path, rows, wrap, newest=None):
    from .nodeiterator import NodeIterator  # pylint:disable=import-outside-toplevel
    data = {'edges': [{'node': row} for row in rows], 'page_info': {'has_next_page': False}}
    return NodeIterator(context, None, lambda d: d, wrap, {'browser_path': path, 'version': 1},
                        first_data=data, is_first=newest)


def grid(context, path, username=None, reels=False, panel=None):
    from .structures import Post  # pylint:disable=import-outside-toplevel
    view = context.browser_page(path, scroll=True, panel=panel)
    rows = [{'code': code, 'path': link} for code, link in view.post_links(username, reels).items()]
    def wrap(row):
        node = post_data(context, row['path'], row['code'], username)
        return Post(context, node)
    if not rows:
        context.log(f'No visible post links on {path}; not proof of an empty collection.')
    return snapshot_iterator(context, path + '#grid:' + (panel or ''), rows, wrap,
                             lambda post, first: first is None or post.date_local > first.date_local)


def people(context, path, panel=None):
    from .structures import Profile  # pylint:disable=import-outside-toplevel
    view = context.browser_page(path, scroll=True, panel=panel)
    rows = [{'username': m[1]} for link in view.links if (m := re.fullmatch(rf'/({NAME})/', link))
            and m[1] not in ('explore', 'accounts', 'reels', 'direct', 'stories')]
    return snapshot_iterator(context, path + '#people:' + (panel or ''), rows,
                             lambda r: Profile.from_username(context, r['username']))


def story_group(context, profile, highlight=None):
    name = segment(profile.username, NAME)
    path = f'/stories/highlights/{segment(highlight, "[0-9]+")}/' if highlight else f'/stories/{name}/'
    group_id = 'highlight:' + highlight if highlight else str(profile.userid)
    view = context.browser_page(path, lambda n: str(n.get('id') or n.get('pk')) == group_id and
                                owner(n) == name and isinstance(n.get('items'), list), viewer=True)
    if not view.records:
        raise BadResponseException(f'No matching story collection on {path}; availability unknown.')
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
