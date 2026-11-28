.. _install:

Install Instaloader (Camoufox branch)
=====================================

Install from this checkout, on a platform supported by both Playwright and the
Camoufox Firefox build. The upstream PyPI, AUR and standalone releases do not
include this transport. In a Python virtual environment run::

    python -m pip install .
    python -m camoufox fetch
    instaloader --version

On Linux, install the system libraries required by Playwright Firefox (see
``python -m playwright install-deps firefox``). The browser is a separate
per-user installation. Install the optional ``browser_cookie3`` extra to use
``--load-cookies``. The earlier experimental driver under ``research/`` is
not used by the package and its Firefox profile is not automatically imported.

The CLI and Python API use the same Camoufox transport. To show its Firefox
window during requests, set ``INSTALOADER_CAMOUFOX_HEADED=1`` before starting
Instaloader (in PowerShell: ``$env:INSTALOADER_CAMOUFOX_HEADED = "1"``).
This changes window visibility only. Both modes navigate the normal site UI.
Unset the variable to run headless. During an archive run the loader reuses a
content tab and a media tab in the same account's browser context rather than
opening a window per item. Camoufox may display them as separate windows. The content tab returns
to a blank page between visits so the previous page does not keep running.
Changing session or connection settings can replace a tab. Password and 2FA
entry use a temporary Camoufox process with automatic HTTP redirects disabled.
Same-origin form redirects that require a fresh GET are followed without the
password or code; redirects requiring POST replay are refused. To advance, the
browser must complete a POST to the effective destination of the submit button
it activates (or the form action if there is no button) and settle on the next
step. Buttons may start disabled: the destination is checked before filling,
then checked again after the selected button becomes enabled and before clicking.
An inactive button's alternative destination cannot confirm that POST.
For an XHR/fetch submission, the response must explicitly confirm authentication
or request two-factor verification; a generic HTTP 200 is insufficient.
A pre-existing session cookie, an optimistic UI change
or an unrelated successful request does not confirm a submission. If a form
uses an unidentifiable destination or an unsupported flow, import a manually
authenticated browser session rather than retrying. Archive tabs retain normal browser redirect behavior.
Closing the loader closes its tabs.

Legacy session files are readable. New session files keep the legacy name/value
record first for backward compatibility and append cookie scope information for
this backend. A bare legacy dictionary has no domain information; its cookies
are restored for HTTPS on ``www.instagram.com`` only. Prefer importing cookies
from the browser to retain their available domain, path and expiry attributes.
Media filenames and JSON/XZ containers are unchanged. New iterators freeze lists of observed page links, not server-side
cursors. Do not resume an old API cursor as a browser snapshot.
Use a context manager or call ``close()`` when finished with a loader. Cookies
are scoped to each logical session. Media GET and HEAD use the current session;
Firefox only sends cookies applicable to the destination. Instagram session
cookies are not copied into CDN requests, and CDN cookies are not exported into
Instagram session files. Explicitly anonymous sessions have their own context. Camoufox reads links, embedded page data, and responses to
requests made by the page itself. Requests provides the cookie jar and media
response interface, not an Instagram API client. Streamed downloads
are spooled to a temporary file above 1 MiB before being handed to the caller.
The download tab uses a locally fulfilled document at the media origin to stream
bytes. It is not an Instagram content page. Neither this internal navigation nor
its address as a Referer should reach the CDN: both the document and its fetches
use the ``no-referrer`` policy. No substitute Instagram Referer is manufactured.
Redirect hops are subject to the same media destination policy.

Trust roots are managed by Firefox; ``requests``-style certificate paths and
client-certificate overrides are not supported.

``test_login()`` opens the profile editor with the current session and reads the
signed-in username after the document has loaded and observed account-page
navigation, XHR and fetch requests have finished. Explicit verification denials
in those responses take precedence over a visible profile link, even with HTTP
200. The same identity must remain visible across a quiet interval before it
is returned. This describes that observation, not future checks. An absent session or a
confirmed login page returns ``None``. A restriction or a check that does not
settle within the timeout stops login rather than prompting for credentials.
There is no fallback to the legacy GraphQL login check. This verifies
account identity, not access to other endpoints. Cookie changes from this check
are synchronized back into the current session, including rotations and deletions.

The reader never sends hand-built GraphQL queries or calls the mobile API.
The corresponding low-level API methods reject calls. A redirect away from a
requested tab is not evidence of an empty collection. For Reels, a recognized,
rendered profile tab bar without the Reels tab skips that collection unless the
page also supplies a Reels link or explicitly reports clips. This describes the
visible profile, not an account's historical content. Incomplete or conflicting
evidence does not turn a redirected Reels request into a successful empty result. Login or verification
pages and access restrictions stop the run; there is no anonymous retry.
Opening the Stories viewer **may mark a story as seen**.

Only content the current browser session can observe is supported. Grids are
scrolled to a stable bottom, which is not a guarantee of historical completeness.
Comments and replies, search and social lists are limited to what the page
exposes. Numeric profile IDs can only be resolved after observing their username;
a story ID alone is not a viewer URL. Segmented video is not assembled. UI
changes and account restrictions can make an otherwise valid target unavailable.
Do not use live accounts for regression testing. After the browser is installed,
run the loopback transport and archive tests with::

    python -m unittest discover -s test -v
