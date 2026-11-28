import json
import os
import pickle
import random
import shutil
import sys
import textwrap
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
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
    return ''  # Let Firefox supply its native user agent.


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
                 rate_controller: Optional[Callable[["InstaloaderContext"], "RateController"]] = None,
                 fatal_status_codes: Optional[List[int]] = None,
                 iphone_support: bool = True):

        self.user_agent = user_agent if user_agent is not None else default_user_agent()
        self.request_timeout = request_timeout
        self._transport = CamoufoxTransport()
        self._session = self.get_anonymous_session()
        self.username: Optional[str] = None
        self.sleep = sleep
        self.quiet = quiet
        self.max_connection_attempts = max_connection_attempts
        del iphone_support  # Accepted for compatibility, never enables a mobile API.
        self.iphone_support = False

        # error log, filled with error() and printed at the end of Instaloader.main()
        self.error_log: List[str] = []

        self._rate_controller = rate_controller(self) if rate_controller is not None else RateController(self)

        # Can be set to True for testing, disables suppression of InstaloaderContext._error_catcher
        self.raise_all_errors = False

        # HTTP status codes that should cause an AbortDownloadException
        self.fatal_status_codes = fatal_status_codes or []

        # Cache profile from id (mapping from id to Profile)
        self.profile_id_cache: Dict[int, Any] = dict()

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
        # The setter is only provided for backwards-compatibility with pre-4.16.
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
        session.request = partial(session.request, timeout=self.request_timeout)  # type: ignore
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
        self.username = username

    def save_session_to_file(self, sessionfile):
        """Not meant to be used directly, use :meth:`Instaloader.save_session_to_file`."""
        records = browser_cookie_records(self._session, browserpages.SITE)
        # Upstream readers consume the first pickle only.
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
            self.do_sleep()
            self._rate_controller.wait_before_query('other')
            return self._transport.editor_username(self._session, self.request_timeout)
        except (AbortDownloadException, ConnectionException, requests.RequestException) as err:
            raise LoginException('Unable to confirm the current session; stopping.') from err

    def login(self, user, passwd):
        self.load_session(*self._transport.sign_in(user, password=passwd, timeout=self.request_timeout))

    def two_factor_login(self, two_factor_code):
        self.load_session(*self._transport.sign_in(None, code=two_factor_code, timeout=self.request_timeout))

    def browser_page(self, path, select=None, *, scroll=False, viewer=False, panel=None):
        self.do_sleep()
        self._rate_controller.wait_before_query('other')
        return self._transport.visit(self._session, path, select, scroll, viewer,
                                     self.request_timeout, self.fatal_status_codes, panel)

    def do_sleep(self):
        """Sleep a short time if self.sleep is set. Called before each request to instagram.com."""
        if self.sleep:
            time.sleep(min(random.expovariate(0.6), 15.0))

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
        :raises QueryReturnedForbiddenException: When the server responds with a 403.
        :raises ConnectionException: When download failed.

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

        :raises QueryReturnedNotFoundException: When the server responds with a 404.
        :raises QueryReturnedForbiddenException: When the server responds with a 403.
        :raises ConnectionException: When download repeatedly failed."""
        self.write_raw(self.get_raw(url), filename)

    def head(self, url: str, allow_redirects: bool = False) -> requests.Response:
        """HEAD a URL in the current browser session.

        :raises QueryReturnedNotFoundException: When the server responds with a 404.
        :raises QueryReturnedForbiddenException: When the server responds with a 403.
        :raises ConnectionException: When request failed.

        .. versionadded:: 4.7.6
        """
        resp = self._session.head(url, allow_redirects=allow_redirects)
        self._raise_for_download_status(resp)
        return resp


class RateController:
    """
    Class providing request tracking and rate controlling to stay within rate limits.

    It can be overridden to change Instaloader's behavior regarding rate limits, for example to raise a custom
    exception when the rate limit is hit::

       import instaloader

       class MyRateController(instaloader.RateController):
           def sleep(self, secs):
               raise MyCustomException()

       L = instaloader.Instaloader(rate_controller=lambda ctx: MyRateController(ctx))
    """

    def __init__(self, context: InstaloaderContext):
        self._context = context
        self._query_timestamps: Dict[str, List[float]] = dict()
        self._earliest_next_request_time = 0.0
        self._iphone_earliest_next_request_time = 0.0

    def sleep(self, secs: float):
        """Wait given number of seconds."""
        # Not static, to allow for the behavior of this method to depend on context-inherent properties, such as
        # whether we are logged in.
        time.sleep(secs)

    def _dump_query_timestamps(self, current_time: float, failed_query_type: str):
        windows = [10, 11, 20, 22, 30, 60]
        self._context.error("Number of requests within last {} minutes grouped by type:"
                            .format('/'.join(str(w) for w in windows)),
                            repeat_at_end=False)
        for query_type, times in self._query_timestamps.items():
            reqs_in_sliding_window = [sum(t > current_time - w * 60 for t in times) for w in windows]
            self._context.error(" {} {:>32}: {}".format(
                "*" if query_type == failed_query_type else " ",
                query_type,
                " ".join("{:4}".format(reqs) for reqs in reqs_in_sliding_window)
            ), repeat_at_end=False)

    def count_per_sliding_window(self, query_type: str) -> int:
        """Return how many requests of the given type can be done within a sliding window of 11 minutes.

        This is called by :meth:`RateController.query_waittime` and allows to simply customize wait times before queries
        at query_type granularity. Consider overriding :meth:`RateController.query_waittime` directly if you need more
        control."""
        # Not static, to allow for the count_per_sliding_window to depend on context-inherent properties, such as
        # whether we are logged in.
        return 75 if query_type == 'other' else 200

    def _reqs_in_sliding_window(self, query_type: Optional[str], current_time: float, window: float) -> List[float]:
        if query_type is not None:
            # timestamps of type query_type
            relevant_timestamps = self._query_timestamps[query_type]
        else:
            # all GraphQL queries, i.e. not 'iphone' or 'other'
            graphql_query_timestamps = filter(lambda tp: tp[0] not in ['iphone', 'other'],
                                              self._query_timestamps.items())
            relevant_timestamps = [t for times in (tp[1] for tp in graphql_query_timestamps) for t in times]
        return list(filter(lambda t: t > current_time - window, relevant_timestamps))

    def query_waittime(self, query_type: str, current_time: float, untracked_queries: bool = False) -> float:
        """Calculate time needed to wait before query can be executed."""
        per_type_sliding_window = 660
        iphone_sliding_window = 1800
        if query_type not in self._query_timestamps:
            self._query_timestamps[query_type] = []
        self._query_timestamps[query_type] = list(filter(lambda t: t > current_time - 60 * 60,
                                                         self._query_timestamps[query_type]))

        def per_type_next_request_time():
            reqs_in_sliding_window = self._reqs_in_sliding_window(query_type, current_time, per_type_sliding_window)
            if len(reqs_in_sliding_window) < self.count_per_sliding_window(query_type):
                return 0.0
            else:
                return min(reqs_in_sliding_window) + per_type_sliding_window + 6

        def gql_accumulated_next_request_time():
            if query_type in ['iphone', 'other']:
                return 0.0
            gql_accumulated_sliding_window = 600
            gql_accumulated_max_count = 275
            reqs_in_sliding_window = self._reqs_in_sliding_window(None, current_time, gql_accumulated_sliding_window)
            if len(reqs_in_sliding_window) < gql_accumulated_max_count:
                return 0.0
            else:
                return min(reqs_in_sliding_window) + gql_accumulated_sliding_window

        def untracked_next_request_time():
            if untracked_queries:
                if query_type == "iphone":
                    reqs_in_sliding_window = self._reqs_in_sliding_window(query_type, current_time,
                                                                          iphone_sliding_window)
                    self._iphone_earliest_next_request_time = min(reqs_in_sliding_window) + iphone_sliding_window + 18
                else:
                    reqs_in_sliding_window = self._reqs_in_sliding_window(query_type, current_time,
                                                                          per_type_sliding_window)
                    self._earliest_next_request_time = min(reqs_in_sliding_window) + per_type_sliding_window + 6
            return max(self._iphone_earliest_next_request_time, self._earliest_next_request_time)

        def iphone_next_request():
            if query_type == "iphone":
                reqs_in_sliding_window = self._reqs_in_sliding_window(query_type, current_time, iphone_sliding_window)
                if len(reqs_in_sliding_window) >= 199:
                    return min(reqs_in_sliding_window) + iphone_sliding_window + 18
            return 0.0

        return max(0.0,
                   max(
                       per_type_next_request_time(),
                       gql_accumulated_next_request_time(),
                       untracked_next_request_time(),
                       iphone_next_request(),
                   ) - current_time)

    def wait_before_query(self, query_type: str) -> None:
        """This method is called before a query to Instagram.

        It calls :meth:`RateController.query_waittime` to determine the time needed to wait and then calls
        :meth:`RateController.sleep` to wait until the request can be made."""
        waittime = self.query_waittime(query_type, time.monotonic(), False)
        assert waittime >= 0
        if waittime > 15:
            formatted_waittime = ("{} seconds".format(round(waittime)) if waittime <= 666 else
                                  "{} minutes".format(round(waittime / 60)))
            self._context.log("\nToo many queries in the last time. Need to wait {}, until {:%H:%M}."
                              .format(formatted_waittime, datetime.now() + timedelta(seconds=waittime)))
        if waittime > 0:
            self.sleep(waittime)
        if query_type not in self._query_timestamps:
            self._query_timestamps[query_type] = [time.monotonic()]
        else:
            self._query_timestamps[query_type].append(time.monotonic())

    def handle_429(self, query_type: str) -> None:
        """This method is called to handle a 429 Too Many Requests response.

        It calls :meth:`RateController.query_waittime` to determine the time needed to wait and then calls
        :meth:`RateController.sleep` to wait until we can repeat the same request."""
        current_time = time.monotonic()
        waittime = self.query_waittime(query_type, current_time, True)
        assert waittime >= 0
        self._dump_query_timestamps(current_time, query_type)
        text_for_429 = ("Instagram responded with HTTP error \"429 - Too Many Requests\". Please do not run multiple "
                        "instances of Instaloader in parallel or within short sequence. Also, do not use any Instagram "
                        "App while Instaloader is running.")
        self._context.error(textwrap.fill(text_for_429), repeat_at_end=False)
        if waittime > 1.5:
            formatted_waittime = ("{} seconds".format(round(waittime)) if waittime <= 666 else
                                  "{} minutes".format(round(waittime / 60)))
            self._context.error("The request will be retried in {}, at {:%H:%M}."
                                .format(formatted_waittime, datetime.now() + timedelta(seconds=waittime)),
                                repeat_at_end=False)
        if waittime > 0:
            self.sleep(waittime)
