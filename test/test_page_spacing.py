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

    def test_work_counts_from_completion_and_rate_deadline_overlaps(self):
        self.ctx.browser_page('/first/')
        self.advance(3)
        self.ctx.browser_page('/second/')
        self.ctx._rate_controller._earliest_next_request_time = 119
        self.ctx.browser_page('/third/')
        self.advance(8)
        self.ctx.browser_page('/fourth/')
        self.assertEqual(self.starts, [100, 106, 119, 129])

    def test_first_page_per_session_and_no_sleep_still_rate_limited(self):
        self.ctx.browser_page('/first/')
        with self.ctx.anonymous_copy():
            self.ctx.browser_page('/first/')
        self.ctx.browser_page('/second/')
        self.ctx.sleep = False
        self.ctx.browser_page('/third/')
        self.ctx._rate_controller._earliest_next_request_time = 120
        self.ctx.browser_page('/fourth/')
        self.assertEqual(self.starts, [100, 102, 106, 108, 120])
