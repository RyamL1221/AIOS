"""Simulation tests for the fast loop and the estimators (Subtask 14).

Each test generates an episode-event stream with known truth
(``aios.memory.learner.sim``), folds it into a store through the fast
loop, and checks the statistics against the truth. Deterministic under
the fixed seeds; the measured numbers are printed (``-s``) and quoted in
docs/FAST_LOOP.md.
"""
import json
import statistics
import unittest

from aios.memory.learner.estimators import bin_usage, memory_usage
from aios.memory.learner.fast_loop import (
    FastLoopConfig,
    FastLoopSubscriber,
    replay_events,
)
from aios.memory.learner.sim import SimConfig, shuffle_late, simulate
from aios.memory.learner.store import FL_MICRO, LearnerStore

CFG = FastLoopConfig()

# A deliberately noisy labeler (the Subtask-10 rates) for the tests that
# show the correction undoing labeler noise; the shipped v2 labeler's
# FPRs (0.02-0.06) leave little bias to demonstrate.
NOISY = {"profile": (0.19, 0.06), "task_context": (0.46, 0.02),
         "conversation": (0.24, 0.04)}
CFG_NOISY = FastLoopConfig(labeler_noise={
    **{mt: {"fpr": f, "fnr": n} for mt, (f, n) in NOISY.items()},
    "default": {"fpr": 0.32, "fnr": 0.029}})


def _store_from(events, cfg=CFG):
    store = LearnerStore(":memory:")
    replay_events(events, store, config=cfg)
    return store


def _snap(store):
    return json.dumps(store.fast_loop_snapshot(), sort_keys=True)


class UsageRecoveryTest(unittest.TestCase):
    """Corrected usage rates recover each memory's true usefulness."""

    @classmethod
    def setUpClass(cls):
        cls.result = simulate(SimConfig(
            seed=0, n_users=20, n_trials=150,
            initial={"profile": 2, "task_context": 2, "conversation": 2},
            conversation_writes=False, missing_facts=False, max_inject=10,
            labeler_noise=NOISY,
        ))
        cls.store = _store_from(cls.result.events, CFG_NOISY)
        cls.rows = cls.store.list_fl_memories()

    def test_corrected_rate_covers_true_p(self):
        covered, errors = 0, []
        for row in self.rows:
            truth = self.result.memories[row["memory_id"]].p
            est = memory_usage(row, CFG_NOISY)
            self.assertGreaterEqual(est.n, 140)
            covered += est.lo <= truth <= est.hi
            errors.append(abs(est.p - truth))
        coverage = covered / len(self.rows)
        print(f"\n[sim] 90% interval coverage of true p: {covered}/"
              f"{len(self.rows)} = {coverage:.3f}; mean |corrected - "
              f"true| = {statistics.mean(errors):.3f}")
        self.assertEqual(len(self.rows), 120)
        self.assertGreaterEqual(coverage, 0.85)

    def test_uncorrected_rate_is_biased(self):
        by_type, covered = {}, 0
        for row in self.rows:
            truth = self.result.memories[row["memory_id"]].p
            est = memory_usage(row, CFG_NOISY)
            by_type.setdefault(row["memory_type"], []).append(
                (est.p_obs - truth, est.p - truth))
            covered += est.obs_lo <= truth <= est.obs_hi
        lines = []
        for mt, pairs in sorted(by_type.items()):
            raw = statistics.mean(d for d, _ in pairs)
            corr = statistics.mean(d for _, d in pairs)
            fpr, fnr = CFG_NOISY.noise(mt)
            # p_obs - p = FPR (1 - p) - FNR p; for p ~ U(0, 1) the mean
            # bias is (FPR - FNR) / 2.
            expected = (fpr - fnr) / 2
            lines.append(f"{mt}: uncorrected bias {raw:+.3f} (expected "
                         f"{expected:+.3f}), corrected {corr:+.3f}")
            self.assertLess(abs(raw - expected), 0.03)
            self.assertLess(abs(corr), 0.03)
            if abs(expected) > 0.05:
                self.assertLess(abs(corr), abs(raw) / 3)
        print("\n[sim] " + "; ".join(lines)
              + f"; uncorrected interval coverage {covered}/"
              f"{len(self.rows)}")
        task = statistics.mean(d for d, _ in by_type["task_context"])
        fpr, fnr = CFG_NOISY.noise("task_context")
        self.assertGreater(task, (fpr - fnr) / 2 - 0.03)  # worst bias
        self.assertLess(covered / len(self.rows), 0.5)


