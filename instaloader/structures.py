import json
import lzma
import re
from base64 import b64decode, b64encode
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Union
from unicodedata import normalize

from . import __version__, browserpages
from .exceptions import *
from .instaloadercontext import InstaloaderContext
from .nodeiterator import FrozenNodeIterator, NodeIterator


class PostSidecarNode(NamedTuple):
    """Item of a Sidecar Post."""
    is_video: bool
    display_url: str
    video_url: Optional[str]


PostSidecarNode.is_video.__doc__ = "Whether this node is a video."
PostSidecarNode.display_url.__doc__ = "URL of image or video thumbnail."
PostSidecarNode.video_url.__doc__ = "URL of video or None."


class PostCommentAnswer(NamedTuple):
    id: int
    created_at_utc: datetime
    text: str
    owner: 'Profile'
    likes_count: int


PostCommentAnswer.id.__doc__ = "ID number of comment."
PostCommentAnswer.created_at_utc.__doc__ = ":class:`~datetime.datetime` when comment was created (UTC)."
PostCommentAnswer.text.__doc__ = "Comment text."
PostCommentAnswer.owner.__doc__ = "Owner :class:`Profile` of the comment."
PostCommentAnswer.likes_count.__doc__ = "Number of likes on comment."


class PostComment:
    def __init__(self, context: 'InstaloaderContext', node: Dict[str, Any],
                 answers: Iterator['PostCommentAnswer'], post: 'Post'):
        self._context = context
        self._node = node
        self._answers = answers
        self._post = post

    @classmethod
    def from_iphone_struct(
        cls,
        context: "InstaloaderContext",
        media: Dict[str, Any],
        answers: Iterator["PostCommentAnswer"],
        post: "Post",
    ) -> "PostComment":
        return cls(
            context=context,
            node={
                "id": int(media["pk"]),
                "created_at": media["created_at"],
                "text": media["text"],
                "edge_liked_by": {
                    "count": media["comment_like_count"],
                },
                "iphone_struct": media,
            },
            answers=answers,
            post=post,
        )

    @property
    def id(self) -> int:
        """ ID number of comment. """
        return self._node['id']

    @property
    def created_at_utc(self) -> datetime:
        """ :class:`~datetime.datetime` when comment was created (UTC). """
        return datetime.fromtimestamp(self._node['created_at'], timezone.utc).replace(tzinfo=None)

    @property
    def text(self):
        """ Comment text. """
        return self._node['text']

    @property
    def owner(self) -> "Profile":
        """ Owner :class:`Profile` of the comment. """
        if "iphone_struct" in self._node:
            return Profile.from_iphone_struct(
                self._context, self._node["iphone_struct"]["user"]
            )
        return Profile(self._context, self._node["owner"])

    @property
    def likes_count(self):
        """ Number of likes on comment. """
        return self._node.get('edge_liked_by', {}).get('count', 0)

    @property
    def answers(self) -> Iterator['PostCommentAnswer']:
        """ Iterator which yields all :class:`PostCommentAnswer` for the comment. """
        return self._answers

    @property
    def likes(self) -> Iterable['Profile']:
        if not self.likes_count:
            return []
        code = browserpages.segment(self._post.shortcode, browserpages.CODE)
        return browserpages.people(self._context, f'/p/{code}/', panel=f'comment:{self.id}')

    def __repr__(self):
        return f'<PostComment {self.id} of {self._post.shortcode}>'

class PostLocation(NamedTuple):
    id: int
    name: str
    slug: str
    has_public_page: Optional[bool]
    lat: Optional[float]
    lng: Optional[float]


PostLocation.id.__doc__ = "ID number of location."
PostLocation.name.__doc__ = "Location name."
PostLocation.slug.__doc__ = "URL friendly variant of location name."
PostLocation.has_public_page.__doc__ = "Whether location has a public page."
PostLocation.lat.__doc__ = "Latitude (:class:`float` or None)."
PostLocation.lng.__doc__ = "Longitude (:class:`float` or None)."

_hashtag_regex = re.compile(r"(?:#)((?:\w){1,150})")

_mention_regex = re.compile(r"(?:^|\W|_)(?:@)(\w(?:(?:\w|(?:\.(?!\.))){0,28}(?:\w))?)", re.ASCII)


def _observed_field(node, keys):
    try:
        for key in keys:
            node = node[key]
        return node
    except (KeyError, TypeError) as err:
        raise BadResponseException(f'Browser page did not expose {".".join(keys)}.') from err


def _caption(node: Dict[str, Any]) -> Optional[str]:
    if "edge_media_to_caption" in node and node["edge_media_to_caption"]["edges"]:
        text = node["edge_media_to_caption"]["edges"][0]["node"]["text"]
    else:
        text = node.get('caption')
        if isinstance(text, dict):
            text = text.get('text')
    return normalize("NFC", text) if text is not None else None


def _printable_caption(caption: str) -> str:
    text = ' '.join([s.replace('/', '\u2215') for s in caption.splitlines() if s]).strip()
    return text[:30] + "\u2026" if len(text) > 31 else text


