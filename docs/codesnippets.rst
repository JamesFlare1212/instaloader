.. _codesnippets:

Advanced Instaloader Examples
=============================

.. currentmodule:: instaloader

.. highlight:: python

.. contents::
   :backlinks: none

Here we present code examples that use the :ref:`python-module-instaloader` for
more advanced Instagram downloading or metadata mining than what is possible
with the Instaloader command line interface.

The scripts presented here can be downloaded from our source tree:
`instaloader/docs/codesnippets/ <https://github.com/instaloader/instaloader/tree/master/docs/codesnippets>`__

Download Posts in a Specific Period
-----------------------------------

To only download Instagram pictures (and metadata) that are within a specific
period, you can simply use :func:`~itertools.dropwhile` and
:func:`~itertools.takewhile` from :mod:`itertools` on a generator that returns
posts in **newest-first order**. :meth:`Profile.get_posts` follows the
visible grid; pinned or reordered posts can fall outside this assumption.

.. literalinclude:: codesnippets/121_since_until.py

See also :class:`Post`, :meth:`Instaloader.download_post`.

Discussed in :issue:`121`.

The code example with :func:`~itertools.dropwhile` and
:func:`~itertools.takewhile` makes the assumption that the post iterator returns
posts in exact chronological order.  As discussed in :issue:`666`, the following
approach fits for an **almost chronological order**, where up to *k* older posts
are inserted into an otherwise chronological order, such as a Hashtag feed.

.. literalinclude:: codesnippets/666_historical_hashtag_data.py

Likes of a Profile / Ghost Followers
------------------------------------

This compares visible followers with the users found in the visible likes
lists. Absence from those lists does not prove inactivity.

.. literalinclude:: codesnippets/120_ghost_followers.py

See also :meth:`Profile.get_posts`, :meth:`Post.get_likes`,
:meth:`Profile.get_followers`, :meth:`Instaloader.load_session_from_file`,
:meth:`Profile.from_username`.

Discussed in :issue:`120`.

Track Deleted Posts
-------------------

Compare locally saved posts with those visible on the profile grid. A post
listed as “Deleted” was not observed; the script cannot establish deletion.

.. literalinclude:: codesnippets/56_track_deleted.py

See also :func:`load_structure_from_file`, :meth:`Profile.from_username`,
:meth:`Profile.get_posts`, :class:`Post`.

Discussed in :issue:`56`.

Only one Post per User
----------------------

To download only the first observed post per user within a hashtag feed,
this snippet uses a :class:`set` that contains the users of whom a post has
already been downloaded. For each post, it checks whether the post's creator is
already contained in that set. If not, the post is downloaded from Instagram and
the user is added to that set.

.. literalinclude:: codesnippets/113_only_one_per_user.py

See also :class:`Post`, :meth:`Instaloader.download_post`,
:attr:`Post.owner_profile`, :class:`Profile`.

Discussed in :issue:`113`.

Top X Posts of User
-------------------

This ranks the posts returned by the profile grid by likes plus comments.
The number selected is a percentage of the profile’s media count.

.. literalinclude:: codesnippets/194_top_x_of_user.py

Discussed in :issue:`194`.

Metadata JSON Files
-------------------

The JSON file saved alongside a post contains its collected metadata.

With `jq <https://stedolan.github.io/jq/>`__, a command-line JSON processor, the
metadata can be easily post-processed. For example, Instaloader's JSON files can
be pretty-formatted with:

.. code-block:: none

   xzcat 2018-05-13_11-18-45_UTC.json.xz | jq .node

Use :func:`load_structure_from_file` to load a saved :class:`Post` or
:class:`Profile`. Looking up a missing attribute may revisit the page;
the browser cannot recover metadata the page does not expose.