class StepRecoveryTest(unittest.TestCase):
    """Retrieval bins recover a planted similarity-usefulness step."""

    def test_corrected_bin_rate_crosses_half_at_the_step(self):
        cfg = SimConfig(
            seed=3, n_users=10, n_trials=200, initial={"profile": 6},
            conversation_writes=False, missing_facts=False, shape="step",
            step_at=0.55, step_low=0.1, step_high=0.9,
            usefulness_a=1e6, usefulness_b=1e-6,   # p_i = 1
            base_sim_range=(0.3, 0.8), sim_noise=0.1, max_inject=10,
            labeler_noise=NOISY,
        )
        store = _store_from(simulate(cfg).events, CFG_NOISY)
        rows = sorted((b for b in store.list_gate_bins("retrieval")
                       if b["memory_type"] == "profile"),
                      key=lambda b: b["bin"])
        rates = [(b["bin"], bin_usage(b, CFG_NOISY)) for b in rows]
        rates = [(b, e) for b, e in rates if e.n >= 30]
        crossing = next(b for b, e in rates if e.p > 0.5)
        step_bin = CFG.bin(0.55)
        table = ", ".join(
            f"{b * 0.02:.2f}: {e.p_obs:.2f}->{e.p:.2f}"
            for b, e in rates if step_bin - 3 <= b <= step_bin + 3)
        print(f"\n[sim] step at 0.55 (bin {step_bin}); first bin with "
              f"corrected rate > 0.5: {crossing} ({crossing * 0.02:.2f}); "
              f"bin: observed->corrected {table}")
        self.assertLessEqual(abs(crossing - step_bin), 1)
        # Below the step the corrected rate is near 0.1 and above it
        # near 0.9; the uncorrected rate is pulled toward FPR.
        low = [e for b, e in rates if b <= step_bin - 2]
        high = [e for b, e in rates if b >= step_bin + 2]
        self.assertLess(abs(statistics.mean(e.p for e in low) - 0.1), 0.05)
        self.assertLess(abs(statistics.mean(e.p for e in high) - 0.9),
                        0.05)
        self.assertGreater(statistics.mean(e.p_obs for e in low), 0.2)


class StyleNoiseTest(unittest.TestCase):
    """Weighted misses ignore style misses (weight 0)."""

    def test_weighted_misses_unaffected_by_style_noise(self):
        base = dict(seed=11, n_users=3, n_trials=40,
                    similarity_threshold=0.5, novelty_threshold=0.8,
                    redundancy_threshold=0.8)
        quiet = _store_from(simulate(SimConfig(**base)).events)
        noisy = _store_from(simulate(SimConfig(**base,
                                               style_noise=2.0)).events)

        def bins(store, weighted):
            out = {}
            for b in store.list_gate_bins():
                key = (b["gate"], b["memory_type"], b["bin"])
                cols = (("dropped_then_missed_w", "rejected_then_missed_w")
                        if weighted else
                        ("dropped_then_missed", "rejected_then_missed"))
                val = sum(b[c] for c in cols)
                if val:
                    out[key] = val
            return out

        def mem_w(store):
            return {r["memory_id"]: {k: v for k, v in
                                     r["fl_misses_w"].items() if v}
                    for r in store.list_fl_memories()
                    if any(r["fl_misses_w"].values())}

        raw_quiet = sum(bins(quiet, False).values())
        raw_noisy = sum(bins(noisy, False).values())
        style = sum(t["misses"].get("fact:profile_style", 0)
                    for t in noisy.list_trial_stats())
        print(f"\n[sim] style misses injected: {style}; raw bin misses "
              f"{raw_quiet} -> {raw_noisy}; weighted bin misses "
              f"{sum(bins(quiet, True).values()) / FL_MICRO:.2f} -> "
              f"{sum(bins(noisy, True).values()) / FL_MICRO:.2f}")
        self.assertGreater(style, 40)
        self.assertGreater(raw_noisy, raw_quiet)
        self.assertEqual(bins(quiet, True), bins(noisy, True))
        self.assertEqual(mem_w(quiet), mem_w(noisy))