class Post:
    """
    Structure containing information about an Instagram post.

    Created by methods :meth:`Profile.get_posts`, :meth:`Instaloader.get_hashtag_posts`,
    :meth:`Instaloader.get_feed_posts` and :meth:`Profile.get_saved_posts`, which return iterators of Posts::

       L = Instaloader()
       for post in L.get_hashtag_posts(HASHTAG):
           L.download_post(post, target='#'+HASHTAG)

    Might also be created with::

       post = Post.from_shortcode(L.context, SHORTCODE)

    This class unifies access to the properties associated with a post. It implements == and is
    hashable.

    :param context: :attr:`Instaloader.context` used for additional queries if necessary..
    :param node: Node structure, as returned by Instagram.
    :param owner_profile: The Profile of the owner, if already known at creation.
    """

    def __init__(self, context: InstaloaderContext, node: Dict[str, Any],
                 owner_profile: Optional['Profile'] = None, *, load_node: Optional[Callable[[], dict]] = None):
        assert 'shortcode' in node or 'code' in node

        self._context = context
        self._summary = node
        self._load_node = load_node
        self._owner_profile = owner_profile
        self._full_metadata_dict: Optional[Dict[str, Any]] = None
        self._location: Optional[PostLocation] = None
        self._iphone_struct_ = None
        if 'iphone_struct' in node:
            self._iphone_struct_ = node['iphone_struct']

    @property
    def _node(self) -> dict:
        if self._load_node is not None:
            self._summary = self._load_node()
            self._full_metadata_dict = self._summary
            self._iphone_struct_ = self._summary.get('iphone_struct')
            self._load_node = None
        return self._summary

    @classmethod
    def from_shortcode(cls, context: InstaloaderContext, shortcode: str, *, lazy: bool = False) -> "Post":
        """Create a post by shortcode, optionally deferring the detail request until needed."""
        post = cls(context, {'shortcode': shortcode})
        if lazy:
            post._load_node = lambda: post._full_metadata
        else:
            post._summary = post._full_metadata
        return post

    @classmethod
    def from_mediaid(cls, context: InstaloaderContext, mediaid: int) -> "Post":
        """Create a post object from a given mediaid"""
        return cls.from_shortcode(context, Post.mediaid_to_shortcode(mediaid))

    @classmethod
    def from_iphone_struct(cls, context: InstaloaderContext, media: Dict[str, Any]) -> "Post":
        """Create a post from a given iphone_struct.

        .. versionadded:: 4.9"""
        media_types = {
            1: "GraphImage",
            2: "GraphVideo",
            8: "GraphSidecar",
        }
        fake_node = {
            "shortcode": media["code"],
            "id": media["pk"],
            "__typename": media_types[media["media_type"]],
            "is_video": media_types[media["media_type"]] == "GraphVideo",
            "date": media["taken_at"],
            "caption": media["caption"].get("text") if media.get("caption") is not None else None,
            "title": media.get("title"),
            "viewer_has_liked": media["has_liked"],
            "edge_media_preview_like": {"count": media["like_count"]},
            "accessibility_caption": media.get("accessibility_caption"),
            "comments": media.get("comment_count"),
            "iphone_struct": media,
        }
        with suppress(KeyError):
            fake_node["display_url"] = media['image_versions2']['candidates'][0]['url']
        with suppress(KeyError, TypeError):
            fake_node["video_url"] = media['video_versions'][-1]['url']
            fake_node["video_duration"] = media["video_duration"]
            fake_node["video_view_count"] = media["view_count"]
        with suppress(KeyError, TypeError):
            fake_node["edge_sidecar_to_children"] = {"edges": [{"node":
                Post._convert_iphone_carousel(node, media_types)}
                for node in media["carousel_media"]]}
        return cls(context, fake_node, Profile.from_iphone_struct(context, media["user"]) if "user" in media else None)

    @staticmethod
    def _convert_iphone_carousel(iphone_node: Dict[str, Any], media_types: Dict[int, str]) -> Dict[str, Any]:
        fake_node = {
            "display_url": iphone_node["image_versions2"]["candidates"][0]["url"],
            "is_video": media_types[iphone_node["media_type"]] == "GraphVideo",
        }
        if "video_versions" in iphone_node and iphone_node["video_versions"] is not None:
            fake_node["video_url"] = iphone_node["video_versions"][0]["url"]
        return fake_node

    @staticmethod
    def _normalize_post_data(media: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize a Polaris media item to a legacy-compatible node, preserving the source structure."""
        media_types = {1: "GraphImage", 2: "GraphVideo", 8: "GraphSidecar"}
        media_type = media.get("media_type")
        typename = None
        if isinstance(media_type, int):
            typename = media_types.get(media_type)
        if not typename:
            raise BadResponseException(f"Unknown media_type in metadata: {media_type}.")
        pic_json: Dict[str, Any] = media.copy()
        pic_json["shortcode"] = media["code"]
        pic_json["id"] = media["pk"]
        pic_json["__typename"] = typename
        pic_json["is_video"] = media_type == 2
        pic_json["taken_at_timestamp"] = media["taken_at"]
        pic_json["owner"] = {
            "id": media["user"]["pk"],
            "username": media["user"].get("username", ""),
            "full_name": media["user"].get("full_name", ""),
        }
        candidates = (media.get("image_versions2") or {}).get("candidates") or []
        pic_json["display_url"] = browserpages.first_post_url(candidates)
        video_versions = media.get("video_versions") or []
        pic_json["video_url"] = browserpages.first_post_url(video_versions)
        pic_json["video_duration"] = media.get("video_duration")
        pic_json["video_view_count"] = media.get("view_count")
        pic_json["video_play_count"] = media.get("play_count")
        caption = media.get("caption")
        caption_text = caption.get("text") if isinstance(caption, dict) else None
        pic_json["edge_media_to_caption"] = (
            {"edges": [{"node": {"text": caption_text}}]} if caption_text is not None
            else {"edges": []}
        )
        pic_json["edge_media_preview_like"] = {"count": media.get("like_count") or 0}
        pic_json["edge_media_to_parent_comment"] = {
            "count": media.get("comment_count") or 0,
            "edges": [],
        }
        if media.get("has_liked") is not None:
            pic_json["viewer_has_liked"] = media["has_liked"]
        carousel = media.get("carousel_media") or []
        if carousel:
            carousel_nodes = []
            for item in carousel:
                item_type = item.get("media_type", 1)
                node: Dict[str, Any] = {
                    "shortcode": item.get("code", ""),
                    "__typename": media_types.get(item_type, "GraphImage"),
                    "is_video": item_type == 2,
                }
                item_candidates = (item.get("image_versions2") or {}).get("candidates") or []
                node["display_url"] = browserpages.first_post_url(item_candidates) or ""
                item_videos = item.get("video_versions") or []
                node["video_url"] = browserpages.first_post_url(item_videos)
                if item.get("accessibility_caption") is not None:
                    node["accessibility_caption"] = item["accessibility_caption"]
                carousel_nodes.append({"node": node})
            pic_json["edge_sidecar_to_children"] = {"edges": carousel_nodes}
        tagged = (media.get("usertags") or {}).get("in") or []
        if tagged:
            pic_json["edge_media_to_tagged_user"] = {
                "edges": [
                    {"node": {"user": {"username": t["user"]["username"].lower()}}}
                    for t in tagged
                    if (t.get("user") or {}).get("username")
                ]
            }
        return pic_json

    @staticmethod
    def shortcode_to_mediaid(code: str) -> int:
        if len(code) > 11:
            raise InvalidArgumentException("Wrong shortcode \"{0}\", unable to convert to mediaid.".format(code))
        code = 'A' * (12 - len(code)) + code
        return int.from_bytes(b64decode(code.encode(), b'-_'), 'big')

    @staticmethod
    def mediaid_to_shortcode(mediaid: int) -> str:
        if mediaid.bit_length() > 64:
            raise InvalidArgumentException("Wrong mediaid {0}, unable to convert to shortcode".format(str(mediaid)))
        return b64encode(mediaid.to_bytes(9, 'big'), b'-_').decode().replace('A', ' ').lstrip().replace(' ', 'A')

    @staticmethod
    def supported_graphql_types() -> List[str]:
        """The values of __typename fields that the :class:`Post` class can handle."""
        return ["GraphImage", "GraphVideo", "GraphSidecar"]

    def _asdict(self):
        node = self._node
        if self._full_metadata_dict:
            node.update(self._full_metadata_dict)
        if self._owner_profile:
            node['owner'] = self.owner_profile._asdict()
        if self._location:
            node['location'] = self._location._asdict()
        if self._iphone_struct_:
            node['iphone_struct'] = self._iphone_struct_
        return node

    @property
    def shortcode(self) -> str:
        """Media shortcode. URL of the post is instagram.com/p/<shortcode>/."""
        return self._summary['shortcode'] if 'shortcode' in self._summary else self._summary['code']

    @property
    def mediaid(self) -> int:
        """The mediaid is a decimal representation of the media shortcode."""
        return int(self._node['id'])

    @property
    def title(self) -> Optional[str]:
        """Title of post"""
        try:
            return self._field('title')
        except KeyError:
            return None

    def __repr__(self):
        return '<Post {}>'.format(self.shortcode)

    def __eq__(self, o: object) -> bool:
        if isinstance(o, Post):
            return self.shortcode == o.shortcode
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.shortcode)

    def _obtain_metadata(self):
        if self._full_metadata_dict is None:
            code = browserpages.segment(self.shortcode, browserpages.CODE)
            self._full_metadata_dict = browserpages.post_data(self._context, f'/p/{code}/', code)

    @property
    def _full_metadata(self) -> Dict[str, Any]:
        self._obtain_metadata()
        assert self._full_metadata_dict is not None
        return self._full_metadata_dict

    @property
    def _iphone_struct(self) -> Dict[str, Any]:
        if self._iphone_struct_ is None:
            raise IPhoneSupportDisabledException('No mobile requests in the browser backend.')
        return self._iphone_struct_

    def _field(self, *keys) -> Any:
        """Lookups given fields in _node, and if not found in _full_metadata. Raises KeyError if not found anywhere."""
        try:
            d = self._node
            for key in keys:
                d = d[key]
            return d
        except KeyError:
            d = self._full_metadata
            for key in keys:
                d = d[key]
            return d

    @property
    def owner_profile(self) -> 'Profile':
        """:class:`Profile` instance of the Post's owner."""
        if not self._owner_profile:
            if 'username' in self._node['owner']:
                owner_struct = self._node['owner']
            else:
                owner_struct = self._full_metadata['owner']
            self._owner_profile = Profile(self._context, owner_struct)
        return self._owner_profile

    @property
    def owner_username(self) -> str:
        """The Post's lowercase owner name."""
        return self.owner_profile.username

    @property
    def owner_id(self) -> int:
        """The ID of the Post's owner."""
        if 'owner' in self._node and 'id' in self._node['owner']:
            return self._node['owner']['id']
        else:
            return self.owner_profile.userid

    @property
    def date_local(self) -> datetime:
        """Timestamp when the post was created (local time zone).

        .. versionchanged:: 4.9
           Return timezone aware datetime object."""
        return datetime.fromtimestamp(self._get_timestamp_date_created()).astimezone()

    @property
    def date_utc(self) -> datetime:
        """Timestamp when the post was created (UTC)."""
        return datetime.utcfromtimestamp(self._get_timestamp_date_created())

    @property
    def date(self) -> datetime:
        """Synonym to :attr:`~Post.date_utc`"""
        return self.date_utc

    @property
    def profile(self) -> str:
        """Synonym to :attr:`~Post.owner_username`"""
        return self.owner_username

    @property
    def url(self) -> str:
        return self._node.get('display_url') or self._field('display_src')

    @property
    def typename(self) -> str:
        """Type of post, GraphImage, GraphVideo or GraphSidecar"""
        return self._field('__typename')

    @property
    def mediacount(self) -> int:
        """
        The number of media in a sidecar Post, or 1 if the Post it not a sidecar.

        .. versionadded:: 4.6
        """
        if self.typename == 'GraphSidecar':
            edges = self._field('edge_sidecar_to_children', 'edges')
            return len(edges)
        return 1

    def _get_timestamp_date_created(self) -> float:
        """Timestamp when the post was created"""
        if 'date' in self._summary:
            return self._summary['date']
        node = self._node
        return node['date'] if 'date' in node else node['taken_at_timestamp']

    def get_is_videos(self) -> List[bool]:
        """
        Return a list containing the ``is_video`` property for each media in the post.

        .. versionadded:: 4.7
        """
        if self.typename == 'GraphSidecar':
            edges = self._field('edge_sidecar_to_children', 'edges')
            return [edge['node']['is_video'] for edge in edges]
        return [self.is_video]

    def get_sidecar_nodes(self, start=0, end=-1) -> Iterator[PostSidecarNode]:
        if self.typename == 'GraphSidecar':
            edges = self._field('edge_sidecar_to_children', 'edges')
            last = len(edges) - 1
            selected = slice(last if start < 0 else start, (last if end < 0 else end) + 1)
            if any(e['node']['is_video'] and not browserpages.usable_post_url(e['node'].get('video_url'))
                   for e in edges[selected]):
                refreshed = self._full_metadata.get('edge_sidecar_to_children', {}).get('edges', [])
                if len(refreshed) != len(edges):
                    raise BadResponseException(f'Carousel size changed for {self.shortcode}.')
                edges = refreshed
            for edge in edges[selected]:
                node = edge['node']
                yield PostSidecarNode(node['is_video'], node['display_url'], node.get('video_url'))

    @property
    def caption(self) -> Optional[str]:
        """Caption."""
        return _caption(self._node)

    @property
    def caption_hashtags(self) -> List[str]:
        """List of all lowercased hashtags (without preceding #) that occur in the Post's caption."""
        if not self.caption:
            return []
        return _hashtag_regex.findall(self.caption.lower())

    @property
    def caption_mentions(self) -> List[str]:
        """List of all lowercased profiles that are mentioned in the Post's caption, without preceding @."""
        if not self.caption:
            return []
        return _mention_regex.findall(self.caption.lower())

    @property
    def pcaption(self) -> str:
        """Printable caption, useful as a format specifier for --filename-pattern.

        .. versionadded:: 4.2.6"""
        return _printable_caption(self.caption) if self.caption else ''

    @property
    def accessibility_caption(self) -> Optional[str]:
        """Accessibility caption of the post, if available.

        .. versionadded:: 4.9"""
        try:
            return self._field("accessibility_caption")
        except KeyError:
            return None

    @property
    def tagged_users(self) -> List[str]:
        """List of all lowercased users that are tagged in the Post."""
        try:
            return [edge['node']['user']['username'].lower() for edge in self._field('edge_media_to_tagged_user',
                                                                                     'edges')]
        except KeyError:
            return []

    @property
    def is_video(self) -> bool:
        """True if the Post is a video."""
        return self._node['is_video']

    @property
    def video_url(self) -> Optional[str]:
        return self._field('video_url') if self.is_video else None

    @property
    def video_view_count(self) -> Optional[int]:
        """View count of the video, or None.

        .. versionadded:: 4.2.6"""
        if self.is_video:
            return self._field('video_view_count')
        return None

    @property
    def video_play_count(self) -> Optional[int]:
        return self._node.get('video_play_count', self._node.get('play_count'))

    @property
    def video_duration(self) -> Optional[float]:
        """Duration of the video in seconds, or None.

        .. versionadded:: 4.2.6"""
        if self.is_video:
            return self._field('video_duration')
        return None

    @property
    def viewer_has_liked(self) -> Optional[bool]:
        """Whether the viewer has liked the post, or None if not logged in."""
        if not self._context.is_logged_in:
            return None
        if 'likes' in self._node and 'viewer_has_liked' in self._node['likes']:
            return self._node['likes']['viewer_has_liked']
        return self._field('viewer_has_liked')

    @property
    def likes(self) -> int:
        """Likes count"""
        return self._field('edge_media_preview_like', 'count')

    @property
    def comments(self) -> int:
        """Comment count including answers"""
        comments = self._node.get('edge_media_to_comment')
        if comments and 'count' in comments:
            return comments['count']
        try:
            return self._field('edge_media_to_parent_comment', 'count')
        except KeyError:
            return self._field('edge_media_to_comment', 'count')

    def get_comments(self) -> Iterable[PostComment]:
        def answer(node):
            reply = PostComment(self._context, node, iter(()), self)
            return PostCommentAnswer(reply.id, reply.created_at_utc, reply.text, reply.owner, reply.likes_count)

        found = False
        for node, children in browserpages.comment_threads(self._context, self.shortcode, self.mediaid):
            found = True
            yield PostComment(self._context, node, map(answer, children), self)
        if not found and self.comments:
            raise BadResponseException('Browser page did not expose comments for this post.')

    def get_likes(self) -> Iterator['Profile']:
        code = browserpages.segment(self.shortcode, browserpages.CODE)
        return browserpages.people(self._context, f'/p/{code}/liked_by/')

    @property
    def is_sponsored(self) -> bool:
        """
        Whether Post is a sponsored post, equivalent to non-empty :meth:`Post.sponsor_users`.

        .. versionadded:: 4.4
        """
        try:
            sponsor_edges = self._field('edge_media_to_sponsor_user', 'edges')
        except KeyError:
            return False
        return bool(sponsor_edges)

    @property
    def sponsor_users(self) -> List['Profile']:
        """
        The Post's sponsors.

        .. versionadded:: 4.4
        """
        return ([] if not self.is_sponsored else
                [Profile(self._context, edge['node']['sponsor']) for edge in
                 self._field('edge_media_to_sponsor_user', 'edges')])

    @property
    def location(self) -> Optional[PostLocation]:
        loc = self._node.get('location')
        return PostLocation(int(loc.get('pk') or loc['id']), loc['name'], loc.get('slug'), loc.get('has_public_page'),
                            loc.get('lat'), loc.get('lng')) if loc else None

    @property
    def is_pinned(self) -> bool:
        """
        .. deprecated: 4.10.3
           This information is not returned by IG anymore

        Used to return True if this Post has been pinned by at least one user, now likely returns always false.

        .. versionadded: 4.9.2"""
        return 'pinned_for_users' in self._node and bool(self._node['pinned_for_users'])


class Profile:
    """
    An Instagram Profile.

    Provides methods for accessing profile properties, as well as :meth:`Profile.get_posts` and for own profile
    :meth:`Profile.get_saved_posts`.

    Get instances with :meth:`Post.owner_profile`, :meth:`StoryItem.owner_profile`, :meth:`Profile.get_followees`,
    :meth:`Profile.get_followers` or::

       L = Instaloader()
       profile = Profile.from_username(L.context, USERNAME)

    Provides :meth:`Profile.get_posts` and for own profile :meth:`Profile.get_saved_posts` to iterate over associated
    :class:`Post` objects::

       for post in profile.get_posts():
           L.download_post(post, target=profile.username)

    :meth:`Profile.get_followees` and :meth:`Profile.get_followers`::

       print("{} follows these profiles:".format(profile.username))
       for followee in profile.get_followees():
           print(followee.username)

    Also, this class implements == and is hashable.
    """
    def __init__(self, context: InstaloaderContext, node: Dict[str, Any]):
        assert "username" in node
        assert "id" in node or "pk" in node
        self._context = context
        self._node = node
        self._has_full_metadata = False
        self._relation_row = False
        self._browser_links: List[str] = []
        self._browser_reels_tab: Optional[bool] = None
        self._iphone_struct_ = None
        if 'iphone_struct' in node:
            self._iphone_struct_ = node['iphone_struct']

    @classmethod
    def from_username(cls, context: InstaloaderContext, username: str) -> "Profile":
        node, links, reels_tab = browserpages.profile_data(context, username)
        profile = cls(context, cls._normalize_profile_data(node))
        profile._has_full_metadata = True
        profile._browser_links = links
        profile._browser_reels_tab = reels_tab
        context.profile_id_cache[profile.userid] = profile
        return profile

    @classmethod
    def _from_relation_row(cls, context: InstaloaderContext, row: Dict[str, Any]) -> "Profile":
        profile = cls(context, row)
        profile._relation_row = True
        context.profile_id_cache[profile.userid] = profile
        return profile

    @classmethod
    def from_id(cls, context: InstaloaderContext, profile_id: int) -> "Profile":
        if profile_id not in context.profile_id_cache:
            raise BadResponseException('Open a profile by username before looking it up by numeric ID.')
        return context.profile_id_cache[profile_id]

    @classmethod
    def from_iphone_struct(cls, context: InstaloaderContext, media: Dict[str, Any]) -> "Profile":
        """Create a profile from a given iphone_struct.

        .. versionadded:: 4.9"""
        node = {'id': media['pk'], 'username': media['username'], 'iphone_struct': media}
        for key, field in [('is_private', 'is_private'), ('full_name', 'full_name'),
                           ('profile_pic_url', 'profile_pic_url_hd')]:
            if key in media:
                node[field] = media[key]
        return cls(context, node)

    @classmethod
    def own_profile(cls, context: InstaloaderContext) -> "Profile":
        name = context.test_login()
        if not name:
            raise LoginRequiredException('The profile editor could not confirm the current user.')
        return cls.from_username(context, name)

    def _asdict(self):
        if self._relation_row:
            self._obtain_metadata()
        json_node = self._node.copy()
        json_node.pop('edge_media_collections', None)
        json_node.pop('edge_owner_to_timeline_media', None)
        json_node.pop('edge_saved_media', None)
        json_node.pop('edge_felix_video_timeline', None)
        if self._iphone_struct_:
            json_node['iphone_struct'] = self._iphone_struct_
        return json_node

    def _obtain_metadata(self):
        if not self._has_full_metadata:
            profile = Profile.from_username(self._context, self._node['username'])
            expected = self._node.get('id') or self._node['pk']
            if str(profile.userid) != str(expected):
                raise BadResponseException(f'Profile {self.username} does not match expected ID {expected}.')
            self._node = profile._node
            self._browser_links = profile._browser_links
            self._browser_reels_tab = profile._browser_reels_tab
            self._has_full_metadata = True

    @staticmethod
    def _normalize_profile_data(user_data: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize PolarisProfilePageContentQuery response to match legacy format."""
        normalized = user_data.copy()
        if 'id' not in normalized and 'pk' in normalized:
            normalized['id'] = normalized['pk']
        if 'edge_owner_to_timeline_media' not in normalized and 'media_count' in normalized:
            normalized['edge_owner_to_timeline_media'] = {'count': normalized['media_count']}
        if 'edge_owner_to_timeline_media' not in normalized and 'all_media_count' in normalized:
            normalized['edge_owner_to_timeline_media'] = {'count': normalized['all_media_count']}
        if 'edge_followed_by' not in normalized and 'follower_count' in normalized:
            normalized['edge_followed_by'] = {'count': normalized['follower_count']}
        if 'edge_follow' not in normalized and 'following_count' in normalized:
            normalized['edge_follow'] = {'count': normalized['following_count']}
        if 'is_business_account' not in normalized and 'is_business' in normalized:
            normalized['is_business_account'] = normalized['is_business']
        if 'business_category_name' not in normalized and 'category' in normalized:
            normalized['business_category_name'] = normalized['category']
        friendship = normalized.get('friendship_status', {}) or {}
        for dest, source in [('followed_by_viewer', 'following'), ('follows_viewer', 'followed_by'),
                             ('blocked_by_viewer', 'blocking'), ('has_requested_viewer', 'incoming_request'),
                             ('requested_by_viewer', 'outgoing_request')]:
            if source in friendship:
                normalized.setdefault(dest, friendship[source])
        if 'profile_pic_url_hd' not in normalized:
            hd_info = normalized.get('hd_profile_pic_url_info')
            if hd_info and 'url' in hd_info:
                normalized['profile_pic_url_hd'] = hd_info['url']
            elif 'profile_pic_url' in normalized:
                normalized['profile_pic_url_hd'] = normalized['profile_pic_url']
        return normalized

    def _metadata(self, *keys) -> Any:
        if keys[0] not in self._node:
            self._obtain_metadata()
        return _observed_field(self._node, keys)

    @property
    def _iphone_struct(self) -> Dict[str, Any]:
        if self._iphone_struct_ is None:
            raise IPhoneSupportDisabledException('No mobile requests in the browser backend.')
        return self._iphone_struct_

    @property
    def userid(self) -> int:
        """User ID"""
        return int(self._node['id'] if 'id' in self._node else self._node['pk'])

    @property
    def username(self) -> str:
        """Profile Name"""
        return self._metadata('username').lower()

    def __repr__(self):
        return '<Profile {} ({})>'.format(self.username, self.userid)

    def __eq__(self, o: object) -> bool:
        if isinstance(o, Profile):
            return self.userid == o.userid
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.userid)

    @property
    def is_private(self) -> bool:
        return self._metadata('is_private')

    @property
    def followed_by_viewer(self) -> bool:
        return self._metadata('followed_by_viewer')

    @property
    def mediacount(self) -> Optional[int]:
        return self._node.get('edge_owner_to_timeline_media', {}).get('count')

    @property
    def igtvcount(self) -> Optional[int]:
        if 'edge_felix_video_timeline' not in self._node:
            self._obtain_metadata()
        return (self._node.get('edge_felix_video_timeline') or {}).get('count')

    @property
    def followers(self) -> int:
        return self._metadata('edge_followed_by', 'count')

    @property
    def followees(self) -> int:
        return self._metadata('edge_follow', 'count')

    @property
    def external_url(self) -> Optional[str]:
        """:raises LoginRequiredException: When not logged in."""
        if not self._context.is_logged_in:
            raise LoginRequiredException("Login required to access the external URL of a profile.")
        return self._metadata('external_url')

    @property
    def is_business_account(self) -> bool:
        """.. versionadded:: 4.4

        :raises LoginRequiredException: When not logged in."""
        if not self._context.is_logged_in:
            raise LoginRequiredException("Login required to access whether a profile is a business account.")
        return self._metadata('is_business_account')

    @property
    def business_category_name(self) -> str:
        """.. versionadded:: 4.4

        :raises LoginRequiredException: When not logged in."""
        if not self._context.is_logged_in:
            raise LoginRequiredException("Login required to access the business category of a profile.")
        return self._metadata('business_category_name')

    @property
    def biography(self) -> str:
        return normalize("NFC", self._metadata('biography'))

    @property
    def biography_hashtags(self) -> List[str]:
        """
        List of all lowercased hashtags (without preceding #) that occur in the Profile's biography.

        .. versionadded:: 4.10
        """
        if not self.biography:
            return []
        return _hashtag_regex.findall(self.biography.lower())

    @property
    def biography_mentions(self) -> List[str]:
        """
        List of all lowercased profiles that are mentioned in the Profile's biography, without preceding @.

        .. versionadded:: 4.10
        """
        if not self.biography:
            return []
        return _mention_regex.findall(self.biography.lower())

    @property
    def blocked_by_viewer(self) -> bool:
        return self._metadata('blocked_by_viewer')

    @property
    def follows_viewer(self) -> bool:
        return self._metadata('follows_viewer')

    @property
    def full_name(self) -> str:
        return self._metadata('full_name')

    @property
    def has_blocked_viewer(self) -> bool:
        return self._metadata('has_blocked_viewer')

    @property
    def has_highlight_reels(self) -> bool:
        """
        .. deprecated:: 4.0.6
           Always returns `True` since :issue:`153`.

        Before broken, this indicated whether the :class:`Profile` had available stories.
        """
        return True

    @property
    def has_public_story(self) -> bool:
        self._obtain_metadata()
        return f'/stories/{self.username}/' in self._browser_links

    @property
    def has_viewable_story(self) -> bool:
        """
        .. deprecated:: 4.0.6

        Some stories are private. This property determines if the :class:`Profile`
        has at least one story which can be viewed using the associated :class:`InstaloaderContext`,
        i.e. the viewer has privileges to view it.
        """
        return self.has_public_story or self.followed_by_viewer and self.has_highlight_reels

    @property
    def has_requested_viewer(self) -> bool:
        return self._metadata('has_requested_viewer')

    @property
    def is_verified(self) -> bool:
        return self._metadata('is_verified')

    @property
    def requested_by_viewer(self) -> bool:
        return self._metadata('requested_by_viewer')

    @property
    def profile_pic_url(self) -> str:
        return self.profile_pic_url_no_iphone

    @property
    def profile_pic_url_no_iphone(self) -> str:
        """Return URL of lower-quality profile picture.

        .. versionadded:: 4.9.3"""
        return self._metadata("profile_pic_url_hd")

    def get_profile_pic_url(self) -> str:
        """.. deprecated:: 4.0.3

	   Use :attr:`profile_pic_url`."""
        return self.profile_pic_url

    def check_viewer_access(self) -> None:
        if 'is_private' not in self._node:
            self._obtain_metadata()
        if self._node.get('is_private') is not True:
            return
        if not self._context.is_logged_in:
            raise LoginRequiredException(f'Login required to access private profile {self.username}.')
        following = (self._node.get('friendship_status') or {}).get('following', self._node.get('followed_by_viewer'))
        if self.username != (self._context.username or '').lower() and following is False:
            raise PrivateProfileNotFollowedException(f'Profile {self.username} is private but not followed.')

    def get_posts(self) -> NodeIterator[Post]:
        self.check_viewer_access()
        return browserpages.grid(self._context, f'/{self.username}/', self.username,
                                 seed_view=self._context.take_profile_grid(self.username, self.userid), profile_id=self.userid)

    def get_saved_posts(self) -> NodeIterator[Post]:
        if self.username != self._context.username:
            raise LoginRequiredException('Login as the owner of the saved collection.')
        return browserpages.grid(self._context, f'/{self.username}/saved/all-posts/')

    def get_tagged_posts(self) -> NodeIterator[Post]:
        self.check_viewer_access()
        return browserpages.grid(self._context, f'/{self.username}/tagged/', profile_id=self.userid)

    def get_reels(self) -> NodeIterator[Post]:
        self.check_viewer_access()
        path = f'/{self.username}/reels/'
        linked = any(link.rstrip('/').lower() == path.rstrip('/') for link in self._browser_links)
        if self._browser_reels_tab is False and not linked and self._node.get('has_clips') is not True:
            reason = ('profile reports no clips and has no Reels tab' if self._node.get('has_clips') is False
                      else 'no Reels tab on the visible profile')
            self._context.log(f'{self.username}: {reason}; skipping Reels.')
            return browserpages.snapshot_iterator(self._context, path + '#no-tab', [], lambda n: Post(self._context, n))
        return browserpages.grid(self._context, path, self.username, reels=True)

    def get_igtv_posts(self) -> NodeIterator[Post]:
        self.check_viewer_access()
        return browserpages.grid(self._context, f'/{self.username}/channel/', self.username)

    @staticmethod
    def _make_is_newest_checker() -> Callable[[Post, Optional[Post]], bool]:
        return lambda post, first: first is None or post.date_local > first.date_local

    def get_followed_hashtags(self) -> NodeIterator['Hashtag']:
        return browserpages.followed_hashtags(self._context, self.username, self.userid)

    def get_followers(self) -> NodeIterator['Profile']:
        return browserpages.followers(self._context, self.username, self.userid)

    def get_followees(self) -> NodeIterator['Profile']:
        return browserpages.followees(self._context, self.username, self.userid)

    def get_similar_accounts(self) -> Iterator['Profile']:
        return browserpages.people(self._context, f'/{self.username}/', panel='similar')


class StoryItem:
    """
    Structure containing information about a user story item i.e. image or video.

    Created by method :meth:`Story.get_items`. This class implements == and is hashable.

    :param context: :class:`InstaloaderContext` instance used for additional queries if necessary.
    :param node: Dictionary containing the available information of the story item.
    :param owner_profile: :class:`Profile` instance representing the story owner.
    """

    def __init__(self, context: InstaloaderContext, node: Dict[str, Any], owner_profile: Optional[Profile] = None):
        self._context = context
        self._node = node
        self._owner_profile = owner_profile
        self._iphone_struct_ = None
        if 'iphone_struct' in node:
            self._iphone_struct_ = node['iphone_struct']

    def _asdict(self):
        node = self._node
        if self._owner_profile:
            node['owner'] = self._owner_profile._asdict()
        if self._iphone_struct_:
            node['iphone_struct'] = self._iphone_struct_
        return node

    @property
    def mediaid(self) -> int:
        """The mediaid is a decimal representation of the media shortcode."""
        return int(self._node['id'])

    @property
    def shortcode(self) -> str:
        """Convert :attr:`~StoryItem.mediaid` to a shortcode-like string, allowing ``{shortcode}`` to be used with
        :option:`--filename-pattern`."""
        return Post.mediaid_to_shortcode(self.mediaid)

    def __repr__(self):
        return '<StoryItem {}>'.format(self.mediaid)

    def __eq__(self, o: object) -> bool:
        if isinstance(o, StoryItem):
            return self.mediaid == o.mediaid
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.mediaid)

    @classmethod
    def from_mediaid(cls, context: InstaloaderContext, mediaid: int) -> "StoryItem":
        raise BadResponseException('Open the story viewer by username; an item ID alone is insufficient.')

    @property
    def _iphone_struct(self) -> Dict[str, Any]:
        if self._iphone_struct_ is None:
            raise IPhoneSupportDisabledException('No mobile requests in the browser backend.')
        return self._iphone_struct_

    @property
    def owner_profile(self) -> Profile:
        """:class:`Profile` instance of the story item's owner."""
        if not self._owner_profile:
            owner = self._node['owner']
            self._owner_profile = (Profile(self._context, owner) if owner.get('username') else
                                   Profile.from_id(self._context, int(owner['id'])))
        assert self._owner_profile is not None
        return self._owner_profile

    @property
    def owner_username(self) -> str:
        """The StoryItem owner's lowercase name."""
        return self.owner_profile.username

    @property
    def owner_id(self) -> int:
        """The ID of the StoryItem owner."""
        return self.owner_profile.userid

    @property
    def date_local(self) -> datetime:
        """Timestamp when the StoryItem was created (local time zone).

        .. versionchanged:: 4.9
           Return timezone aware datetime object."""
        return datetime.fromtimestamp(self._node['taken_at_timestamp']).astimezone()

    @property
    def date_utc(self) -> datetime:
        """Timestamp when the StoryItem was created (UTC)."""
        return datetime.utcfromtimestamp(self._node['taken_at_timestamp'])

    @property
    def date(self) -> datetime:
        """Synonym to :attr:`~StoryItem.date_utc`"""
        return self.date_utc

    @property
    def profile(self) -> str:
        """Synonym to :attr:`~StoryItem.owner_username`"""
        return self.owner_username

    @property
    def expiring_local(self) -> datetime:
        """Timestamp when the StoryItem will get unavailable (local time zone)."""
        return datetime.fromtimestamp(self._node['expiring_at_timestamp'])

    @property
    def expiring_utc(self) -> datetime:
        """Timestamp when the StoryItem will get unavailable (UTC)."""
        return datetime.utcfromtimestamp(self._node['expiring_at_timestamp'])

    @property
    def url(self) -> str:
        return self._node['display_resources'][-1]['src']

    @property
    def typename(self) -> str:
        """Type of post, GraphStoryImage or GraphStoryVideo"""
        return self._node['__typename']

    @property
    def caption(self) -> Optional[str]:
        """
        Caption.

        .. versionadded:: 4.10
        """
        return _caption(self._node)

    @property
    def caption_hashtags(self) -> List[str]:
        """
        List of all lowercased hashtags (without preceding #) that occur in the StoryItem's caption.

        .. versionadded:: 4.10
        """
        if not self.caption:
            return []
        return _hashtag_regex.findall(self.caption.lower())

    @property
    def caption_mentions(self) -> List[str]:
        """
        List of all lowercased profiles that are mentioned in the StoryItem's caption, without preceding @.

        .. versionadded:: 4.10
        """
        if not self.caption:
            return []
        return _mention_regex.findall(self.caption.lower())

    @property
    def pcaption(self) -> str:
        """
        Printable caption, useful as a format specifier for --filename-pattern.

        .. versionadded:: 4.10
        """
        return _printable_caption(self.caption) if self.caption else ''

    @property
    def is_video(self) -> bool:
        """True if the StoryItem is a video."""
        return self._node['is_video']

    @property
    def video_url(self) -> Optional[str]:
        return self._node['video_resources'][-1]['src'] if self.is_video else None


class Story:
    """
    Structure representing a user story with its associated items.

    Provides methods for accessing story properties, as well as :meth:`Story.get_items` to request associated
    :class:`StoryItem` nodes. Stories are returned by :meth:`Instaloader.get_stories`.

    With a logged-in :class:`Instaloader` instance `L`, you may download all your visible user stories with::

       for story in L.get_stories():
           for item in story.get_items():
               L.download_storyitem(item, ':stories')

    This class implements == and is hashable.

    :param context: :class:`InstaloaderContext` instance used for additional queries if necessary.
    :param node: Dictionary containing the available information of the story as returned by Instagram.
    """

    def __init__(self, context: InstaloaderContext, node: Dict[str, Any]):
        self._context = context
        self._node = node
        self._unique_id: Optional[str] = None
        self._owner_profile: Optional[Profile] = None

    def __repr__(self):
        return '<Story by {} changed {:%Y-%m-%d_%H-%M-%S_UTC}>'.format(self.owner_username, self.latest_media_utc)

    def __eq__(self, o: object) -> bool:
        if isinstance(o, Story):
            return self.unique_id == o.unique_id
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.unique_id)

    @property
    def unique_id(self) -> Union[str, int]:
        """
        This ID only equals amongst :class:`Story` instances which have the same owner and the same set of
        :class:`StoryItem`. For all other :class:`Story` instances this ID is different.
        """
        if not self._unique_id:
            id_list = [item.mediaid for item in self.get_items()]
            id_list.sort()
            self._unique_id = str().join([str(self.owner_id)] + list(map(str, id_list)))
        return self._unique_id

    @property
    def last_seen_local(self) -> Optional[datetime]:
        """Timestamp of the most recent StoryItem that has been watched or None (local time zone)."""
        if self._node['seen']:
            return datetime.fromtimestamp(self._node['seen'])
        return None

    @property
    def last_seen_utc(self) -> Optional[datetime]:
        """Timestamp of the most recent StoryItem that has been watched or None (UTC)."""
        if self._node['seen']:
            return datetime.utcfromtimestamp(self._node['seen'])
        return None

    @property
    def latest_media_local(self) -> datetime:
        """Timestamp when the last item of the story was created (local time zone)."""
        return datetime.fromtimestamp(self._node['latest_reel_media'])

    @property
    def latest_media_utc(self) -> datetime:
        """Timestamp when the last item of the story was created (UTC)."""
        return datetime.utcfromtimestamp(self._node['latest_reel_media'])

    @property
    def itemcount(self) -> int:
        """Count of items associated with the :class:`Story` instance."""
        return len(self._node['items'])

    @property
    def owner_profile(self) -> Profile:
        """:class:`Profile` instance of the story owner."""
        if not self._owner_profile:
            self._owner_profile = Profile(self._context, self._node['user'])
        return self._owner_profile

    @property
    def owner_username(self) -> str:
        """The story owner's lowercase username."""
        return self.owner_profile.username

    @property
    def owner_id(self) -> int:
        """The story owner's ID."""
        return self.owner_profile.userid

    def get_items(self) -> Iterator[StoryItem]:
        return (StoryItem(self._context, n, self.owner_profile) for n in reversed(self._node['items']))


class Highlight(Story):
    """
    Structure representing a user's highlight with its associated story items.

    Provides methods for accessing highlight properties, as well as :meth:`Highlight.get_items` to request associated
    :class:`StoryItem` nodes. Highlights are returned by :meth:`Instaloader.get_highlights`.

    With a logged-in :class:`Instaloader` instance `L`, you may download all highlights of a :class:`Profile` instance
    USER with::

       for highlight in L.get_highlights(USER):
           for item in highlight.get_items():
               L.download_storyitem(item, '{}/{}'.format(highlight.owner_username, highlight.title))

    This class implements == and is hashable.

    :param context: :class:`InstaloaderContext` instance used for additional queries if necessary.
    :param node: Dictionary containing the available information of the highlight as returned by Instagram.
    :param owner: :class:`Profile` instance representing the owner profile of the highlight.
    """

    def __init__(self, context: InstaloaderContext, node: Dict[str, Any], owner: Optional[Profile] = None):
        super().__init__(context, node)
        self._owner_profile = owner
        self._items: Optional[List[Dict[str, Any]]] = None

    def __repr__(self):
        return '<Highlight by {}: {}>'.format(self.owner_username, self.title)

    @property
    def unique_id(self) -> int:
        """A unique ID identifying this set of highlights."""
        return int(self._node['id'])

    @property
    def owner_profile(self) -> Profile:
        """:class:`Profile` instance of the highlights' owner."""
        if not self._owner_profile:
            self._owner_profile = Profile(self._context, self._node['owner'])
        return self._owner_profile

    @property
    def title(self) -> str:
        """The title of these highlights."""
        return self._node['title']

    @property
    def cover_url(self) -> str:
        """URL of the highlights' cover."""
        url = self._node['cover_media'].get('thumbnail_src')
        if not url:
            raise BadResponseException('No highlight cover on the viewer page.')
        return url

    @property
    def cover_cropped_url(self) -> str:
        """URL of the cropped version of the cover."""
        return self._node['cover_media_cropped_thumbnail']['url']

    def _fetch_items(self):
        if self._items is None:
            self._items = self._node.get('items')
            if self._items is None:
                self._items = browserpages.story_group(self._context, self.owner_profile, str(self.unique_id))['items']

    @property
    def itemcount(self) -> int:
        """Count of items associated with the :class:`Highlight` instance."""
        self._fetch_items()
        assert self._items is not None
        return len(self._items)

    def get_items(self) -> Iterator[StoryItem]:
        self._fetch_items()
        assert self._items is not None
        return (StoryItem(self._context, n, self.owner_profile) for n in self._items)


class Hashtag:
    """
    An Hashtag.

    Analogous to :class:`Profile`, get an instance with::

       L = Instaloader()
       hashtag = Hashtag.from_name(L.context, HASHTAG)

    To then download the Hashtag's Posts, do::

       for post in hashtag.get_posts():
          L.download_post(post, target="#"+hashtag.name)

    Also, this class implements == and is hashable.

    .. versionchanged:: 4.9
       Removed ``get_related_tags()`` and ``is_top_media_only`` as these features were removed from Instagram.
    """
    def __init__(self, context: InstaloaderContext, node: Dict[str, Any]):
        assert "name" in node
        self._context = context
        self._node = node
        self._has_full_metadata = False

    @classmethod
    def from_name(cls, context: InstaloaderContext, name: str) -> "Hashtag":
        """
        Create a Hashtag instance from a given hashtag name, without preceding '#'. Raises an Exception if there is no
        hashtag with the given name.

        :param context: :attr:`Instaloader.context`
        :param name: Hashtag, without preceding '#'
        :raises: :class:`QueryReturnedNotFoundException`
        """
        hashtag = cls(context, {'name': name.lower()})
        hashtag._obtain_metadata()
        return hashtag

    @property
    def name(self):
        """Hashtag name lowercased, without preceding '#'"""
        return self._node["name"].lower()

    def _obtain_metadata(self):
        if not self._has_full_metadata:
            path = '/explore/tags/' + browserpages.segment(self.name, r'\w+') + '/'
            view = self._context.browser_page(path, lambda n: n.get('name') == self.name and
                                             ('media_count' in n or 'profile_pic_url' in n))
            if view.records:
                self._node.update(max(view.records, key=len))
            self._has_full_metadata = True

    def _asdict(self):
        json_node = self._node.copy()
        json_node.pop("edge_hashtag_to_top_posts", None)
        json_node.pop("top", None)
        json_node.pop("edge_hashtag_to_media", None)
        json_node.pop("recent", None)
        return json_node

    def __repr__(self):
        return "<Hashtag #{}>".format(self.name)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Hashtag):
            return self.name == other.name
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.name)

    def _metadata(self, *keys) -> Any:
        if keys[0] not in self._node:
            self._obtain_metadata()
        return _observed_field(self._node, keys)

    @property
    def hashtagid(self) -> int:
        return int(self._metadata("id"))

    @property
    def profile_pic_url(self) -> str:
        return self._metadata("profile_pic_url")

    @property
    def description(self) -> Optional[str]:
        return self._metadata("description")

    @property
    def allow_following(self) -> bool:
        return bool(self._metadata("allow_following"))

    @property
    def is_following(self) -> bool:
        if not {'is_following', 'following'}.intersection(self._node):
            self._obtain_metadata()
        key = 'is_following' if 'is_following' in self._node else 'following'
        return bool(_observed_field(self._node, (key,)))

    def get_top_posts(self) -> Iterator[Post]:
        path = '/explore/tags/' + browserpages.segment(self.name, r'\w+') + '/'
        return browserpages.grid(self._context, path, panel='top')

    @property
    def mediacount(self) -> int:
        """
        The count of all media associated with this hashtag.

        The number of posts with a certain hashtag may differ from the number of posts that can actually be accessed, as
        the hashtag count might include private posts
        """
        edge = 'edge_hashtag_to_media'
        if edge not in self._node and 'media_count' not in self._node:
            self._obtain_metadata()
        keys = (edge, 'count') if 'count' in (self._node.get(edge) or {}) else ('media_count',)
        return _observed_field(self._node, keys)

    def get_posts(self) -> Iterator[Post]:
        return self.get_posts_resumable()

    def get_all_posts(self) -> Iterator[Post]:
        return self.get_posts_resumable()

    def get_posts_resumable(self) -> NodeIterator[Post]:
        return browserpages.grid(self._context, '/explore/tags/' + browserpages.segment(self.name, r'\w+') + '/')


