"""Tests for the read-time estimators (Subtask 14): the labeler-noise
correction, Beta credible intervals and the row adapters."""
import unittest

from aios.memory.learner.estimators import (
    bin_miss_rate,
    bin_usage,
    correct_rate,
    corrected_usage_rate,
    memory_usage,
    novelty_later_used,
)
from aios.memory.learner.fast_loop import FastLoopConfig
from aios.memory.learner.store import FL_MICRO


class EstimatorTest(unittest.TestCase):

    def test_correction_inverts_labeler_noise(self):
        fpr, fnr = 0.46, 0.02
        for p in (0.0, 0.2, 0.5, 0.9, 1.0):
            p_obs = p * (1 - fnr) + (1 - p) * fpr
            self.assertAlmostEqual(correct_rate(p_obs, fpr, fnr), p)
        self.assertEqual(correct_rate(0.1, fpr, fnr), 0.0)   # clipped

    def test_interval_contains_point_and_shrinks(self):
        small = corrected_usage_rate(6, 4, 0.19, 0.06)
        big = corrected_usage_rate(600, 400, 0.19, 0.06)
        for e in (small, big):
            self.assertLessEqual(e.lo, e.p)
            self.assertLessEqual(e.p, e.hi)
        self.assertLess(big.width(), small.width())
        self.assertEqual((small.n, big.n), (10.0, 1000.0))

    def test_interval_contains_the_point_at_the_boundaries(self):
        # 0 of n (or n of n): the equal-tailed interval would exclude the
        # observed rate; the interval is one-sided there instead.
        from aios.memory.learner.estimators import rate
        none = rate(0, 7)
        self.assertEqual((none.p, none.lo), (0.0, 0.0))
        self.assertLess(none.hi, 0.5)
        allof = rate(7, 7)
        self.assertEqual((allof.p, allof.hi), (1.0, 1.0))
        e = corrected_usage_rate(13, 0, 0.19, 0.06)
        self.assertLessEqual(e.lo, e.p)
        self.assertEqual(e.obs_hi, 1.0)

    def test_no_evidence(self):
        e = corrected_usage_rate(0, 0, 0.2, 0.05)
        self.assertIsNone(e.p)
        self.assertEqual((e.lo, e.hi, e.n), (0.0, 1.0, 0.0))

    def test_row_adapters(self):
        cfg = FastLoopConfig()
        row = {"memory_type": "profile", "fl_used": 8, "fl_unused": 2,
               "fl_discounted": {"fl_used": 4.0, "fl_unused": 1.0}}
        self.assertEqual(memory_usage(row, cfg).n, 10)
        self.assertEqual(memory_usage(row, cfg, discounted=True).n, 5)
        b = {"gate": "retrieval", "memory_type": "profile", "kept_used": 3,
             "kept_unused": 1, "dropped": 4,
             "dropped_then_missed_w": 2 * FL_MICRO, "discounted": {}}
        self.assertEqual(bin_usage(b, cfg).n, 4)
        self.assertAlmostEqual(bin_miss_rate(b).p, 0.5)
        n = {"gate": "novelty", "admitted_later_used": 1,
             "admitted_never_used": 3, "rejected": 2,
             "rejected_then_missed_w": 0, "discounted": {}}
        self.assertAlmostEqual(novelty_later_used(n).p, 0.25)
        self.assertEqual(bin_miss_rate(n).p, 0.0)



if __name__ == "__main__":
    unittest.main()
