import unittest
from unittest.mock import patch

from instaloader.exceptions import RateLimited
from instaloader.instaloadercontext import InstaloaderContext, _retry_after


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

    def test_rate_limit_waits_are_bounded_and_respect_server_hint(self):
        self.ctx.sleep = False
        self.ctx.retry_429 = True
        rate_limit = RateLimited('https://www.instagram.com/one', '5', additional=[
            ('https://www.instagram.com/two', 'Fri, 01 Jan 2027 00:15:00 GMT', 'Fri, 01 Jan 2027 00:00:00 GMT')])
        self.assertEqual(_retry_after('invalid', None), 0)
        self.assertEqual(_retry_after('15', None), 15)
        with patch.object(self.ctx, 'error'), patch.object(self.ctx._transport, 'visit', side_effect=[
                rate_limit, *[RateLimited(rate_limit.url) for _ in range(5)]]) as visit:
            with self.assertRaises(RateLimited):
                self.ctx.browser_page('/limited/')
        self.assertEqual(visit.call_count, 6)
        self.assertEqual(self.now - 100, 900 + 600 + 1200 + 2400 + 3600)