class TopSearchResults:
    """
    An invocation of this class triggers a search on Instagram for the provided search string.

    Provides methods to access the search results as profiles (:class:`Profile`), locations (:class:`PostLocation`) and
    hashtags.

    :param context: :attr:`Instaloader.context` used to send the query for the search.
    :param searchstring: String to search for with Instagram's "top search".
    """

    def __init__(self, context: InstaloaderContext, searchstring: str):
        self._context, self._searchstring = context, searchstring
        path = '/explore/search/keyword/?q=' + browserpages.quote(searchstring, safe='')
        categories = ('users', 'places', 'hashtags')
        view = context.browser_page(path, lambda n: any(isinstance(n.get(k), list) for k in categories))
        self._node = {k: entries for n in view.records for k in ('users', 'places', 'hashtags')
                      if isinstance(entries := n.get(k), list)}
        if not self._node:
            raise BadResponseException('No identifiable search results on browser page.')

    def get_profiles(self) -> Iterator[Profile]:
        """
        Provides the :class:`Profile` instances from the search result.
        """
        for user in self._node.get('users', []):
            user_node = user['user']
            if 'pk' in user_node:
                user_node['id'] = user_node['pk']
            yield Profile(self._context, user_node)

    def get_prefixed_usernames(self) -> Iterator[str]:
        """
        Provides all profile names from the search result that start with the search string.
        """
        for user in self._node.get('users', []):
            username = user.get('user', {}).get('username', '')
            if username.startswith(self._searchstring):
                yield username

    def get_locations(self) -> Iterator[PostLocation]:
        """
        Provides instances of :class:`PostLocation` from the search result.
        """
        for location in self._node.get('places', []):
            place = location.get('place', {})
            slug = place.get('slug')
            loc = place.get('location', {})
            yield PostLocation(int(loc['pk']), loc['name'], slug, None, loc.get('lat'), loc.get('lng'))

    def get_hashtag_strings(self) -> Iterator[str]:
        """
        Provides the hashtags from the search result as strings.
        """
        for hashtag in self._node.get('hashtags', []):
            name = hashtag.get('hashtag', {}).get('name')
            if name:
                yield name

    def get_hashtags(self) -> Iterator[Hashtag]:
        """
        Provides the hashtags from the search result.

        .. versionadded:: 4.4
        """
        for hashtag in self._node.get('hashtags', []):
            node = hashtag.get('hashtag', {})
            if 'name' in node:
                yield Hashtag(self._context, node)

    @property
    def searchstring(self) -> str:
        """
        The string that was searched for on Instagram to produce this :class:`TopSearchResults` instance.
        """
        return self._searchstring


