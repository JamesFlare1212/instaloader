.. _install:

Install Instaloader (Camoufox branch)
=====================================

Install from this checkout in a Python virtual environment. The upstream PyPI,
AUR and standalone releases do not include this backend::

    python -m pip install .
    python -m camoufox fetch
    instaloader --version

Both Playwright and Camoufox Firefox must support your platform. The browser is
installed separately for each user. On Linux, install its system dependencies
with ``python -m playwright install-deps firefox``. For ``--load-cookies``,
install the optional ``browser_cookie3`` extra.

**Browser session.** The CLI and Python API use the same Firefox transport. Set
``INSTALOADER_CAMOUFOX_HEADED=1`` (PowerShell:
``$env:INSTALOADER_CAMOUFOX_HEADED = "1"``) to show its windows; unset it to
run headless. Pass :option:`--headless` to force headless mode for one run
without changing the environment. Visibility does not affect access. Use a context manager or call
``close()`` when finished. The content and media tabs share one browser context
per active session; anonymous sessions are separate. The content tab returns to
a blank page after a visit. Changing session or connection settings can replace
the tabs.

**Login and verification.** Password and 2FA entry use a temporary browser with
automatic redirects disabled. Before filling a form and again before submitting,
the browser checks the active button's destination (or the form action if there
is no button). A same-origin redirect may be followed with a fresh GET, never by
replaying the credential POST. Only the completed submission to that destination
can advance login. An XHR/fetch response must confirm authentication or request
2FA; a 200, an unrelated request, a pre-existing cookie or an optimistic UI
change is not confirmation. For an unsupported form, import a manually
authenticated session instead of retrying.

``test_login()`` reads the username from the profile editor after observed
navigation, XHR and fetch requests finish and the identity stays stable. A
verification denial takes precedence, even with HTTP 200. An absent session or
a confirmed login page returns ``None``; a restriction or unresolved check stops
login. Cookie rotations and deletions are synchronized to the current session.
This verifies account identity, not access to other pages.

**Cookies and media.** New session files retain the legacy name/value record
and append cookie scope. A bare legacy dictionary is restored only for HTTPS on
``www.instagram.com``. Import cookies from the browser to preserve available
domain, path and expiry attributes. Firefox sends only cookies applicable to
each media GET or HEAD; CDN cookies are not exported to Instagram session files.
Archive tabs retain normal redirect behavior, subject to the same media
destination checks on each hop. The media tab streams from a locally fulfilled
document at the media origin without sending its address as a Referer. No
Instagram Referer is substituted. Streamed bodies above 1 MiB are spooled to a
temporary file. Firefox manages trust roots; Requests-style certificate paths
and client certificates are not supported.

**Collection limits.** The reader uses links, embedded data and responses to
requests the page itself makes. Low-level GraphQL and mobile API calls are not
supported. A stable grid bottom is not proof of historical completeness. For
Reels, a recognized profile tab bar without a Reels tab skips the collection
unless the page also shows a Reels link or reports clips. A redirected tab or
conflicting evidence is not a confirmed empty collection. Login, verification
and access restrictions stop the run; there is no anonymous retry. Opening the
Stories viewer **may mark a story as seen**.

Comments, replies, search and social lists are limited to what the page exposes.
A numeric profile ID requires a previously observed username; a story ID alone
is not a viewer URL. Segmented video is not assembled. Media filenames and JSON/XZ
formats are unchanged. Resume files store observed page links, not API cursors;
do not reuse a cursor from the old backend.

After installing the browser, run the regression tests against the loopback
fixture, not a live account::

    python -m unittest discover -s test -v
