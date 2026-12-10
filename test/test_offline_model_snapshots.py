import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from instaloader import (Hashtag, Highlight, InvalidArgumentException, NodeIterator, Post, Profile, Story, StoryItem,
                         get_json_structure, load_structure, load_structure_from_file, save_structure_to_file)
from instaloader.sectioniterator import SectionIterator


class ModelSnapshotsTest(unittest.TestCase):
    def test_caption_sources_and_printable_name(self):
        for cls in (Post, StoryItem):
            for edges, fallback, caption, printable in (
                ([{'node': {'text': 'e\u0301/#Tag\n\n@User'}}], 'ignored', 'é/#Tag\n\n@User', 'é∕#Tag @User'),
                ([{'node': {'text': None}}], 'ignored', None, ''),
                ([], 'x' * 31, 'x' * 31, 'x' * 31),
                ([], 'x' * 32, 'x' * 32, 'x' * 30 + '…'),
                ([], '', '', ''),
            ):
                with self.subTest(cls=cls, edges=edges, fallback=fallback):
                    obj = cls(None, {'shortcode': 'B', 'edge_media_to_caption': {'edges': edges}, 'caption': fallback})
                    self.assertEqual((obj.caption, obj.pcaption), (caption, printable))
            self.assertIsNone(cls(None, {'shortcode': 'B'}).caption)
            with self.assertRaises(KeyError):
                _ = cls(None, {'shortcode': 'B', 'edge_media_to_caption': {}}).caption

    def test_serialized_nodes_and_location(self):
        mobile = {'marker': 17}
        owner = {'id': '8', 'username': 'Mixed', 'iphone_struct': mobile}
        profile = Profile(None, {**owner, 'edge_owner_to_timeline_media': {'count': 9}})
        location = {'pk': '7', 'name': 'Here', 'lat': 0.0}
        post = {'shortcode': 'B', 'id': '1', 'location': location, 'iphone_struct': mobile}
        story = {'id': '5', 'iphone_struct': mobile}
        cases = ((profile, owner), (Post(None, post, profile), {**post, 'owner': owner}),
                 (StoryItem(None, story, profile), {**story, 'owner': owner}),
                 (Hashtag(None, {'name': 'Tag', 'recent': [1], 'top': [2]}), {'name': 'Tag'}))
        with tempfile.TemporaryDirectory() as directory:
            for obj, expected in cases:
                if isinstance(obj, Post):
                    self.assertEqual((obj.location.id, obj.location.lat), (7, 0.0))
                for suffix in ('.json', '.json.xz'):
                    with self.subTest(model=type(obj), suffix=suffix):
                        path = str(Path(directory, 'data' + suffix))
                        save_structure_to_file(obj, path)
                        loaded = load_structure_from_file(None, path)
                        self.assertIs(type(loaded), type(obj))
                        self.assertEqual(get_json_structure(loaded)['node'], expected)
        self.assertEqual(profile.mediacount, 9)

    def test_selected_sidecar_video_hydrates_only_when_needed(self):
        image = {'node': {'is_video': False, 'display_url': 'image'}}
        video = {'is_video': True, 'display_url': 'cover'}
        post = Post(None, {'shortcode': 'B', '__typename': 'GraphSidecar',
                           'edge_sidecar_to_children': {'edges': [image, {'node': video}]}})
        detail = {'edge_sidecar_to_children': {'edges': [image, {'node': dict(video, video_url='video')}]}}
        with patch('instaloader.browserpages.post_data', return_value=detail) as fetch:
            self.assertFalse(next(post.get_sidecar_nodes(end=0)).is_video)
            fetch.assert_not_called()
            self.assertEqual(next(post.get_sidecar_nodes(start=1)).video_url, 'video')
            fetch.assert_called_once_with(None, '/p/B/', 'B')

    def test_observed_hashtag_aliases_do_not_fetch(self):
        tag = Hashtag(None, {'name': 'Tag', 'following': False, 'media_count': 0})
        self.assertIs(tag.is_following, False)
        self.assertEqual(tag.mediacount, 0)

    def test_public_story_uses_profile_links(self):
        node = {'id': '9', 'username': 'Owner'}
        for links, visible in (([], False), (['/stories/owner/'], True)):
            context = SimpleNamespace(profile_id_cache={})
            with patch('instaloader.browserpages.profile_data', return_value=(node, links, None)) as fetch:
                profile = Profile(context, node)
                self.assertIs(profile.has_public_story, visible)
                self.assertIs(profile.has_public_story, visible)
                fetch.assert_called_once_with(context, 'Owner')

    def test_story_and_highlight_order(self):
        owner = {'id': '9', 'username': 'Owner'}
        items = [{'id': '12'}, {'id': '7'}]
        story = Story(None, {'user': owner, 'items': items})
        highlight = Highlight(None, {'id': '2', 'owner': owner, 'items': items})
        for obj, ids, identity in ((story, [7, 12], '9712'), (highlight, [12, 7], 2)):
            self.assertEqual([item.mediaid for item in obj.get_items()], ids)
            self.assertEqual((obj.owner_username, obj.itemcount, obj.unique_id), ('owner', 2, identity))


