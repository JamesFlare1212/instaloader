import unittest
from unittest.mock import patch

from instaloader.instaloadercontext import InstaloaderContext


class PageSpacingTest(unittest.TestCase):
    def setUp(self):
        self.ctx = InstaloaderContext()
        self.addCleanup(self.ctx.close)
        self.now = 100.0
        self.starts = []
        for target, kwargs in (
            ('time.monotonic', {'side_effect': lambda: self.now}),
            ('time.sleep', {'side_effect': self.advance}),
            ('random.triangular', {'return_value': 4}),
        ):
            mock = patch('instaloader.instaloadercontext.' + target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)
        visit = patch.object(self.ctx._transport, 'visit', side_effect=self.visit)
        visit.start()
        self.addCleanup(visit.stop)

    def advance(self, seconds):
        self.now += seconds

    def visit(self, *_):
        self.starts.append(self.now)
        self.advance(2)

    def test_work_counts_from_completion(self):
        self.ctx.browser_page('/first/')
        self.advance(3)
        self.ctx.browser_page('/second/')
        self.ctx.browser_page('/third/')
        self.advance(8)
        self.ctx.browser_page('/fourth/')
        self.assertEqual(self.starts, [100, 106, 112, 122])

    def test_unavailable_page_still_spaces_next_candidate(self):
        from instaloader.browserpages import PageIdentityUnavailable
        with patch.object(self.ctx._transport, 'visit', side_effect=PageIdentityUnavailable):
            with self.assertRaises(PageIdentityUnavailable):
                self.ctx.browser_page('/gone/')
        self.ctx.browser_page('/next/')
        self.assertEqual(self.starts, [104])

    def test_first_page_per_session_and_no_sleep_skips_spacing(self):
        self.ctx.browser_page('/first/')
        with self.ctx.anonymous_copy():
            self.ctx.browser_page('/first/')
        self.ctx.browser_page('/second/')
        self.ctx.sleep = False
        self.ctx.browser_page('/third/')
        self.ctx.browser_page('/fourth/')
        self.assertEqual(self.starts, [100, 102, 106, 108, 110])
