"""Requests transport backed by the Camoufox Firefox network stack."""

import base64
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, suppress
from http.client import HTTPMessage
from io import BytesIO
from pathlib import Path
from tempfile import SpooledTemporaryFile
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import requests
from camoufox.pkgman import launch_path
from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, sync_playwright
from requests.adapters import BaseAdapter
from requests.cookies import extract_cookies_to_jar
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers, select_proxy

from . import browserpages
from .exceptions import BadResponseException, InvalidArgumentException, LoginException, TwoFactorAuthRequiredException


_FETCH = '''async ({url, method, headers, timeout}) => {
    const response = await fetch(url, {
        method, headers, redirect: 'manual', credentials: 'same-origin', cache: 'no-store',
        signal: timeout ? AbortSignal.timeout(timeout) : undefined
    });
    return response.body?.getReader() ?? null;
}'''
_READ = '''async reader => {
    if (!reader) return null;
    const {done, value} = await reader.read();
    return done ? null : value.toBase64();
}'''


_PROFILE_EDITOR = 'https://www.instagram.com/accounts/edit/'
_EDITOR_USERNAME = '''expected => {
    const here = new URL(location.href), edit = new URL(expected);
    if (here.origin !== edit.origin || here.pathname.replace(/\\/$/, '') !== edit.pathname.replace(/\\/$/, '') ||
        document.querySelector('input[type=password]')) return {username: null};
    const names = new Set();
    const add = name => {
        if (typeof name === 'string' && /^[A-Za-z0-9._]{1,30}$/.test(name)) names.add(name);
    };
    const fields = 'main input[name=username], [role=main] input[name=username], form[action="/accounts/edit/"] input[name=username]';
    for (const field of document.querySelectorAll(fields)) add(field.value);
    for (const a of document.querySelectorAll('a[href]')) {
        if (a.closest('main, [role=main], article') || !a.getClientRects().length) continue;
        if ((a.getAttribute('aria-label') || '').toLowerCase() !== 'profile' &&
            a.textContent.trim().toLowerCase() !== 'profile' && !a.querySelector('[aria-label="Profile" i]')) continue;
        const link = new URL(a.href), match = /^\\/([A-Za-z0-9._]{1,30})\\/?$/.exec(link.pathname);
        if (link.origin === here.origin && match) add(match[1]);
    }
    if (names.size) return {username: names.size === 1 ? [...names][0] : null};
    return false;
}'''


def _cookies(request):
    host = urlsplit(request.url).hostname or ''
    for cookie in getattr(request, '_cookies', None) or ():
        domain = cookie.domain.lstrip('.')
        if not domain:
            # Legacy session files store name/value pairs without a domain.
            if host != 'instagram.com' and not host.endswith('.instagram.com'):
                continue
            domain = '.instagram.com'
        elif host != domain and not (cookie.domain_specified and host.endswith('.' + domain)):
            continue
        else:
            domain = ('.' if cookie.domain_specified else '') + domain
        if not cookie.is_expired():
            yield {'name': cookie.name, 'value': cookie.value or '', 'domain': domain,
                   'path': cookie.path or '/', 'secure': cookie.secure or domain == '.instagram.com',
                   'httpOnly': (cookie.name == 'sessionid' or
                                bool(cookie.domain and cookie.has_nonstandard_attr('HttpOnly'))),
                   'expires': cookie.expires if cookie.expires is not None else -1}


def _media_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https' and not parsed.username and not parsed.password and parsed.port in (443, None)
            and (parsed.hostname or '').endswith(('.cdninstagram.com', '.fbcdn.net'))
            and not {'bytestart', 'byteend'}.intersection(parse_qs(parsed.query)))


def _proxy(url):
    if not url:
        return None
    value = urlsplit(url)
    if value.scheme not in ('http', 'https', 'socks5', 'socks5h') or not value.hostname:
        raise requests.exceptions.InvalidProxyURL('Unsupported browser proxy URL')
    result = {'server': value.scheme.replace('socks5h', 'socks5') + '://' + value.netloc.rsplit('@', 1)[-1]}
    if value.username is not None:
        result.update(username=unquote(value.username), password=unquote(value.password or ''))
    return result


class _ResponseBody:
    decode_content = True

    def __init__(self, file):
        self.file = file

    def read(self, size=-1):
        if self.file.closed:
            return b''
        data = self.file.read(size)
        if size is None or size < 0 or (size and not data):
            self.close()
        return data

    def close(self):
        self.file.close()

    def __del__(self):
        self.close()


