import json
import os
import pickle
import random
import shutil
import sys
import time
from weakref import WeakKeyDictionary
from contextlib import contextmanager
from functools import partial
from typing import Any, Callable, Dict, Iterator, List, Optional, Union

import requests
import requests.utils

from . import browserpages
from .camoufoxtransport import CamoufoxTransport, browser_cookie_records, cookie_jar_from_browser
from .exceptions import *


class _SessionReader(pickle.Unpickler):
    def find_class(self, module, name):
        raise pickle.UnpicklingError('Session files may not contain executable objects.')


_SESSION_SCOPE = b'\ninstaloader-cookie-scope-v1\n'


def default_user_agent() -> str:
    return ''


class InstaloaderContext:
    """Class providing methods for (error) logging and low-level communication with Instagram.

    It is not thought to be instantiated directly, rather :class:`Instaloader` instances maintain a context
    object.

    For logging, it provides :meth:`log`, :meth:`error`, :meth:`error_catcher`.

    Browser pages supply data; direct media downloads, session handling and rate control are shared by callers.

    Further, it provides methods for logging in and general session handles, which are used by that routines in
    class :class:`Instaloader`.
    """

    def __init__(self, sleep: bool = True, quiet: bool = False, user_agent: Optional[str] = None,
                 max_connection_attempts: int = 3, request_timeout: float = 300.0,
                 fatal_status_codes: Optional[List[int]] = None,
                 iphone_support: bool = True, *, headless: Optional[bool] = None):

        self.user_agent = user_agent if user_agent is not None else default_user_agent()
        self.request_timeout = request_timeout
        self.headless = os.environ.get('INSTALOADER_CAMOUFOX_HEADED') != '1' if headless is None else headless
        self._transport = CamoufoxTransport(headless=self.headless)
        self._session = self.get_anonymous_session()
        self.username: Optional[str] = None
        self.sleep = sleep
        self._next_page_at: WeakKeyDictionary[requests.Session, float] = WeakKeyDictionary()
        self.quiet = quiet
        self.max_connection_attempts = max_connection_attempts
        del iphone_support
        self.iphone_support = False

        self.error_log: List[str] = []


        self.raise_all_errors = False

        self.fatal_status_codes = fatal_status_codes or []

        self.profile_id_cache: Dict[int, Any] = dict()
        self._profile_grid = None
        self.collect_grid_media = False
        self.use_grid_media = False
        self.grid_needs_caption = True

    def remember_profile_grid(self, name, userid, view):
        self._profile_grid = (self._session, name, userid, view)

    def take_profile_grid(self, name, userid):
        seed = self._profile_grid
        if seed is not None and seed[:3] == (self._session, name, userid):
            self._profile_grid = None
            return seed[3]
        return None

    @contextmanager
    def anonymous_copy(self):
        session, username, cache = self._session, self.username, self.profile_id_cache
        self._session, self.username, self.profile_id_cache = self.get_anonymous_session(), None, {}
        try:
            yield self
        finally:
            self._session.close()
            self._session, self.username, self.profile_id_cache = session, username, cache

    @property
    def user_id(self) -> Optional[str]:
        """ID of the user this session is logged in as.

        Derived from the ``ds_user_id`` cookie of the current session, so it is set for every
        logged-in session, and ``None`` if not logged in."""
        return self._session.cookies.get_dict().get('ds_user_id') or None

    @user_id.setter
    def user_id(self, user_id: Optional[str]) -> None:
        if user_id != self.user_id:
            raise AttributeError("user_id cannot be set to a different value.")

    @property
    def is_logged_in(self) -> bool:
        """True, if this Instaloader instance is logged in."""
        return bool(self.username)

    def log(self, *msg, sep='', end='\n', flush=False):
        """Log a message to stdout that can be suppressed with --quiet."""
        if not self.quiet:
            print(*msg, sep=sep, end=end, flush=flush)

    def error(self, msg, repeat_at_end=True):
        """Log a non-fatal error message to stderr, which is repeated at program termination.

        :param msg: Message to be printed.
        :param repeat_at_end: Set to false if the message should be printed, but not repeated at program termination."""
        print(msg, file=sys.stderr)
        if repeat_at_end:
            self.error_log.append(msg)

    def __repr__(self):
        return f"<InstaloaderContext is_logged_in={self.is_logged_in}>"

    @property
    def has_stored_errors(self) -> bool:
        """Returns whether any error has been reported and stored to be repeated at program termination.

        .. versionadded: 4.12"""
        return bool(self.error_log)

    def close(self):
        """Print error log and close session"""
        if self.error_log and not self.quiet:
            print("\nErrors or warnings occurred:", file=sys.stderr)
            for err in self.error_log:
                print(err, file=sys.stderr)
        self._session.close()
        self._transport.shutdown()

    @contextmanager
    def error_catcher(self, extra_info: Optional[str] = None):
        """
        Context manager to catch, print and record InstaloaderExceptions.

        :param extra_info: String to prefix error message with."""
        try:
            yield
        except InstaloaderException as err:
            if extra_info:
                self.error('{}: {}'.format(extra_info, err))
            else:
                self.error('{}'.format(err))
            if self.raise_all_errors:
                raise

    def get_anonymous_session(self) -> requests.Session:
        session = self._transport.session()
        session.headers.clear()
        if self.user_agent:
            session.headers['User-Agent'] = self.user_agent
        session.request = partial(session.request, timeout=self.request_timeout)
        return session

    def save_session(self):
        """Not meant to be used directly, use :meth:`Instaloader.save_session`."""
        return requests.utils.dict_from_cookiejar(self._session.cookies)

    def update_cookies(self, cookie):
        """.. versionadded:: 4.11"""
        self._session.cookies.update(cookie)

    def load_session(self, username, sessiondata):
        session = self.get_anonymous_session()
        session.cookies.update(sessiondata)
        self._session.close()
        self._session = session
        self.profile_id_cache.clear()
        self._profile_grid = None
        self.username = username

    def save_session_to_file(self, sessionfile):
        """Not meant to be used directly, use :meth:`Instaloader.save_session_to_file`."""
        records = browser_cookie_records(self._session, browserpages.SITE)
        pickle.dump({c['name']: c['value'] for c in records}, sessionfile)
        sessionfile.write(_SESSION_SCOPE + json.dumps(records).encode('utf-8'))

    def load_session_from_file(self, username, sessionfile):
        """Not meant to be used directly, use :meth:`Instaloader.load_session_from_file`."""
        legacy = _SessionReader(sessionfile).load()
        if not isinstance(legacy, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                  for k, v in legacy.items()):
            raise InvalidArgumentException('Invalid session cookie dictionary.')
        suffix = sessionfile.read()
        if not suffix:
            self.load_session(username, legacy)
            return
        if not suffix.startswith(_SESSION_SCOPE):
            raise InvalidArgumentException('Unknown session cookie format.')
        try:
            records = json.loads(suffix[len(_SESSION_SCOPE):])
            jar = cookie_jar_from_browser(records)
        except (ValueError, TypeError, KeyError) as err:
            raise InvalidArgumentException('Invalid session cookie scope.') from err
        self.load_session(username, jar)

    def test_login(self) -> Optional[str]:
        """Not meant to be used directly, use :meth:`Instaloader.test_login`."""
        if not any(c.name == 'sessionid' and c.value and not c.is_expired() for c in self._session.cookies):
            return None
        try:
            return self._transport.editor_username(self._session, self.request_timeout)
        except (AbortDownloadException, ConnectionException, requests.RequestException) as err:
            raise LoginException('Unable to confirm the current session; stopping.') from err

    def login(self, user, passwd):
        self.load_session(*self._transport.sign_in(user, password=passwd, timeout=self.request_timeout))

    def two_factor_login(self, two_factor_code):
        self.load_session(*self._transport.sign_in(None, code=two_factor_code, timeout=self.request_timeout))

    def browser_session_guard(self):
        session, username = self._session, self.username

        def check():
            if session is not self._session or username != self.username:
                raise InvalidArgumentException('Cannot continue a browser grid in another session.')

        return check

    def release_collection(self, token):
        self._transport.release_collection(token)

    def browser_page(self, path, select=None, *, scroll=False, viewer=False, panel=None, collection=None):
        session = self._session
        if self.sleep and session in self._next_page_at:
            remaining = self._next_page_at[session] - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        try:
            return self._transport.visit(session, path, select, scroll, viewer,
                                         self.request_timeout, self.fatal_status_codes, panel, collection)
        finally:
            if self.sleep:
                self._next_page_at[session] = time.monotonic() + random.triangular(2, 6, 3)

    def do_sleep(self):
        """Pause before retrying a failed media transfer when sleep is enabled."""
        if self.sleep:
            time.sleep(min(1.0 + random.expovariate(0.6), 15.0))

    def _raise_for_download_status(self, resp: requests.Response) -> None:
        if resp.status_code in (401, 403, 429, *self.fatal_status_codes):
            raise AbortDownloadException(f'Access to media refused (HTTP {resp.status_code}); stopping.')
        if resp.status_code == 404:
            raise QueryReturnedNotFoundException('Media not found.')
        if resp.status_code != 200 or 'Content-Range' in resp.headers:
            raise BadResponseException(f'Incomplete media response (HTTP {resp.status_code}).')
        mime = resp.headers.get('Content-Type', '').lower()
        if not mime.startswith(('image/', 'video/', 'application/octet-stream')):
            raise BadResponseException('Browser received a non-media document instead of a download.')

    def get_json(self, path: str, params: Dict[str, Any], host: str = 'www.instagram.com',
                 session: Optional[requests.Session] = None,
                 response_headers: Optional[Dict[str, Any]] = None,
                 use_post: bool = False) -> Dict[str, Any]:
        raise InvalidArgumentException('Raw Instagram API queries are not supported by the browser backend.')

    def graphql_query(self, query_hash: str, variables: Dict[str, Any],
                      referer: Optional[str] = None) -> Dict[str, Any]:
        raise InvalidArgumentException('Raw Instagram API queries are not supported by the browser backend.')

    def doc_id_graphql_query(self, doc_id: str, variables: Dict[str, Any],
                             referer: Optional[str] = None, web_api: bool = False) -> Dict[str, Any]:
        raise InvalidArgumentException('Raw Instagram API queries are not supported by the browser backend.')

    def graphql_node_list(self, query_hash: str, query_variables: Dict[str, Any],
                          query_referer: Optional[str],
                          edge_extractor: Callable[[Dict[str, Any]], Dict[str, Any]],
                          _rhx_gis: Optional[str] = None,
                          first_data: Optional[Dict[str, Any]] = None) -> Iterator[Dict[str, Any]]:
        raise InvalidArgumentException('Raw Instagram API queries are not supported by the browser backend.')

    def get_iphone_json(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        raise InvalidArgumentException('Raw Instagram API queries are not supported by the browser backend.')

    def get_page_data(self, path: str) -> List[Dict[str, Any]]:
        view = self.browser_page('/' + path.lstrip('/'), lambda n: isinstance(n.get('__bbox'), dict))
        return [data for n in view.records if isinstance(result := n['__bbox'].get('result'), dict)
                and isinstance(data := result.get('data'), dict)]

    def write_raw(self, resp: Union[bytes, requests.Response], filename: str) -> None:
        """Write raw response data into a file.

        .. versionadded:: 4.2.1"""
        self.log(filename, end=' ', flush=True)
        with open(filename + '.temp', 'wb') as file:
            if isinstance(resp, requests.Response):
                shutil.copyfileobj(resp.raw, file)
            else:
                file.write(resp)
        os.replace(filename + '.temp', filename)

    def get_raw(self, url: str) -> requests.Response:
        """Downloads a file in the current browser session.

        This does not retry on its own; callers that need retrying are decorated with
        ``_retry_on_connection_error``.

        :raises QueryReturnedNotFoundException: When the server responds with a 404.
        :raises AbortDownloadException: When access is refused or a configured fatal status is returned.
        :raises BadResponseException: When the response is incomplete or not media.

        .. versionadded:: 4.2.1

        .. versionchanged:: 4.16
           Removed the `_attempt` parameter.
        """
        resp = self._session.get(url, stream=True)
        self._raise_for_download_status(resp)
        resp.raw.decode_content = True
        return resp

    def get_and_write_raw(self, url: str, filename: str) -> None:
        """Downloads and writes raw data from the current browser session into a file.

        Uses the same response checks as :meth:`get_raw`."""
        self.write_raw(self.get_raw(url), filename)

    def head(self, url: str, allow_redirects: bool = False) -> requests.Response:
        """HEAD a URL in the current browser session.

        Uses the same response checks as :meth:`get_raw`.

        .. versionadded:: 4.7.6
        """
        resp = self._session.head(url, allow_redirects=allow_redirects)
        self._raise_for_download_status(resp)
        return resp
