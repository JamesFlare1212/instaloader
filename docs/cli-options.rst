.. _command-line-options:

Command Line Options
====================

Instaloader is invoked with::

   $ instaloader [options] target [target ...]

See :ref:`what-to-download` for examples of targets.

To get a list of all flags, their abbreviations and
their descriptions, you may also run::

   instaloader --help

Targets
^^^^^^^

Specify a list of targets. For each of these, Instaloader creates a folder and
stores all posts along with the pictures' captions there.

.. include:: basic-usage.rst
   :start-after: targets-start
   :end-before: targets-end

- ``filename.json[.xz]``
   Re-download the stored Post or StoryItem. Profile JSON files are not download targets.

- ``+args.txt``
   Read targets (and options) from given text file. See :option:`+args.txt`.

What to Download of each Post
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. option:: --no-pictures

   Do not download post pictures. Cannot be used together with
   :option:`--fast-update`. Implies :option:`--no-video-thumbnails`, does not
   imply :option:`--no-videos`.

   .. versionadded:: 4.1

.. option:: --no-videos, -V

   Do not download videos.

.. option:: --no-video-thumbnails

   Do not download thumbnails of videos.

.. option:: --geotags, -G

   Save the location name from the post metadata, with a Google Maps link
   when coordinates are present. The CLI warns if used without :ref:`login<login>`.

.. option:: --comments, -C

   Download and update comments exposed by the post page. Disabled by default.

.. option:: --no-captions

   Do not create txt files.

.. option:: --post-metadata-txt

   Template to write in txt file for each Post. See :ref:`metadata-text-files`.

.. option:: --storyitem-metadata-txt

   Template to write in txt file for each StoryItem. See
   :ref:`metadata-text-files`.

.. option:: --slide

   Download only selected images of a sidecar. You can select single images using their
   index in the sidecar starting with the leftmost or you can specify a range of images
   with the following syntax: ``start_index-end_index``. Example:
   ``--slide 1`` will select only the first image, ``--slide last`` only the last one and ``--slide 1-3`` will select only
   the first three images.

   .. versionadded:: 4.6

.. option:: --no-metadata-json

   Do not create a JSON file containing the metadata of each post.

.. option:: --no-compress-json

   Do not xz compress JSON files, rather create pretty formatted JSONs.

What to Download of each Profile
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. option:: --no-posts

   Do not download regular posts.

   .. versionadded:: 4.1

.. option:: --no-profile-pic

   Do not download profile picture.

.. option:: --stories, -s

   Also download stories of each profile that is downloaded. Requires
   :ref:`login<login>`.

.. option:: --highlights

   Also download highlights of each profile that is downloaded. Requires
   :ref:`login<login>`.

   .. versionadded:: 4.1

.. option:: --tagged

   Also download posts where each profile is tagged.

   .. versionadded:: 4.1

.. option:: --reels

   Also download Reels videos.

   .. versionadded:: 4.14

.. option:: --igtv

   Also download IGTV videos.

   .. versionadded:: 4.3

Which Posts to Download
^^^^^^^^^^^^^^^^^^^^^^^

.. option:: --fast-update, -F

   Stop a download loop at an already-downloaded item. For regular profile
   posts and Reels, the first three posts may be pinned and do not trigger a stop.

.. option:: --latest-stamps [STAMPSFILE]

   Works similarly to :option:`--fast-update`, but instead of relying on already
   downloaded media, the time each profile was downloaded is stored, and only
   media newer than the last download is fetched. This allows updating your
   personal Instagram archive while emptying the target directories.

   Applies to profile posts, stories, Reels, IGTV and tagged posts. The
   browser grid need not contain every historical post.

   Defaults to ``latest-stamps.ini`` in the same configuration directory as
   :option:`--sessionfile`.

   .. versionadded:: 4.8

.. option:: --post-filter filter, --only-if filter

   Expression that, if given, must evaluate to True for each post to be
   downloaded.  Must be a syntactically valid Python expression. Variables are
   evaluated to :class:`instaloader.Post` attributes.  Example:
   ``--post-filter=viewer_has_liked``. See :ref:`filter-posts` for more
   examples.

.. option:: --storyitem-filter filter

   Expression that, if given, must evaluate to True for each storyitem to be
   downloaded.  Must be a syntactically valid Python expression. Variables are
   evaluated to :class:`instaloader.StoryItem` attributes.
   See :ref:`filter-posts` for more examples.

.. option:: --count COUNT, -c

   Do not attempt to download more than COUNT posts.  Applies to
   ``#hashtag``, ``%location_id``, ``:feed``, and ``:saved``.

.. _login:

Login (Download Private Profiles)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Instaloader can login to Instagram. This allows downloading private
profiles. To login, pass the :option:`--login` option. Your session cookie (not your
password!) will be saved to a local file to be reused next time you want
Instaloader to login.

Instead of :option:`--login`, it is possible to use
:option:`--load-cookies` to import a session from a browser.

.. option:: --login YOUR-USERNAME, -l YOUR-USERNAME

   Login name (profile name) for your Instagram account.

.. option:: --load-cookies BROWSER-NAME, -b BROWSER-NAME

   Load Instagram session cookies from a browser instead of using Instaloader's own login mechanism.
   This method requires the `browser_cookie3 <https://github.com/borisbabic/browser_cookie3>`__ library.
   By default, cookies are loaded from the browser's main profile, but you can specify a custom cookie file using :option:`--cookiefile`.

   Since :option:`--load-cookies` and :option:`--login` are alternative ways to acquire a session, they cannot be used together.

   Supported browsers: Brave, Chrome, Chromium, Edge, Firefox, LibreWolf, Opera, Opera_GX, Safari, and Vivaldi.

   Once logged in via browser cookies, Instaloader saves the session, allowing you to use :option:`--login` in subsequent runs.

   .. versionadded:: 4.11

