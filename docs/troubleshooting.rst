.. _troubleshooting:

Troubleshooting
===============

.. highlight:: python

429 Too Many Requests
---------------------

HTTP 429 means Instagram refused the request. A 429 on an archive page or
media download stops the run. Increasing :option:`--max-connection-attempts`
does not retry a denied request.

Too many queries in the last time
---------------------------------

**"Too many queries in the last time"** is not an error. It is a notice that the
rate limit has almost been reached, according to Instaloader's own rate
accounting mechanism.

Instaloader allows to adjust the rate controlling behavior by overriding
:class:`instaloader.RateController`.

Private but not followed
------------------------

You have to follow a private account to access most of its associated
information.

Login error
-----------

:option:`--login` first checks an existing session. A restriction or an
unresolved verification step stops the check; it is not a prompt to submit
the password again. For an unsupported login flow, sign in manually in a
supported browser and use :option:`--load-cookies`. See :ref:`install` for
which login steps the browser backend can confirm.

The Firefox example (:example:`615_import_firefox_session.py`) imports
cookie names and values rather than their full scope:

.. literalinclude:: codesnippets/615_import_firefox_session.py

The script accepts an optional cookie database path (``-c``) and session
file path (``-f``).