class _SessionTabs:
    def __init__(self):
        self.key = self.context = self.view = self.media = None

    def close(self):
        context = self.context
        self.key = self.context = self.view = self.media = None
        if context is not None and not context.is_closed():
            context.close()

    @contextmanager
    def use(self, browser, key, *, cookies, media, **options):
        try:
            if self.key != key or self.context is None or self.context.is_closed():
                self.close()
                self.context = browser.new_context(service_workers='block', **options)
                self.context.add_cookies(cookies)
                self.key = key
            if media:
                if self.media is None or self.media.is_closed():
                    self.media = self.context.new_page()
                    self.media.route('**/*', lambda route: route.abort())
                yield self.media
            else:
                if self.view is None or self.view.is_closed():
                    self.view = self.context.new_page()
                yield self.view
        except BaseException:
            with suppress(BrowserError):
                self.close()
            raise


class _SessionAdapter(BaseAdapter):
    def __init__(self, transport, session):
        super().__init__()
        self.transport = transport
        self.session = session

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        return self.transport.send(self.session, request, stream, timeout, verify, cert, proxies)

    def close(self):
        """The loader owns the browser; closing a requests Session does not close it."""


class CamoufoxTransport:
    """One lazy, thread-confined browser per loader. Sessions share no browser storage."""

    def __init__(self):
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='instaloader-firefox')
        self._stack = ExitStack()
        self._browser = None
        self._login_context = None
        self._tabs = _SessionTabs()
        self._document_path = '/.instaloader-' + uuid4().hex

    def session(self):
        session = requests.Session()
        adapter = _SessionAdapter(self, session)
        session.mount('https://', adapter)
        session.mount('http://', adapter)
        return session

    def shutdown(self):
        if self._worker is not None:
            try:
                self._worker.submit(self._stack.close).result()
            finally:
                self._worker.shutdown()
                self._worker = None

    def _get_browser(self):
        if self._browser is None or not self._browser.is_connected():
            self._stack.close()
            self._login_context = None
            try:
                binary = Path(launch_path()).resolve(strict=True)
                pw = self._stack.enter_context(sync_playwright())
                env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('CAMOU_CONFIG', 'CAMOU_PREFS'))}
                headless = env.get('INSTALOADER_CAMOUFOX_HEADED') != '1'
                self._browser = pw.firefox.launch(executable_path=binary, env=env, headless=headless)
                self._stack.callback(self._browser.close)
                self._stack.callback(self._tabs.close)
            except Exception as err:
                self._stack.close()
                raise requests.ConnectionError('Cannot launch Camoufox. Install its system dependencies and run '
                                               '`python -m camoufox fetch`.') from err
        return self._browser

    def _session_tab(self, session, user_agent, verify, proxy, *, media=False):
        browser = self._get_browser()
        cookies = list(_cookies(session.prepare_request(requests.Request('GET', browserpages.SITE))))
        key = (session, cookies, proxy, verify, user_agent)
        return self._tabs.use(browser, key, cookies=cookies, media=media, proxy=_proxy(proxy), locale='en-US',
                              ignore_https_errors=not verify, user_agent=user_agent)

    def visit(self, session, path, select, scroll, viewer, timeout, fatal_codes, panel):
        if (not path.startswith('/') or path.startswith(('//', '/graphql', '/api/', '/ajax/', '/web/')) or
                '\\' in path or '..' in path.split('/')):
            raise BadResponseException('Expected a navigable Instagram page, not an API URL')
        request = session.prepare_request(requests.Request('GET', browserpages.SITE + path))
        settings = session.merge_environment_settings(request.url, {}, False, None, None)
        if settings['cert'] or isinstance(settings['verify'], str):
            raise requests.exceptions.SSLError('Use the Firefox trust store for custom certificates.')
        proxy = select_proxy(request.url, settings['proxies'])

        def navigate():
            user_agent = request.headers.get('User-Agent')
            with self._session_tab(session, user_agent, settings['verify'], proxy) as page:
                result = browserpages.read_view(page, path, select, scroll, viewer, int(timeout * 1000),
                                                fatal_codes, panel)
                page.goto('about:blank', wait_until='commit', timeout=int(timeout * 1000))
            # Keep the public session jar in sync with the browser that served this page.
            host = urlsplit(request.url).hostname
            domains = {host, 'instagram.com'} if host == 'www.instagram.com' else {host}
            for cookie in list(session.cookies):
                if not cookie.domain or cookie.domain.lstrip('.') in domains:
                    session.cookies.clear(cookie.domain, cookie.path, cookie.name)
            for cookie in self._tabs.context.cookies():
                if cookie['domain'].lstrip('.') not in domains:
                    continue
                expiry = int(cookie['expires']) if cookie['expires'] > 0 else None
                saved = requests.cookies.create_cookie(cookie['name'], cookie['value'], domain=cookie['domain'],
                                                       path=cookie['path'], secure=cookie['secure'], expires=expiry,
                                                       rest={'HttpOnly': None} if cookie['httpOnly'] else {})
                saved.domain_specified = cookie['domain'].startswith('.')
                session.cookies.set_cookie(saved)
            updated = session.prepare_request(requests.Request('GET', request.url))
            self._tabs.key = (session, list(_cookies(updated)), proxy, settings['verify'], user_agent)
            return result

        try:
            return self._worker.submit(navigate).result()
        except BrowserError as err:
            raise BadResponseException('Could not read the requested browser page.') from err

    def sign_in(self, username, password=None, code=None, timeout=300):
        def run():
            if code is None:
                if self._login_context:
                    self._login_context.close()
                self._login_context = self._get_browser().new_context(locale='en-US')
            elif self._login_context is None:
                raise LoginException('No two-factor login in progress.')
            ctx = self._login_context
            try:
                if code is None:
                    page = ctx.new_page()
                    page.set_default_timeout(min(timeout * 1000, 30000))
                    page.goto(browserpages.SITE + '/accounts/login/', wait_until='domcontentloaded')
                    if urlsplit(page.url).netloc != urlsplit(browserpages.SITE).netloc:
                        raise LoginException('Login form redirected away from Instagram.')
                    page.locator('input[autocomplete=username], input[name=username]').first.fill(username)
                    page.locator('input[type=password]').fill(password)
                    page.locator('input[type=password]').press('Enter')
                else:
                    page = ctx.pages[-1]
                    if urlsplit(page.url).netloc != urlsplit(browserpages.SITE).netloc:
                        raise LoginException('Verification form redirected away from Instagram.')
                    field = page.locator('input[autocomplete=one-time-code], input[name=verificationCode]').first
                    field.fill(code)
                    field.press('Enter')
                pending = 'input[autocomplete=one-time-code], input[name=verificationCode]'
                page.wait_for_function('''field => !location.pathname.startsWith('/accounts/login') ||
                    (field && (location.pathname.includes('two_factor') || document.querySelector(field)))''',
                                       arg=pending if code is None else '', timeout=min(timeout * 1000, 30000))
                if code is None and ('two_factor' in page.url or page.locator(pending).count()):
                    raise TwoFactorAuthRequiredException('Enter the code requested by the browser login form.')
                if urlsplit(page.url).path.startswith(('/challenge', '/checkpoint')):
                    raise LoginException('Verification required; complete it manually in your browser.')
                if not any(c['name'] == 'sessionid' and c['value'] for c in ctx.cookies([browserpages.SITE])):
                    raise LoginException('Browser login was not confirmed.')
                page.goto(_PROFILE_EDITOR, wait_until='domcontentloaded')
                account = page.wait_for_function(_EDITOR_USERNAME, arg=_PROFILE_EDITOR, timeout=10000).json_value()
                if not account['username']:
                    raise LoginException('Browser did not confirm the signed-in username.')
                cookies = {c['name']: c['value'] for c in ctx.cookies([browserpages.SITE])}
            except TwoFactorAuthRequiredException:
                raise
            except BaseException:
                ctx.close()
                self._login_context = None
                raise
            ctx.close()
            self._login_context = None
            return account['username'], cookies

        try:
            return self._worker.submit(run).result()
        except BrowserError as err:
            raise LoginException('Browser login did not complete; use a manually authenticated session.') from err

    def editor_username(self, session, timeout):
        request = session.prepare_request(requests.Request('GET', _PROFILE_EDITOR))
        cookies = list(_cookies(request))
        if not any(c['name'] == 'sessionid' and c['value'] for c in cookies):
            return None
        settings = session.merge_environment_settings(_PROFILE_EDITOR, {}, False, None, None)
        if settings['cert'] or isinstance(settings['verify'], str):
            raise requests.exceptions.SSLError('Use the Firefox trust store for custom certificates.')
        if self._worker is None:
            raise requests.ConnectionError('Camoufox transport has been closed')
        proxy = select_proxy(_PROFILE_EDITOR, settings['proxies'])
        try:
            return self._worker.submit(self._read_editor, cookies, timeout, request.headers.get('User-Agent'),
                                       settings['verify'], proxy).result()
        except BrowserError as err:
            raise requests.ConnectionError('Could not read the profile editor in Camoufox') from err

    def _read_editor(self, cookies, timeout, user_agent, verify, proxy):
        with closing(self._get_browser().new_context(user_agent=user_agent, ignore_https_errors=not verify,
                                                      proxy=_proxy(proxy), service_workers='block')) as context:
            context.add_cookies(cookies)
            page = context.new_page()
            millis = int(timeout * 1000) if timeout else 30000
            response = page.goto(_PROFILE_EDITOR, wait_until='domcontentloaded', timeout=millis)
            if not response or not response.ok:
                return None
            try:
                result = page.wait_for_function(_EDITOR_USERNAME, arg=_PROFILE_EDITOR, timeout=min(millis, 10000))
                return result.json_value()['username']
            except BrowserTimeout:
                return None

    def send(self, session, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if request.method not in ('GET', 'HEAD') or not _media_url(request.url):
            raise InvalidArgumentException('Only direct media URLs may use the download transport.')
        if cert or isinstance(verify, str):
            raise requests.exceptions.SSLError('Use the Firefox trust store for custom certificates.')
        if isinstance(timeout, tuple):
            timeout = timeout[1] or timeout[0]
        if self._worker is None:
            raise requests.ConnectionError('Camoufox transport has been closed')
        try:
            proxy = select_proxy(request.url, proxies)
            return self._worker.submit(self._send, session, request, stream, timeout, verify, proxy).result()
        except BrowserTimeout as err:
            raise requests.Timeout('Camoufox request timed out', request=request) from err
        except BrowserError as err:
            if 'TimeoutError' in str(err):
                raise requests.Timeout('Camoufox request timed out', request=request) from err
            raise requests.ConnectionError('Camoufox network request failed', request=request) from err

    def _send(self, session, request, stream, timeout, verify, proxy):
        parsed = urlsplit(request.url)
        origin = f'{parsed.scheme}://{parsed.netloc}'
        millis = 0 if timeout is None else max(1, int(timeout * 1000))
        headers = {k: v for k, v in request.headers.items() if k.lower() in ('accept', 'range')}
        tab = self._session_tab(session, request.headers.get('User-Agent'), verify, proxy, media=True)
        with tab as page, ExitStack() as transfer:
            page.set_default_timeout(millis)
            document = origin + self._document_path

            def dispatch(route):
                if route.request.url == document and route.request.is_navigation_request():
                    route.fulfill(content_type='text/html', body='<!doctype html><link rel="icon" href="data:,">')
                elif route.request.resource_type == 'fetch' and route.request.url == request.url.split('#')[0]:
                    route.continue_()
                else:
                    route.abort()

            page.route('**/*', dispatch)
            transfer.callback(page.unroute, '**/*', dispatch)
            if page.url != document:
                page.goto(document, wait_until='commit')
            with page.expect_response(lambda r: r.request.resource_type == 'fetch') as received:
                reader = page.evaluate_handle(_FETCH, {'method': request.method, 'url': request.url,
                                                       'headers': headers, 'timeout': millis})
            transfer.callback(reader.dispose)
            wire = received.value
            response = requests.Response()
            response.status_code, response.reason = wire.status, wire.status_text
            response.url, response.request, response.connection = wire.url, request, session.get_adapter(request.url)
            response.headers = CaseInsensitiveDict(wire.all_headers())
            response.encoding = get_encoding_from_headers(response.headers)
            msg = HTTPMessage()
            for header in wire.headers_array():
                msg[header['name']] = header['value']
            # The returned Response owns its file independently of the browser tab.
            raw = SpooledTemporaryFile(max_size=1024 * 1024) if stream else BytesIO()  # pylint:disable=consider-using-with
            try:
                while (chunk := reader.evaluate(_READ)) is not None:
                    raw.write(base64.b64decode(chunk))
                raw.seek(0)
                # Keep CDN cookies in Firefox, not in the domainless Instagram session-file format.
                response.raw = _ResponseBody(raw)
                cookie_source = SimpleNamespace(_original_response=SimpleNamespace(msg=msg))
                extract_cookies_to_jar(response.cookies, request, cookie_source)
                return response
            except BaseException:
                raw.close()
                raise