class TitlePic:
    def __init__(self, profile: Optional[Profile], target: Union[str, Path], typename: str,
                 filename: str, date_utc: Optional[datetime]):
        self._profile = profile
        self._target = target
        self._typename = typename
        self._filename = filename
        self._date_utc = date_utc

    @property
    def profile(self) -> Union[str, Path]:
        return self._profile.username.lower() if self._profile is not None else self._target

    @property
    def owner_username(self) -> Union[str, Path]:
        return self.profile

    @property
    def owner_id(self) -> Union[str, Path]:
        return str(self._profile.userid) if self._profile is not None else self._target

    @property
    def target(self) -> Union[str, Path]:
        return self._target

    @property
    def typename(self) -> str:
        return self._typename

    @property
    def filename(self) -> str:
        return self._filename

    @property
    def date_utc(self) -> Optional[datetime]:
        return self._date_utc

    @property
    def date(self) -> Optional[datetime]:
        return self.date_utc

    @property
    def date_local(self) -> Optional[datetime]:
        return self._date_utc.astimezone() if self._date_utc is not None else None


JsonExportable = Union[Post, Profile, StoryItem, Hashtag, FrozenNodeIterator]


def get_json_structure(structure: JsonExportable) -> dict:
    """Returns Instaloader JSON structure for a :class:`Post`, :class:`Profile`, :class:`StoryItem`, :class:`Hashtag`
     or :class:`FrozenNodeIterator` so that it can be loaded by :func:`load_structure`.

    :param structure: :class:`Post`, :class:`Profile`, :class:`StoryItem` or :class:`Hashtag`

    .. versionadded:: 4.8
    """
    return {
        'node': structure._asdict(),
        'instaloader': {'version': __version__, 'node_type': structure.__class__.__name__}
    }


