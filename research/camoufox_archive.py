"""Research driver: archive media identified on visible Instagram pages using one persistent Camoufox profile."""

import argparse
import base64
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from camoufox.pkgman import launch_path
from playwright.sync_api import Error as BrowserError, sync_playwright


SITE = 'https://www.instagram.com'
LAB = Path.home() / '.instaloader-camoufox'
TOKEN = r'[A-Za-z0-9_-]+'
TYPES = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp',
         'image/avif': '.avif', 'video/mp4': '.mp4', 'video/webm': '.webm'}


def walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def owner(node):
    account = node.get('user') or node.get('owner')
    return str(account.get('username') or '').lower() if isinstance(account, dict) else ''


def first_url(versions):
    return next((v['url'] for v in versions or [] if isinstance(v, dict) and v.get('url')), None)


def slides(node):
    graph = node.get('edge_sidecar_to_children') or {}
    carousel = ('carousel_media' in node and node['carousel_media'] is not None or bool(graph)
                or node.get('media_type') == 8 or node.get('__typename') in ('GraphSidecar', 'XDTGraphSidecar'))
    children = (node.get('carousel_media') or [e['node'] for e in graph.get('edges', [])]) if carousel else [node]
    declared = (node.get('carousel_media_count') or graph.get('count')) if carousel else 1
    parts = []
    for child in children:
        raw_id = str(child.get('pk') or child.get('id') or '').split('_')[0]
        video = child.get('media_type') == 2 or child.get('is_video') or child.get('__typename') in ('GraphVideo', 'XDTGraphVideo', 'GraphStoryVideo')
        image = child.get('display_url') or first_url((child.get('image_versions2') or {}).get('candidates'))
        assets = {'video': child.get('video_url') or first_url(child.get('video_versions')), 'poster': image} if video else {'image': image}
        parts.append((raw_id if raw_id.isascii() and raw_id.isdecimal() else None, assets))
    return parts, declared if isinstance(declared, int) else None, bool(carousel)


def allowed_media(url):
    u = urlsplit(url)
    return (u.scheme == 'https' and u.username is None and u.password is None and u.port in (443, None)
            and (u.hostname or '').endswith(('.cdninstagram.com', '.fbcdn.net', '.instagram.com')))


@contextmanager
def open_profile(directory, *, headless=False):
    directory.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('CAMOU_CONFIG', 'CAMOU_PREFS'))}
    with sync_playwright() as pw:
        ctx = pw.firefox.launch_persistent_context(directory.resolve(), executable_path=Path(launch_path()).resolve(),
                                                   headless=headless, no_viewport=True, env=env)
        try:
            yield ctx
        finally:
            ctx.close()


def save_resource(page, url, prefix, kind, reuse=True):
    existing = next((prefix.with_suffix(ext) for mime, ext in TYPES.items()
                     if mime.startswith(kind + '/') and prefix.with_suffix(ext).is_file()), None)
    if reuse and existing:
        return existing.name
    if not url or not allowed_media(url):
        raise ValueError('no supported direct media URL')
    if {'bytestart', 'byteend'} & parse_qs(urlsplit(url).query).keys():
        raise ValueError('segmented media URL')
    stream = page.evaluate_handle('''async url => {
        const response = await fetch(url, {credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(120000)});
        return {status: response.status, headers: Object.fromEntries(response.headers), reader: response.body?.getReader()};
    }''', url)
    tmp = prefix.with_suffix('.part')
    try:
        status, h = stream.evaluate('s => [s.status, s.headers]')
        mime = h.get('content-type', '').partition(';')[0].lower()
        if status == 429:
            raise RuntimeError('media request rate-limited; stopping')
        if status != 200 or 'content-range' in h:
            raise ValueError(f'incomplete or refused media (HTTP {status})')
        if mime not in TYPES or not mime.startswith(kind + '/'):
            raise ValueError('unexpected media type')
        prefix.parent.mkdir(parents=True, exist_ok=True)
        with tmp.open('wb') as f:
            while True:
                chunk = stream.evaluate('async s => { const {done, value} = await s.reader.read(); return done ? null : value.toBase64(); }')
                if chunk is None:
                    break
                f.write(base64.b64decode(chunk, validate=True))
        if not tmp.stat().st_size or ('content-length' in h and not h.get('content-encoding')
                                     and tmp.stat().st_size != int(h['content-length'])):
            raise ValueError('incomplete body')
        path = prefix.with_suffix(TYPES[mime])
        tmp.replace(path)
        return path.name
    finally:
        tmp.unlink(missing_ok=True)
        try:
            stream.evaluate('s => s.reader?.cancel()')
        finally:
            stream.dispose()


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