class IteratorSnapshotsTest(unittest.TestCase):
    def nodes(self, data, first=None):
        return NodeIterator(SimpleNamespace(username='me'), 'hash', dict, lambda n: n['id'],
                            first_data=data, is_first=first, doc_id='doc')

    def test_first_item_and_replay_after_thaw(self):
        data = {'count': 7, 'edges': [{'node': {'id': i}} for i in (3, 5, 2)]}
        for checker, expected in ((None, 3), (lambda x, old: old is None or x > old, 5)):
            iterator = self.nodes(data, checker)
            self.assertIs(iter(iterator), iterator)
            self.assertEqual((iterator.count, iterator.total_index, iterator.first_item), (7, 0, None))
            self.assertEqual([next(iterator), next(iterator)], [3, 5])
            frozen = iterator.freeze()
            self.assertEqual((frozen.first_node, frozen.total_index), ({'id': expected}, 1))
            self.assertEqual(frozen.remaining_data, {'count': 7, 'edges': data['edges'][1:]})
            with self.assertRaisesRegex(InvalidArgumentException, 'already-used'):
                iterator.thaw(frozen)
            other = self.nodes(data, checker)
            with self.assertRaisesRegex(InvalidArgumentException, 'Mismatching'):
                other.thaw(frozen._replace(doc_id='wrong'))
            other.thaw(load_structure(None, get_json_structure(frozen)))
            self.assertEqual((other.magic, other.total_index, other.first_item), (iterator.magic, 1, expected))
            self.assertEqual(list(other), [5, 2])
            self.assertEqual((other.total_index, other.first_item), (3, expected))

    def test_sections_and_raw_pagination(self):
        sections = [{'layout_content': {'medias': [{'media': i} for i in page]}} for page in ([4, 2], [6])]

        def pages(data):
            return SectionIterator(None, dict, str, '/unused/', first_data=data)

        iterator = pages({'sections': sections, 'more_available': False})
        self.assertIs(iter(iterator), iterator)
        self.assertEqual(list(iterator), ['4', '2', '6'])
        for run, error in ((lambda: pages(None), 'Raw section queries'),
                           (lambda: next(pages({'sections': [], 'more_available': True, 'next_max_id': 'x'})),
                            'Raw section queries'),
                           (lambda: self.nodes(None), 'require a page snapshot'),
                           (lambda: next(self.nodes({'edges': [], 'page_info': {'has_next_page': True,
                                                                               'end_cursor': 'x'}})),
                            'require a page snapshot')):
            with self.assertRaisesRegex(InvalidArgumentException, error):
                run()