def save_structure_to_file(structure: JsonExportable, filename: str) -> None:
    """Saves a :class:`Post`, :class:`Profile`, :class:`StoryItem`, :class:`Hashtag` or :class:`FrozenNodeIterator` to a
    '.json' or '.json.xz' file such that it can later be loaded by :func:`load_structure_from_file`.

    If the specified filename ends in '.xz', the file will be LZMA compressed. Otherwise, a pretty-printed JSON file
    will be created.

    :param structure: :class:`Post`, :class:`Profile`, :class:`StoryItem` or :class:`Hashtag`
    :param filename: Filename, ends in '.json' or '.json.xz'
    """
    json_structure = get_json_structure(structure)
    compress = filename.endswith('.xz')
    if compress:
        with lzma.open(filename, 'wt', check=lzma.CHECK_NONE) as fp:
            json.dump(json_structure, fp=fp, separators=(',', ':'))
    else:
        with open(filename, 'wt') as fp:
            json.dump(json_structure, fp=fp, indent=4, sort_keys=True)


def load_structure(context: InstaloaderContext, json_structure: dict) -> JsonExportable:
    """Loads a :class:`Post`, :class:`Profile`, :class:`StoryItem`, :class:`Hashtag` or :class:`FrozenNodeIterator` from
    a json structure.

    :param context: :attr:`Instaloader.context` linked to the new object, used for additional queries if necessary.
    :param json_structure: Instaloader JSON structure

    .. versionadded:: 4.8
    """
    if 'node' in json_structure and 'instaloader' in json_structure and \
            'node_type' in json_structure['instaloader']:
        node_type = json_structure['instaloader']['node_type']
        if node_type == "Post":
            return Post(context, json_structure['node'])
        elif node_type == "Profile":
            return Profile(context, json_structure['node'])
        elif node_type == "StoryItem":
            return StoryItem(context, json_structure['node'])
        elif node_type == "Hashtag":
            return Hashtag(context, json_structure['node'])
        elif node_type == "FrozenNodeIterator":
            if not 'first_node' in json_structure['node']:
                json_structure['node']['first_node'] = None
            return FrozenNodeIterator(**json_structure['node'])
    elif 'shortcode' in json_structure:
        return Post.from_shortcode(context, json_structure['shortcode'])
    raise InvalidArgumentException("Passed json structure is not an Instaloader JSON")


def load_structure_from_file(context: InstaloaderContext, filename: str) -> JsonExportable:
    """Loads a :class:`Post`, :class:`Profile`, :class:`StoryItem`, :class:`Hashtag` or :class:`FrozenNodeIterator` from
    a '.json' or '.json.xz' file that has been saved by :func:`save_structure_to_file`.

    :param context: :attr:`Instaloader.context` linked to the new object, used for additional queries if necessary.
    :param filename: Filename, ends in '.json' or '.json.xz'
    """
    compressed = filename.endswith('.xz')
    if compressed:
        fp = lzma.open(filename, 'rt')
    else:
        fp = open(filename, 'rt')
    json_structure = json.load(fp)
    fp.close()
    return load_structure(context, json_structure)