class Archive:
    def __init__(self, context, target, output):
        self.target = target
        self.root = output / target
        self.page = context.new_page()
        self.page.set_default_timeout(15000)
        self.mode = self.key = ''
        self.records = {}
        self.notes = []
        self.highlights = set()
        self.covers = {}
        self.blocked = False
        self.page.on('response', self.response)

    def response(self, resp):
        if urlsplit(resp.url).netloc != urlsplit(SITE).netloc:
            return
        if resp.status == 429:
            self.blocked = True
        if resp.status == 200 and 'json' in resp.headers.get('content-type', '') and self.mode:
            try:
                self.consume(resp.json())
            except (BrowserError, ValueError):
                pass

    def consume(self, data):
        for n in walk(data):
            if self.mode == 'profile' and str(n.get('username') or '').lower() == self.target:
                pic = n.get('profile_pic_url_hd') or (n.get('hd_profile_pic_url_info') or {}).get('url') or n.get('profile_pic_url')
                if pic:
                    self.record('profile', {'display_url': pic}, {k: n[k] for k in ('username', 'full_name', 'biography', 'is_private') if k in n})
            if owner(n) == self.target and re.fullmatch(r'highlight:\d+', str(n.get('id', ''))):
                group_id = str(n['id']).split(':')[1]
                self.highlights.add(group_id)
                cover = n.get('cover_media') or {}
                for field in ('full_image_version', 'cropped_image_version'):
                    version = cover.get(field) or {}
                    if isinstance(version, dict) and version.get('url'):
                        self.covers[group_id] = (version['url'], n.get('title'))
                        break
            if self.mode in ('posts', 'reels') and owner(n) == self.target and (n.get('code') or n.get('shortcode')) == self.key:
                caption = n.get('caption') or {}
                self.record(self.key, n, {'caption': caption.get('text') if isinstance(caption, dict) else None,
                                          'taken_at': n.get('taken_at') or n.get('taken_at_timestamp')})
            if self.mode not in ('stories', 'highlights') or owner(n) != self.target:
                continue
            group = str(n.get('id') or n.get('pk') or '')
            if self.mode == 'highlights' and group != 'highlight:' + self.key:
                continue
            if self.mode == 'stories' and not (group.isdigit() and n.get('reel_type') in (None, 'user_reel')):
                continue
            for item in n.get('items') or []:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get('pk') or item.get('id') or '')
                if re.fullmatch(r'\d+(?:_\d+)?', item_id) and owner(item) in ('', self.target):
                    self.record(item_id, item, {'taken_at': item.get('taken_at'), 'collection': self.key})

    def record(self, key, node, meta):
        parts, declared, carousel = slides(node)
        old_parts, old_meta = self.records.get(key, ([], {}))
        if old_meta.get('carousel') and not carousel:
            return
        if carousel and not old_meta.get('carousel'):
            old_parts, old_meta = [], {}
        known = [n for n in (declared, old_meta.get('declared_count')) if n is not None]
        meta = {**old_meta, **{k: v for k, v in meta.items() if v is not None},
                'carousel': carousel or old_meta.get('carousel', False), 'declared_count': max(known, default=None)}
        def rank(items):
            return len(items), sum(bool(url) for _, assets in items for url in assets.values()), sum(bool(i) for i, _ in items)
        if rank(old_parts) > rank(parts):
            parts, old_parts = old_parts, parts
        by_id = {i: assets for i, assets in old_parts if i}
        self.records[key] = ([(i, {k: url or by_id.get(i, {}).get(k) for k, url in assets.items()}) for i, assets in parts], meta)

    def visit(self, mode, key, path):
        self.mode, self.key, self.records = mode, key, {}
        self.page.goto(SITE + path, wait_until='domcontentloaded')
        self.page.wait_for_timeout(1800)
        self.check()
        for raw in self.page.locator('script[type="application/json"]').all_text_contents():
            try:
                self.consume(json.loads(raw))
            except ValueError:
                pass

    def check(self):
        if self.blocked or urlsplit(self.page.url).path.startswith(('/accounts/login', '/challenge', '/checkpoint')):
            raise RuntimeError('login, checkpoint, or rate limit; stopping')

    def note(self, text):
        print(text, flush=True)
        self.notes.append(text)
        atomic_json(self.root / 'report.json', {'scope': 'observed items only', 'notes': self.notes})

    def flush(self):
        if not self.records:
            self.note(f'{self.mode}/{self.key}: no matching media observed (not proof of absence)')
            return
        for key, (parts, meta) in list(self.records.items()):
            folder = self.root / self.mode
            if self.mode == 'highlights':
                folder /= self.key
            folder /= 'item-' + key
            files, errors, manifest = [], [], []
            expected = meta['declared_count']
            for pos, (media_id, assets) in enumerate(parts, 1):
                entry = {'position': pos, 'media_id': media_id, 'assets': {}}
                manifest.append(entry)
                stem = f'media-{media_id}' if media_id else f'position-{pos:03}'
                for role, url in assets.items():
                    try:
                        self.check()
                        name = save_resource(self.page, url, folder / (stem + '-' + role),
                                             'image' if role == 'poster' else role,
                                             reuse=bool(media_id) or (not meta['carousel'] and key not in ('profile', 'cover')))
                        files.append(name)
                        entry['assets'][role] = name
                    except (BrowserError, ValueError) as e:
                        errors.append(f'{pos}/{role}: ' + (str(e) if isinstance(e, ValueError) else 'browser resource error'))
            state = ('partial' if errors or not parts or (expected is not None and expected != len(parts)) else
                     'count_unknown' if expected is None else 'matches_page')
            atomic_json(folder / 'item.json', {**meta, 'slides': manifest, 'status': state, 'files': files, 'errors': errors})
            self.note(f'{self.mode}/{key}: {len(parts)} positions, page declares {expected}, {len(files)} assets, {state}')

    def discover(self, reels, scrolls):
        self.visit('grid' if reels else 'profile', '', f'/{self.target}/' + ('reels/' if reels else ''))
        actual = urlsplit(self.page.url).path.rstrip('/').lower()
        if actual != f'/{self.target}' + ('/reels' if reels else ''):
            self.note(f'{self.mode}: requested tab unavailable (landed on {actual}); contents unknown')
            return {}
        if not reels:
            if 'profile' not in self.records:
                image = self.page.locator('header').get_by_alt_text(
                    re.compile(rf"^{re.escape(self.target)}['’]s profile picture$", re.I))
                if image.count():
                    url = image.first.evaluate('img => img.currentSrc || img.src')
                    if allowed_media(url):
                        self.record('profile', {'display_url': url}, {'username': self.target, 'source': 'profile header'})
            self.flush()
        found = {}
        stable = 0
        for i in range(scrolls + 1):
            self.check()
            before = len(found)
            for link in self.page.locator('main a[href], header a[href]').evaluate_all('(els) => els.map(e => e.href)'):
                u = urlsplit(link)
                if u.netloc != urlsplit(SITE).netloc:
                    continue
                m = re.fullmatch(rf'/(?:{re.escape(self.target)}/)?(p|reel)/({TOKEN})/?', u.path)
                if m and (not reels or m[1] == 'reel'):
                    found[m[2]] = u.path
                h = re.fullmatch(r'/stories/highlights/(\d+)/?', u.path)
                if h and not reels:
                    self.highlights.add(h[1])
            stable = 0 if len(found) > before else stable + 1
            if i == scrolls or stable >= 3:
                break
            self.page.evaluate('window.scrollBy(0, innerHeight * 0.85)')
            self.page.wait_for_timeout(1000)
        return found

    def run(self, scrolls, limit):
        posts = self.discover(False, scrolls)
        reels = self.discover(True, scrolls)
        self.note(f'Grid discovery: {len(posts)} post links, {len(reels)} reel links, {len(self.highlights)} highlight groups')
        self.note(f'Run bounds: scrolls={scrolls}, selecting {len(list(posts)[:limit])} posts, {len(list(reels)[:limit])} reels, {len(sorted(self.highlights)[:limit])} highlight groups')
        for kind, links in [('posts', posts), ('reels', reels)]:
            for code, path in list(links.items())[:limit]:
                self.visit(kind, code, path)
                self.flush()
        for mode, key, path in [('stories', self.target, f'/stories/{self.target}/'),
                                *(('highlights', h, f'/stories/highlights/{h}/') for h in sorted(self.highlights)[:limit])]:
            self.visit(mode, key, path)
            button = self.page.get_by_role('button', name=re.compile(r'^(view|watch) story$', re.I))
            if button.count() and button.first.is_visible():
                button.first.click()
                self.page.wait_for_timeout(1500)
            self.check()
            if mode == 'highlights':
                if key in self.covers:
                    url, title = self.covers[key]
                    self.record('cover', {'display_url': url}, {'title': title, 'collection': key})
                else:
                    self.note(f'highlights/{key}: cover not observed')
            self.flush()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('target', nargs='?', default='rrrruo_chu')
    p.add_argument('--limit', type=int, help='max observed links per grid and highlight groups')
    p.add_argument('--scrolls', type=int, default=30)
    p.add_argument('--output', type=Path, default=LAB / 'archive')
    args = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9._]{0,29}', args.target) or args.scrolls < 0 or (args.limit is not None and args.limit < 1):
        p.error('invalid target or limits')
    with open_profile(LAB / 'profile') as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        signed_in = any(c['name'] == 'sessionid' for c in ctx.cookies([SITE]))
        page.goto(SITE + ('/' if signed_in else '/accounts/login/'), wait_until='domcontentloaded')
        print('Sign in manually in the browser. No password or cookies enter this terminal.', flush=True)
        input('Press Enter here after completing login: ')
        if not any(c['name'] == 'sessionid' for c in ctx.cookies([SITE])):
            raise RuntimeError('no Instagram session after manual login')
        a = Archive(ctx, args.target.lower(), args.output)
        a.run(args.scrolls, args.limit)
        print('Research report:', a.root / 'report.json')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except BrowserError as error:
        sys.exit(f'Browser operation failed ({type(error).__name__}); archive may be partial.')
