import unittest
from unittest.mock import Mock, patch

from instaloader import RateController


class RateWindowsTest(unittest.TestCase):
    def setUp(self):
        self.context = Mock()
        self.rate = RateController(self.context)

    def test_query_windows(self):
        now = 4000.0
        cases = (
            ('other', {'other': [3500.0] * 75}, 166),
            ('other', {'other': [3340.0] * 75}, 0),
            ('iphone', {'iphone': [2300.0] * 199}, 118),
            ('iphone', {'iphone': [2200.0] * 199}, 0),
            ('first', {'first': [3900.0] * 199, 'second': [3500.0] * 76}, 100),
            ('first', {'first': [3900.0] * 199, 'other': [3500.0] * 76}, 0),
            ('first', {'first': [3900.0] * 199, 'iphone': [3500.0] * 76}, 0),
            ('first', {'first': [3900.0] * 199, 'second': [3400.0] * 76}, 0),
            ('first', {'first': [3500.0] * 200, 'second': [3500.0] * 75}, 166),
        )
        for kind, history, delay in cases:
            with self.subTest(kind=kind, keys=list(history), delay=delay):
                self.rate._query_timestamps = history
                self.assertEqual(self.rate.query_waittime(kind, now), delay)

    def test_untracked_deadlines_carry_over_between_query_types(self):
        self.rate._query_timestamps = {'other': [3500.0], 'iphone': [2300.0]}
        self.assertEqual(self.rate.query_waittime('iphone', 4000.0, True), 118)
        self.assertEqual(self.rate.query_waittime('other', 4000.0, True), 166)
        self.assertEqual(self.rate.query_waittime('new', 4100.0), 66)
        self.assertEqual(self.rate.query_waittime('new', 4167.0), 0)
        with self.assertRaises(ValueError):
            self.rate.query_waittime('new', 4167.0, True)

    def test_record_only_after_wait_with_overridden_policy(self):
        self.rate.query_waittime = Mock(return_value=1.25)
        self.rate.sleep = Mock()
        with patch('instaloader.instaloadercontext.time.monotonic', side_effect=[1, 2.25, 10, 11.25]):
            self.rate.wait_before_query('custom')
            self.rate.wait_before_query('custom')
        self.assertEqual(self.rate._query_timestamps['custom'], [2.25, 11.25])
        self.assertEqual(self.rate.sleep.call_count, 2)
        self.context.log.assert_not_called()

    def test_custom_count_and_pruning(self):
        self.rate.count_per_sliding_window = Mock(return_value=2)
        self.rate._query_timestamps = {'custom': [300.0, 400.0, 401.0, 3800.0, 3650.0]}
        self.assertEqual(self.rate.query_waittime('custom', 4000.0), 316)
        self.assertEqual(self.rate._query_timestamps['custom'], [401.0, 3800.0, 3650.0])
        self.rate.count_per_sliding_window.assert_called_once_with('custom')
