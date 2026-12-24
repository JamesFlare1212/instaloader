"""Requests transport backed by the Camoucat Firefox network stack."""

import base64
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, suppress
from http.client import HTTPMessage
from io import BytesIO
from pathlib import Path
from tempfile import SpooledTemporaryFile
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urljoin, urlsplit
from uuid import uuid4

import requests
from camoucore.camoucat.browser_pin import load_pin
from camoucore.camoucat.pkgman import launch_path
from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, sync_playwright
from requests.adapters import BaseAdapter
from requests.cookies import extract_cookies_to_jar
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers, get_environ_proxies, select_proxy

from . import browserpages
from .exceptions import (BadResponseException, BrowserVerificationRequiredException, InvalidArgumentException,
                         LoginException, RateLimited, TwoFactorAuthRequiredException)
from .requestlog import RequestLog


_FETCH = '''async ({url, method, headers, timeout}) => {
    const response = await fetch(url, {
        method, headers, redirect: 'manual', credentials: 'same-origin', referrerPolicy: 'no-referrer',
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


WORK = Path(__file__).resolve().parents[1] / '.work'


def browser_dir() -> Path:
    pin = load_pin()
    if pin is None:
        raise RuntimeError('The installed Camoucat package has no paired browser release.')
    return WORK / 'camoucat' / pin.spec


def _cookies(request):
    host = urlsplit(request.url).hostname or ''
    for cookie in getattr(request, '_cookies', None) or ():
        domain = cookie.domain.lstrip('.')
        if not domain:
            if host != 'www.instagram.com':
                continue
            domain = host
        elif host != domain and not (cookie.domain_specified and domain == 'instagram.com'
                                     and host.endswith('.instagram.com')):
            continue
        else:
            domain = ('.' if cookie.domain_specified else '') + domain
        if not cookie.is_expired():
            entry = {'name': cookie.name, 'value': cookie.value or '', 'domain': domain,
                     'path': cookie.path or '/', 'secure': bool(cookie.secure or not cookie.domain),
                     'httpOnly': cookie.name == 'sessionid' or cookie.has_nonstandard_attr('HttpOnly')
                     or cookie.has_nonstandard_attr('HTTPOnly'),
                     'expires': cookie.expires if cookie.expires is not None else -1}
            same_site = str(cookie.get_nonstandard_attr('SameSite', '')).capitalize()
            if same_site in ('Strict', 'Lax', 'None'):
                entry['sameSite'] = same_site
            yield entry


def browser_cookie_records(session, site):
    return list(_cookies(session.prepare_request(requests.Request('GET', site))))


def cookie_jar_from_browser(records):
    host = urlsplit(browserpages.SITE).hostname
    domains = {host, 'instagram.com'} if host == 'www.instagram.com' else {host}
    jar = requests.cookies.RequestsCookieJar()
    for c in records:
        if c['domain'].lstrip('.') in domains:
            jar.set_cookie(_browser_cookie(c))
    return jar


def _browser_cookie(cookie):
    rest = {'HttpOnly': None} if cookie['httpOnly'] else {}
    if cookie.get('sameSite'):
        rest['SameSite'] = cookie['sameSite']
    expiry = int(cookie['expires']) if cookie['expires'] > 0 else None
    saved = requests.cookies.create_cookie(cookie['name'], cookie['value'], domain=cookie['domain'],
                                           path=cookie['path'], secure=cookie['secure'], expires=expiry, rest=rest)
    saved.domain_specified = cookie['domain'].startswith('.')
    return saved


def _sync_site_cookies(session, cookies):
    host = urlsplit(browserpages.SITE).hostname
    domains = {host, 'instagram.com'} if host == 'www.instagram.com' else {host}
    for cookie in list(session.cookies):
        if not cookie.domain or cookie.domain.lstrip('.') in domains:
            session.cookies.clear(cookie.domain, cookie.path, cookie.name)
    session.cookies.update(cookie_jar_from_browser(cookies))


def _account_origin(url):
    site = urlsplit(browserpages.SITE)
    actual = urlsplit(url)
    return (actual.scheme, actual.netloc) == (site.scheme, site.netloc)


def _account_data_origin(url):
    if _account_origin(url):
        return True
    target = urlsplit(url)
    return (browserpages.SITE == 'https://www.instagram.com' and
            (target.scheme, target.netloc) == ('https', 'i.instagram.com'))


def _check_account_url(url):
    if not _account_origin(url) or urlsplit(url).path.startswith(('/challenge', '/checkpoint', '/accounts/suspended')):
        raise LoginException('Unexpected account page or verification required; stopping.')


def _check_account_response(response, page):
    _check_account_url(page.url)
    if not response or response.status in (401, 403, 429):
        raise LoginException('Account page unavailable or verification required; stopping.')


@contextmanager
def _checked_form(field, *, submit_timeout=None):
    handle = field.evaluate_handle('''el => Array.from(el.getRootNode().querySelectorAll('button,input'))
        .find(c => el.form && c.form === el.form && ['submit', 'image'].includes(c.type)) ?? null''')
    try:
        button = handle.as_element()
        if submit_timeout is not None and button is not None:
            button.wait_for_element_state('enabled', timeout=submit_timeout)
        action = field.evaluate('''(el, [site, button, submitting]) => {
            const form = el.form;
            if (location.origin !== new URL(site).origin || !form ||
                (button && (button.form !== form || (submitting && button.matches(':disabled'))))) return null;
            const url = new URL(button?.hasAttribute('formaction') ? button.formAction : form.action, location.href);
            const method = button?.hasAttribute('formmethod') ? button.formMethod : form.method;
            const target = button?.hasAttribute('formtarget') ? button.formTarget : form.target;
            return url.origin === location.origin && !url.username && !url.password && method.toLowerCase() === 'post'
                && (!target || target.toLowerCase() === '_self') ? url.href : null;
        }''', [browserpages.SITE, handle, submit_timeout is not None])
        if not action:
            raise LoginException('Cannot confirm the destination of a same-origin POST login form.')
        yield action.partition('#')[0], button
    finally:
        handle.dispose()


def _web_login_mutation(request):
    return (request.method == 'POST' and _account_origin(request.url) and
            urlsplit(request.url).path.rstrip('/') == '/api/graphql' and
            request.headers.get('x-fb-friendly-name') == 'useCDSWebLoginMutation')


def _account_reply(response):
    mime = response.headers.get('content-type', '').partition(';')[0].strip().lower()
    declared = mime == 'application/json' or mime.endswith('+json')
    if not declared and response.request.resource_type not in ('xhr', 'fetch'):
        return None
    raw = response.body().lstrip().removeprefix(b'for (;;);').lstrip()
    if declared or raw.startswith((b'{', b'[')):
        return json.loads(raw)
    return None


def _rejected_reply(data, *, submitted):
    restrictions = ('feedback_required', 'checkpoint_required', 'challenge_required', 'login_required')
    for node in browserpages.objects(data):
        for key in ('message', 'error_type', 'code'):
            if node.get(key) in restrictions:
                return node[key]
        for key in ('checkpoint_url', 'challenge_url'):
            if node.get(key):
                return key
    if isinstance(data, dict) and not (submitted and data.get('two_factor_required') is True):
        if data.get('status') == 'fail' or data.get('authenticated') is False:
            return 'account response rejected'
    return None


def _media_url(url):
    try:
        parsed = urlsplit(url)
        trusted = (parsed.scheme == 'https' and parsed.username is None and parsed.password is None
                   and parsed.port in (443, None)
                   and (parsed.hostname or '').endswith(('.cdninstagram.com', '.fbcdn.net')))
    except ValueError:
        return False
    return trusted and not {'bytestart', 'byteend'}.intersection(parse_qs(parsed.query, keep_blank_values=True))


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


class _AccountGuard:
    def __init__(self, page, *, credential_entry=False, recover_429=False):
        self.page = page
        self.blocked = None
        self.rate_limits = [] if recover_429 else None
        self.requested = page.url
        self.redirect = self.redirect_source = None
        self.redirect_ready = False
        self.credential_entry = credential_entry
        self.expected_username = None
        self.verification_ids = None
        self.web_login = False
        self.inflight = set()
        self.activity = time.monotonic()
        self.submit_url = None
        self.submission = None
        self.submit_result = None
        self.safe_redirects = set()
        page.on('request', self.started)
        page.on('requestfinished', self.finished)
        page.on('requestfailed', self.failed)
        page.on('response', self.observe)
        page.on('framenavigated', self.navigated)
        if credential_entry:
            page.on('domcontentloaded', self.document_ready)
            page.context.route('**/*', self.route)

    def block(self, reason, url, **fields):
        if self.blocked is None:
            self.blocked = dict(reason=reason, url=browserpages.page_address(url), **fields)

    def route(self, route):
        req = route.request
        cross_origin = not _account_origin(req.url)
        safe_method = req.method in ('GET', 'HEAD', 'OPTIONS')
        if cross_origin and (not safe_method or req.is_navigation_request()):
            if not safe_method or req.frame == self.page.main_frame:
                self.block('cross-origin sensitive request', req.url, method=req.method)
            route.abort()
        elif _web_login_mutation(req) and (not self.web_login or self.submission != req):
            self.block('unexpected login submission', req.url, method=req.method)
            route.abort()
        else:
            route.continue_()

    def started(self, req):
        if not _account_data_origin(req.url) or req.resource_type not in ('document', 'xhr', 'fetch'):
            return
        self.activity = time.monotonic()
        self.inflight.add(req)
        expected = (_web_login_mutation(req) if self.web_login else
                    req.method == 'POST' and req.url == self.submit_url)
        if expected and req.frame == self.page.main_frame:
            if self.submission is not None:
                self.block('duplicate submission', req.url)
            else:
                self.submission = req

    def finished(self, req):
        if req not in self.inflight:
            return
        try:
            response = req.response()
            if response and response.ok:
                data = _account_reply(response)
                if rejection := _rejected_reply(data, submitted=req == self.submission):
                    self.block(rejection, req.url, status=response.status)
                if req == self.submission and req.resource_type in ('xhr', 'fetch'):
                    if isinstance(data, dict) and data.get('two_factor_required') is True:
                        self.submit_result = 'two-factor'
                    elif isinstance(data, dict) and (data.get('authenticated') is True or
                                                     (self.web_login and data.get('data') and not data.get('errors'))):
                        self.submit_result = 'verify-user'
                    else:
                        self.block('unconfirmed submission', req.url)
        except (ValueError, RecursionError, BrowserError) as err:
            self.block('cannot read account response', req.url, error=type(err).__name__)
        finally:
            self._retire(req)

    def _retire(self, req):
        self.inflight.discard(req)
        self.activity = time.monotonic()
        self.safe_redirects.discard(req)

    def failed(self, req):
        if req in self.inflight:
            editor_login_subframe = (
                not self.credential_entry and self.requested == _PROFILE_EDITOR and self.page.url == _PROFILE_EDITOR
                and req.resource_type == 'document' and req.method == 'GET' and req.failure == 'SEC_ERROR_UNKNOWN'
                and _account_origin(req.url) and urlsplit(req.url).path == '/accounts/login/'
                and req.frame != self.page.main_frame
            )
            if req not in self.safe_redirects and not editor_login_subframe:
                self.block('request failed', req.url, failure=req.failure, resource=req.resource_type)
            self._retire(req)

    def navigated(self, frame):
        if frame == self.page.main_frame and urlsplit(frame.url).scheme in ('http', 'https'):
            self.activity = time.monotonic()
            try:
                _check_account_url(frame.url)
            except LoginException:
                self.block('unexpected account navigation', frame.url)

    def observe(self, response):
        req = response.request
        if not _account_data_origin(response.url) or req.resource_type not in ('document', 'xhr', 'fetch'):
            return
        if response.status == 429 and self.rate_limits is not None:
            headers = response.headers
            self.rate_limits.append((browserpages.page_address(response.url), headers.get('retry-after'),
                                     headers.get('date')))
        elif response.status >= 400:
            self.block(f'HTTP {response.status}', response.url, status=response.status, resource=req.resource_type)
        elif (self.credential_entry and response.status in (301, 302, 303, 307, 308) and
              (req.method not in ('GET', 'HEAD', 'OPTIONS') or not req.is_navigation_request() or
               req.frame == self.page.main_frame)):
            location = response.headers.get('location')
            target = urljoin(response.url, location) if location else ''
            safe_get = req.method == 'GET' or (req.method == 'POST' and response.status in (301, 302, 303))
            if not _account_origin(target) or not safe_get:
                self.block('unsafe redirect', response.url, target=browserpages.page_address(target), status=response.status)
            elif req.is_navigation_request() and req.frame == self.page.main_frame:
                self.safe_redirects.add(req)
                self.redirect, self.redirect_source = target, req.url
                self.redirect_ready = False
                if req == self.submission:
                    self.submit_result = 'document'
        elif req == self.submission and response.ok and req.is_navigation_request():
            self.submit_result = 'document'

    def document_ready(self):
        if self.redirect and self.page.url.partition('#')[0] == self.redirect_source:
            self.redirect_ready = True

    def next_redirect(self, deadline):
        while not self.redirect_ready or self.inflight:
            self.check()
            if time.monotonic() >= deadline:
                raise LoginException('Account redirect did not settle; stopping.')
            self.page.wait_for_timeout(50)
        self.check()
        return self.redirect

    def check(self):
        if self.blocked:
            reason = f"Account request restricted or unsafe redirect: {self.blocked['reason']}; stopping."
            raise LoginException(browserpages.save_diagnostics(self.page, self.requested, reason, self.blocked))
        if self.rate_limits:
            _check_account_url(self.page.url)
            raise RateLimited(*self.rate_limits[0], additional=self.rate_limits[1:])

    def goto(self, url, millis):
        self.requested = url
        deadline = time.monotonic() + millis / 1000
        for _ in range(5):
            self.check()
            _check_account_url(url)
            self.redirect = None
            try:
                response = self.page.goto(url, wait_until='domcontentloaded', timeout=millis)
            except BrowserError:
                self.check()
                if not self.redirect:
                    raise
            else:
                self.check()
                if not self.redirect:
                    _check_account_response(response, self.page)
                    if not response.ok:
                        raise LoginException('Unsuccessful account page response.')
                    return
            url = self.next_redirect(deadline)
            millis = max(1, int((deadline - time.monotonic()) * 1000))
        raise LoginException('Too many redirects in account navigation.')

    def wait_result(self, probe, millis):
        deadline = time.monotonic() + millis / 1000
        candidate = None
        since = time.monotonic()
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(50)
            self.check()
            if self.redirect:
                target = self.next_redirect(deadline)
                self.goto(target, max(1, int((deadline - time.monotonic()) * 1000)))
                continue
            _check_account_url(self.page.url)
            if self.inflight:
                candidate = None
                continue
            generation = self.activity
            try:
                result = probe() if self.page.evaluate('document.readyState') == 'complete' else None
            except BrowserError as err:
                if 'Execution context was destroyed' not in str(err):
                    raise
                result = None
            self.check()
            if not result or self.inflight or self.activity != generation:
                candidate = None
            elif candidate != (generation, result):
                candidate, since = (generation, result), time.monotonic()
            elif time.monotonic() - since >= 0.5:
                return result
        raise LoginException('Account operation did not reach a confirmed result before timeout; stopping.')

    def username(self, millis):
        self.goto(_PROFILE_EDITOR, millis)

        def identity():
            path = urlsplit(self.page.url).path.rstrip('/')
            if path == '/accounts/login':
                return {'username': None}
            if path != urlsplit(_PROFILE_EDITOR).path.rstrip('/'):
                raise LoginException('Browser left the profile editor; stopping.')
            result = self.page.evaluate(_EDITOR_USERNAME, _PROFILE_EDITOR)
            return result if result and result.get('username') else None

        return self.wait_result(identity, min(millis, 10000))['username']

    def session_ids(self):
        return {c['value'] for c in self.page.context.cookies([browserpages.SITE]) if c['name'] == 'sessionid'
                and c['value']}

    def submit(self, field, value, *, first_step, pending, millis, web_button=None):
        self.wait_result(lambda: True, millis)
        previous_ids = self.session_ids()
        if first_step and self.page.locator(pending).first.is_visible():
            raise LoginException('Unexpected verification field before password submission.')
        with _checked_form(field):
            field.fill(value)
        self.submission = self.submit_result = None
        self.activity = time.monotonic()
        try:
            with _checked_form(field, submit_timeout=millis if web_button is None else None) as (action, button):
                self.check()
                self.web_login = web_button is not None
                self.submit_url = action
                if self.web_login:
                    if urlsplit(action).path.rstrip('/') != '/accounts/login':
                        raise LoginException('Unexpected destination for the web login form.')
                    web_button.click(timeout=millis, no_wait_after=True)
                elif button is None:
                    field.press('Enter', no_wait_after=True)
                else:
                    button.click(no_wait_after=True)

            def outcome():
                if self.submit_result is None:
                    return None
                if (first_step and self.web_login and self.submit_result == 'verify-user' and
                        urlsplit(self.page.url).path.rstrip('/') == '/auth_platform/codeentry'):
                    self.verification_ids = previous_ids
                    return 'browser-verification'
                if self.page.locator(pending).first.is_visible():
                    if first_step and self.submit_result in ('document', 'two-factor'):
                        return 'two-factor'
                elif self.submit_result in ('document', 'verify-user') and self.session_ids() - previous_ids:
                    return 'verify-user'
                return None

            return self.wait_result(outcome, millis)
        finally:
            self.submit_url = None
            self.web_login = False
            self.submission = self.submit_result = None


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


class _CollectionPage(ExitStack):
    def __init__(self, page, key):
        super().__init__()
        self.key, self.page = key, page
        self.observation = self.scope = None
        self.callback(page.close)

    def check(self):
        if self.observation is not None:
            _, _, check = self.observation
            with browserpages.abort_diagnostics(self.page, self.key[1]):
                check()


class _SessionTabs:
    def __init__(self):
        self.key = self.context = self.view = self.media = self.collection = None

    def release(self, token=None):
        current = self.collection
        if current is not None and (token is None or current.key[0] is token):
            self.collection = None
            current.close()

    def close(self):
        context = self.context
        self.key = self.context = self.view = self.media = None
        try:
            self.release()
        finally:
            if context is not None and not context.is_closed():
                context.close()

    @contextmanager
    def use(self, browser, key, *, cookies, media, collection, log, **options):
        try:
            if self.key != key or self.context is None or self.context.is_closed():
                self.close()
                self.context = browser.new_context(service_workers='block', **options)
                if log is not None:
                    log.attach(self.context, 'download')
                self.context.add_cookies(cookies)
                self.key = key
            if self.collection is not None:
                self.collection.check()
            if collection is not None:
                if self.collection is None or self.collection.key != collection or self.collection.page.is_closed():
                    self.release()
                    self.collection = _CollectionPage(self.context.new_page(), collection)
                yield self.collection.page
            elif media:
                if self.media is None or self.media.is_closed():
                    self.media = self.context.new_page()
                    self.media.route('**/*', lambda route: route.abort())
                yield self.media
            else:
                if self.view is None or self.view.is_closed():
                    self.view = self.context.new_page()
                yield self.view
            if self.collection is not None:
                self.collection.check()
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
        self.transport.close_session(self.session)


class CamoucatTransport:
    """One lazy, thread-confined browser per loader. Sessions share no browser storage."""

    def __init__(self, *, headless: bool):
        self.headless = headless
        self.request_log: RequestLog | None = None
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='instaloader-firefox')
        self._stack = ExitStack()
        self._browser = None
        self._pw = None
        self._login_stack = ExitStack()
        self._login_guard = None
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

    def _launch(self, *, credentials=False):
        try:
            binary = Path(launch_path(browser_dir())).resolve(strict=True)
            if self._pw is None:
                self._pw = self._stack.enter_context(sync_playwright())
                self._stack.callback(self._login_stack.close)
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('CAMOU_CONFIG', 'CAMOU_PREFS'))}
            env['CAMOU_CONFIG_1'] = '{"humanize":true}'
            prefs = {'network.http.redirection-limit': 0} if credentials else {}
            return self._pw.firefox.launch(executable_path=binary, env=env, firefox_user_prefs=prefs,
                                           headless=self.headless)
        except Exception as err:
            raise requests.ConnectionError('Cannot launch Camoucat. Install its system dependencies and run '
                                           '`python run.py --setup`.') from err

    def _get_browser(self):
        if self._browser is None or not self._browser.is_connected():
            self._tabs.close()
            self._browser = self._launch()
            self._stack.callback(self._browser.close)
            self._stack.callback(self._tabs.close)
        return self._browser

    def close_session(self, session):
        def close():
            if self._tabs.key is not None and self._tabs.key[0] is session:
                self._tabs.close()
        if self._worker is not None and self._browser is not None:
            self._worker.submit(close).result()

    def release_collection(self, token):
        if self._worker is not None and self._browser is not None:
            self._worker.submit(self._tabs.release, token).result()

    def _session_tab(self, session, user_agent, verify, proxy, *, media=False, collection=None):
        browser = self._get_browser()
        cookies = browser_cookie_records(session, browserpages.SITE)
        key = (session, cookies, proxy, verify, user_agent)
        return self._tabs.use(browser, key, cookies=cookies, media=media, collection=collection, log=self.request_log,
                              proxy=_proxy(proxy), locale='en-US', ignore_https_errors=not verify, user_agent=user_agent)

    @contextmanager
    def _grid_deadline(self, collection, path, scroll, timeout):
        if collection is None:
            yield
            return
        browser = self._get_browser()
        limit = timeout if timeout > 0 else 300
        reason = f'Grid batch on {path} exceeded {limit:g}s; listing incomplete.'
        closing_task = None

        def expire():
            nonlocal closing_task
            closing_task = browser._loop.create_task(browser._impl_obj.close(reason=reason))

        async def join_close():
            await closing_task

        deadline = browser._loop.call_later(limit, expire)
        notice = (browser._loop.call_later(min(30, limit / 2), scroll.report_wait, path)
                  if isinstance(scroll, browserpages._GridBatch) else None)
        try:
            yield
        except (BrowserError, BadResponseException):
            if closing_task is None:
                raise
        finally:
            deadline.cancel()
            if notice is not None:
                notice.cancel()
            if closing_task is not None:
                browser._sync(join_close())
        if closing_task is not None:
            raise BadResponseException(reason)

    def visit(self, session, path, select, scroll, viewer, timeout, fatal_codes, panel, collection=None):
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
            key = (collection, path, panel) if collection is not None else None
            with self._grid_deadline(collection, path, scroll, timeout), \
                    self._session_tab(session, user_agent, settings['verify'], proxy, collection=key) as page:
                result = browserpages.read_view(page, path, select, scroll, viewer, int(timeout * 1000),
                                                fatal_codes, panel, self._tabs.collection if key else None)
                if key is None:
                    page.goto('about:blank', wait_until='commit', timeout=int(timeout * 1000))
                elif not result.paused:
                    self._tabs.release(collection)
                _sync_site_cookies(session, self._tabs.context.cookies())
                updated = session.prepare_request(requests.Request('GET', request.url))
                self._tabs.key = (session, list(_cookies(updated)), proxy, settings['verify'], user_agent)
            return result

        try:
            return self._worker.submit(navigate).result()
        except BrowserError as err:
            raise BadResponseException('Could not read the requested browser page.') from err

    def _reset_login(self):
        self._login_guard = None
        self._login_stack.close()

    def _verified_account(self, guard, millis):
        name = guard.username(millis)
        if not name or (guard.expected_username is not None and name.lower() != guard.expected_username.lower()):
            raise LoginException('Browser did not confirm the expected signed-in username.')
        return name, cookie_jar_from_browser(guard.page.context.cookies())

    def sign_in(self, username, password=None, code=None, timeout=300):
        def run():
            millis = min(int(timeout * 1000), 30000) if timeout else 30000
            pending = 'input:is([autocomplete=one-time-code], [name=verificationCode]):visible'
            page = guard = web_button = None
            step = 'opening the login page'
            try:
                if code is None:
                    self._reset_login()
                    browser = self._login_stack.enter_context(closing(self._launch(credentials=True)))
                    login_url = browserpages.SITE + '/accounts/login/'
                    proxy = select_proxy(login_url, get_environ_proxies(login_url))
                    ctx = self._login_stack.enter_context(closing(browser.new_context(
                        locale='en-US', service_workers='block', proxy=_proxy(proxy))))
                    if self.request_log is not None:
                        self.request_log.attach(ctx, 'login')
                    page = ctx.new_page()
                    page.set_default_timeout(millis)
                    guard = _AccountGuard(page, credential_entry=True)
                    self._login_guard = guard
                    guard.goto(login_url, millis)
                    if urlsplit(page.url).path.rstrip('/') != '/accounts/login':
                        raise LoginException('Browser did not display the login form.')
                    step = 'locating the account and password fields'
                    account = page.locator('input:is([autocomplete=username], [name=username], [name=email]):visible')
                    field = page.locator('input[type=password]:visible')
                    with _checked_form(account) as (account_action, _), _checked_form(field) as (action, _):
                        account_handle = account.element_handle()
                        try:
                            same_form = field.evaluate('(password, login) => password.form === login.form',
                                                       account_handle)
                        finally:
                            account_handle.dispose()
                        if not same_form or account_action != action:
                            raise LoginException('Cannot confirm both credentials belong to the same login form.')
                        guard.check()
                        if account.get_attribute('name') == 'email' and field.get_attribute('name') == 'pass':
                            form = field.locator('xpath=ancestor::form[1]')
                            candidate = form.get_by_role('button', name=re.compile(r'^log in$', re.I))
                            if candidate.count() == 1:
                                if urlsplit(action).path.rstrip('/') != '/accounts/login':
                                    raise LoginException('Unexpected destination for the web login form.')
                                web_button = candidate
                                guard.expected_username = username
                        step = 'entering the account name'
                        account.fill('')
                        account.press_sequentially(username, delay=50)
                else:
                    guard = self._login_guard
                    if guard is None:
                        raise LoginException('No two-factor login in progress.')
                    page = guard.page
                    _check_account_url(page.url)
                    if guard.verification_ids is not None:
                        raise BrowserVerificationRequiredException('Complete Instagram verification in the browser window.')
                    field = page.locator(pending).first
                step = 'submitting the login form' if code is None else 'submitting the verification code'
                outcome = guard.submit(field, password if code is None else code, first_step=code is None,
                                       pending=pending, millis=millis, web_button=web_button)
                if outcome == 'browser-verification':
                    if self.headless:
                        raise LoginException('Instagram needs verification in the browser. Rerun with --headless false.')
                    raise BrowserVerificationRequiredException('Complete Instagram verification in the browser window.')
                if outcome == 'two-factor':
                    raise TwoFactorAuthRequiredException('Enter the code requested by the browser login form.')
                step = 'confirming the signed-in username'
                result = self._verified_account(guard, millis)
            except TwoFactorAuthRequiredException:
                raise
            except BrowserError as err:
                try:
                    reason = f'Browser login failed while {step} ({type(err).__name__}).'
                    if guard is not None:
                        guard.check()
                        reason = browserpages.save_diagnostics(page, guard.requested, reason,
                                                               {'stage': step, 'error': type(err).__name__})
                    raise LoginException(reason) from err
                finally:
                    self._reset_login()
            except LoginException as err:
                try:
                    if guard is not None and ' Diagnostics: ' not in str(err):
                        err.args = (browserpages.save_diagnostics(page, guard.requested, str(err), {'stage': step}),)
                    raise
                finally:
                    self._reset_login()
            except BaseException:
                self._reset_login()
                raise
            self._reset_login()
            return result

        try:
            return self._worker.submit(run).result()
        except BrowserError as err:
            raise LoginException('Browser login did not complete; use a manually authenticated session.') from err

    def finish_browser_login(self, timeout):
        def run():
            guard = self._login_guard
            if guard is None or guard.verification_ids is None:
                raise LoginException('No browser verification in progress.')
            try:
                guard.wait_result(lambda: guard.session_ids() - guard.verification_ids, int(timeout * 1000))
                return self._verified_account(guard, 30000)
            finally:
                self._reset_login()

        try:
            return self._worker.submit(run).result()
        except BrowserError as err:
            raise LoginException('Browser verification did not complete; use a manually authenticated session.') from err

    def editor_username(self, session, timeout, *, recover_429=False):
        request = session.prepare_request(requests.Request('GET', _PROFILE_EDITOR))
        cookies = list(_cookies(request))
        if not any(c['name'] == 'sessionid' and c['value'] for c in cookies):
            return None
        settings = session.merge_environment_settings(_PROFILE_EDITOR, {}, False, None, None)
        if settings['cert'] or isinstance(settings['verify'], str):
            raise requests.exceptions.SSLError('Use the Firefox trust store for custom certificates.')
        if self._worker is None:
            raise requests.ConnectionError('Camoucat transport has been closed')
        proxy = select_proxy(_PROFILE_EDITOR, settings['proxies'])
        try:
            name, updated = self._worker.submit(self._read_editor, cookies, timeout, request.headers.get('User-Agent'),
                                                settings['verify'], proxy, recover_429).result()
            _sync_site_cookies(session, updated)
            return name
        except BrowserError as err:
            raise LoginException('Unable to verify the account page; stopping.') from err

    def _read_editor(self, cookies, timeout, user_agent, verify, proxy, recover_429):
        with closing(self._get_browser().new_context(user_agent=user_agent, ignore_https_errors=not verify,
                                                      proxy=_proxy(proxy), service_workers='block')) as context:
            if self.request_log is not None:
                self.request_log.attach(context, 'session_check')
            context.add_cookies(cookies)
            guard = _AccountGuard(context.new_page(), recover_429=recover_429)
            with browserpages.abort_diagnostics(guard.page, _PROFILE_EDITOR):
                name = guard.username(int(timeout * 1000) if timeout else 30000)
            return name, context.cookies()

    def send(self, session, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if request.method not in ('GET', 'HEAD') or not _media_url(request.url):
            raise InvalidArgumentException('Only direct media URLs may use the download transport.')
        if cert or isinstance(verify, str):
            raise requests.exceptions.SSLError('Use the Firefox trust store for custom certificates.')
        if isinstance(timeout, tuple):
            timeout = timeout[1] or timeout[0]
        if self._worker is None:
            raise requests.ConnectionError('Camoucat transport has been closed')
        try:
            proxy = select_proxy(request.url, proxies)
            return self._worker.submit(self._send, session, request, stream, timeout, verify, proxy).result()
        except BrowserTimeout as err:
            raise requests.Timeout('Camoucat request timed out', request=request) from err
        except BrowserError as err:
            if 'TimeoutError' in str(err):
                raise requests.Timeout('Camoucat request timed out', request=request) from err
            raise requests.ConnectionError('Camoucat network request failed', request=request) from err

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
                    route.fulfill(content_type='text/html', headers={'Referrer-Policy': 'no-referrer'},
                                  body='<!doctype html><link rel="icon" href="data:,">')
                elif (route.request.resource_type == 'fetch' and route.request.method == request.method and
                      route.request.url == request.url.split('#')[0]):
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
            # pylint: disable-next=consider-using-with
            raw = SpooledTemporaryFile(max_size=1024 * 1024) if stream else BytesIO()
            try:
                while (chunk := reader.evaluate(_READ)) is not None:
                    raw.write(base64.b64decode(chunk))
                raw.seek(0)
                response.raw = _ResponseBody(raw)
                cookie_source = SimpleNamespace(_original_response=SimpleNamespace(msg=msg))
                extract_cookies_to_jar(response.cookies, request, cookie_source)
                return response
            except BaseException:
                raw.close()
                raise
