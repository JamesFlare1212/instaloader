"""Download pictures (or videos) along with their captions and other metadata from Instagram."""


import sys

if sys.version_info < (3, 13):
    raise RuntimeError('This fork requires Python 3.13 or newer.')

__version__ = '4.16+camoufox'


from .exceptions import *
from .instaloader import Instaloader as Instaloader
from .instaloadercontext import (InstaloaderContext as InstaloaderContext,
                                 RateController as RateController)
from .lateststamps import LatestStamps as LatestStamps
from .nodeiterator import (NodeIterator as NodeIterator,
                           FrozenNodeIterator as FrozenNodeIterator,
                           resumable_iteration as resumable_iteration)
from .structures import (Hashtag as Hashtag,
                         Highlight as Highlight,
                         Post as Post,
                         PostSidecarNode as PostSidecarNode,
                         PostComment as PostComment,
                         PostCommentAnswer as PostCommentAnswer,
                         PostLocation as PostLocation,
                         Profile as Profile,
                         Story as Story,
                         StoryItem as StoryItem,
                         TopSearchResults as TopSearchResults,
                         TitlePic as TitlePic,
                         load_structure_from_file as load_structure_from_file,
                         save_structure_to_file as save_structure_to_file,
                         load_structure as load_structure,
                         get_json_structure as get_json_structure)