class ChangePointTest(unittest.TestCase):
    """Discounted counts follow a change in usefulness; raw counts lag."""

    def test_discounted_tracks_change_point(self):
        change_at, n_trials = 150, 450
        cfg = SimConfig(
            seed=5, n_users=1, n_trials=n_trials, initial={"profile": 1},
            conversation_writes=False, missing_facts=False,
            change_points=[(0, change_at, 0.1)],
            usefulness_a=1e6, usefulness_b=1e-6,   # p = 1, then 0.1
        )
        result = simulate(cfg)
        mem_id = next(iter(result.memories))
        events = result.events
        store = LearnerStore(":memory:")
        sub = FastLoopSubscriber(store, CFG, asynchronous=False)
        disc_cross = raw_cross = None
        for e in events:
            sub.process(e)
            if e["event"] != "reward":
                continue
            t = int(e["trial_id"])
            if t < change_at:
                continue
            row = store.get_fl_memory(mem_id)
            if disc_cross is None and memory_usage(
                    row, CFG, discounted=True).p < 0.5:
                disc_cross = t - change_at
            if raw_cross is None and memory_usage(row, CFG).p < 0.5:
                raw_cross = t - change_at
        # Profile labeler (v2 defaults, FPR 0.06, FNR 0.138): observed
        # 0.862 before, 0.140 after; corrected 0.5 <=> observed 0.461.
        # Discounted: 0.140 + 0.680 g^k = 0.461 (1 - 0.048 g^k) ->
        # g^k = 0.457 -> k ~ 39 at g = 0.98. Raw: (150 x 0.862 + 0.140 k)
        # / (150 + k) = 0.461 -> k ~ 188.
        print(f"\n[sim] change 1.0 -> 0.1 at trial {change_at}: discounted "
              f"corrected rate < 0.5 after {disc_cross} trials (expected "
              f"~39), raw after {raw_cross} (expected ~188)")
        self.assertIsNotNone(disc_cross)
        self.assertTrue(25 <= disc_cross <= 60, disc_cross)
        self.assertIsNotNone(raw_cross)
        self.assertGreater(raw_cross, 3 * disc_cross)


class ReplayEqualityTest(unittest.TestCase):
    """Online (subscriber, out-of-order usage) == offline replay."""

    @classmethod
    def setUpClass(cls):
        cls.events = simulate(SimConfig(
            seed=21, n_users=3, n_trials=40, similarity_threshold=0.5,
            novelty_threshold=0.8, redundancy_threshold=0.8,
        )).events
        cls.replayed = _snap(_store_from(cls.events))

    def _online(self, events):
        store = LearnerStore(":memory:")
        sub = FastLoopSubscriber(store, CFG, asynchronous=False)
        for e in events:
            sub.on_event(e)
        sub.drain()
        return _snap(store)

    def test_online_equals_replay(self):
        self.assertEqual(self._online(self.events), self.replayed)

    def test_shuffled_usage_arrival(self):
        for seed in range(3):
            shuffled = shuffle_late(self.events, seed=seed, max_shift=40)
            moved = sum(1 for a, b in zip(shuffled, self.events)
                        if a is not b)
            self.assertGreater(moved, 0)
            self.assertEqual(self._online(shuffled), self.replayed)

    def test_shuffled_late_writes_and_usage(self):
        shuffled = shuffle_late(self.events, seed=9,
                                types=("usage", "miss"), max_shift=15)
        self.assertEqual(self._online(shuffled), self.replayed)

    def test_duplicate_events_do_not_double_count(self):
        doubled = [e for ev in self.events for e in (ev, dict(ev))]
        self.assertEqual(self._online(doubled), self.replayed)
        twice = self.events + self.events
        self.assertEqual(self._online(twice), self.replayed)


if __name__ == "__main__":
    unittest.main()