.. option:: --cookiefile COOKIE-FILE, -B COOKIE-FILE

   Specifies a cookie file path for :option:`--load-cookies` to load cookies from a particular browser profile.
   Without :option:`--load-cookies` it has no effect.

   .. versionadded:: 4.11

.. option:: --sessionfile SESSIONFILE, -f SESSIONFILE

   Path for loading and storing session cookies. The default filename is
   ``session-YOUR-USERNAME`` in ``$XDG_CONFIG_HOME/instaloader`` (normally
   ``~/.config/instaloader``) or ``%LOCALAPPDATA%\Instaloader`` on Windows.

.. option:: --password YOUR-PASSWORD, -p YOUR-PASSWORD

   Password for your Instagram account.  Without this option, you'll be prompted
   for your password interactively if there is not yet a valid session file.

   .. warning:: Using :option:`--password` option is discouraged for security
      reasons.  Enter your password interactively when asked, or use the
      sessionfile feature (:option:`--sessionfile` to customize path).

How to Download
^^^^^^^^^^^^^^^

.. option:: --dirname-pattern DIRNAME_PATTERN

   Name of directory where to store posts. ``{profile}`` is replaced by the
   profile name, ``{target}`` is replaced by the target you specified, i.e.
   either ``:feed``, ``#hashtag`` or the profile name. Defaults to ``{target}``.
   See :ref:`filename-specification`.

.. option:: --filename-pattern FILENAME_PATTERN

   Prefix of filenames for posts and stories, relative to the directory given with
   :option:`--dirname-pattern`. ``{profile}`` is replaced by the profile name,
   ``{target}`` is replaced by the target you specified, i.e.  either ``:feed``,
   ``#hashtag`` or the profile name. Defaults to ``{date_utc}_UTC``.
   See :ref:`filename-specification` for a list of supported tokens.

.. option:: --title-pattern TITLE_PATTERN

   Prefix of filenames for profile pics, hashtag profile pics, and highlight
   covers, relative to the directory given with :option:`--dirname-pattern`.
   Defaults to ``{date_utc}_UTC_{typename}`` if :option:`--dirname-pattern`
   contains ``{target}`` or ``{profile}``, otherwise defaults to
   ``{target}_{date_utc}_UTC_{typename}``.
   See :ref:`filename-specification` for a list of supported tokens.

   .. versionadded:: 4.8

.. option:: --sanitize-paths

   Force sanitization of paths so that the resulting file and directory names
   are valid on both Windows and Unix.

   .. versionadded:: 4.9

.. option:: --resume-prefix prefix

   For many targets, Instaloader is capable of resuming a previously-aborted
   download loop.  To do so, it creates a JSON file within the target directory
   when interrupted.  This option controls the prefix for filenames that are
   used to save the information to resume an interrupted download.  The default
   prefix is ``iterator``.

   Resuming an interrupted download is supported for the following targets:
    - Profile posts,
    - Profile Reels (:option:`--reels`) and IGTV posts (:option:`--igtv`),
    - Profile tagged posts (:option:`--tagged`),
    - Saved posts (``:saved``),
    - Hashtags.

   This feature is enabled by default for targets where it is supported;
   :option:`--resume-prefix` only changes the name of the iterator files.

   To turn this feature off, use :option:`--no-resume`.

   JSON files with resume information are always compressed, regardless of
   :option:`--no-compress-json`.

   .. versionadded:: 4.5

.. option:: --no-resume

   Do not resume a previously-aborted download iteration, and do not save such
   information when interrupted.

   .. versionadded:: 4.5

.. option:: --headless

   Run Camoufox without a visible window for browsing, login and downloads.
   Overrides ``INSTALOADER_CAMOUFOX_HEADED=1`` for this run.

.. option:: --user-agent USER_AGENT

   Override the user agent. By default Camoufox uses its native Firefox user agent.

.. option:: --max-connection-attempts N

   Maximum attempts for retryable media transfers. Defaults to ``3``. During a
   retry, press :kbd:`Control-c` to skip the transfer.

.. option:: --request-timeout N

   Seconds to wait before timing out a connection request. Defaults to 300.

   .. versionadded:: 4.3

   .. versionchanged:: 4.6
      Enabled this option by default with a timeout of 300 seconds.

.. option:: --abort-on STATUS_CODE_LIST

   Comma-separated list of HTTP status codes that cause Instaloader to abort,
   bypassing all retry logic.

   For example, with ``--abort-on=302,400,429``, Instaloader will stop if a
   request is responded with a 302 redirect, a Bad Request error, or a Too Many
   Requests error.

   .. versionadded:: 4.7

.. option:: --no-iphone

   Accepted for compatibility. The browser backend never calls the mobile API.

   .. versionadded:: 4.8

Miscellaneous Options
^^^^^^^^^^^^^^^^^^^^^

.. option:: --quiet, -q

   Disable user interaction, i.e. do not print messages (except errors) and fail
   if login credentials are needed but not given.
   This is handy for running :ref:`instaloader-as-cronjob`.

.. option:: +args.txt

   Read arguments from file `args.txt`, a shortcut to provide arguments from
   file rather than command-line. This provides a convenient way to hide login
   info from CLI, and can also be used to simplify management of long arguments.
   You can provide more than one file at once, e.g.: ``+args1.txt +args2.txt``.

   .. note::

      Text file should separate arguments with line breaks.

   `args.txt` example::

      --login=MYUSERNAME
      --password=MYPASSWORD
      --fast-update
      profile1
      profile2

   .. versionadded:: 4.1
