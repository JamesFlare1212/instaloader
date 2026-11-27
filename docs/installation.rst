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
This changes window visibility only; it does not log you in, open the site UI
or change which endpoints are requested. Unset the variable to run headless.

Existing Instaloader session files, filenames, metadata and resume files keep
their original formats.
Use a context manager or call ``close()`` when finished with a loader. Cookies
are scoped to each logical session; anonymous media requests never borrow the
login session. Firefox performs the HTTP exchange; Requests prepares requests,
handles redirects and provides the existing response API. Streamed downloads
are spooled to a temporary file above 1 MiB before being handed to the caller.
Trust roots are managed by Firefox; ``requests``-style certificate paths and
client-certificate overrides are not supported.

``test_login()`` opens the profile editor with the current session and reads the
signed-in username from the page. It returns ``None`` if the username cannot be
confirmed; it does not retry with the legacy GraphQL login check. This verifies
account identity, not access to other endpoints.

Instagram permissions, the rate controller and abort conditions still apply. A different transport does not guarantee safe login,
access to any particular endpoint, or protection against account restrictions.
Do not use live accounts for regression testing. After the browser is installed,
run the loopback transport and archive tests with::

    python -m unittest discover -s test -v
