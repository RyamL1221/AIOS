"""Read-time estimators over the fast-loop statistics (Subtask 14).

Pure functions over stored counts (``LearnerStore`` rows or plain
dicts). Nothing here writes. Every estimate carries its evidence ``n``
and a credible interval, so a consumer (the Subtask-16 batch loop) can
refuse to act on thin evidence.

Usage rates are corrected for the usage labeler's noise. With a labeler
that calls a truly-used memory "used" with probability ``1 - FNR`` and
a truly-unused one with probability ``FPR``, the observed rate is
``p_obs = p (1 - FNR) + (1 - p) FPR``, so::

    p = (p_obs - FPR) / (1 - FPR - FNR)      clipped to [0, 1]

The interval is a Beta posterior on ``p_obs`` (uniform prior,
``Beta(used + 1, unused + 1)``) mapped through the same monotone
correction. FPR / FNR are per memory type
(``memory.gate_learner.labeler_noise``, defaults from the Subtask-10
held-out validation).

Miss rates use the weighted miss sums (reliability weight per fact
category), as a Beta posterior on ``weighted_misses / n``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from scipy.stats import beta as _beta

from aios.memory.learner.store import (
    FL_MICRO,
    GATE_BUDGET,
    GATE_NOVELTY,
    GATE_REDUNDANCY,
    GATE_RETRIEVAL,
)

DEFAULT_LEVEL = 0.9


@dataclass(frozen=True)
class Estimate:
    """A rate with its interval and evidence.

    ``p`` is the (corrected, for usage rates) point estimate, ``None``
    when ``n == 0``; ``lo`` / ``hi`` bound it at credibility ``level``.
    ``p_obs`` / ``obs_lo`` / ``obs_hi`` are the uncorrected rate and its
    interval. ``n`` is the evidence (labels, drops, rejects; discounted
    counts give a fractional ``n``).
    """

    p: Optional[float]
    lo: float
    hi: float
    n: float
    p_obs: Optional[float]
    obs_lo: float
    obs_hi: float
    level: float = DEFAULT_LEVEL

    def width(self) -> float:
        return self.hi - self.lo


def beta_interval(successes: float, failures: float,
                  level: float = DEFAULT_LEVEL) -> Tuple[float, float]:
    """Credible interval of ``Beta(s + 1, f + 1)`` at ``level``.

    Equal-tailed, except with no successes (no failures) it is one-sided
    from 0 (up to 1): the equal-tailed interval would exclude the
    observed rate of 0 (1).
    """
    s = max(float(successes), 0.0)
    f = max(float(failures), 0.0)
    a, b = s + 1.0, f + 1.0
    if s == 0 and f > 0:
        return 0.0, float(_beta.ppf(level, a, b))
    if f == 0 and s > 0:
        return float(_beta.ppf(1.0 - level, a, b)), 1.0
    tail = (1.0 - level) / 2.0
    return float(_beta.ppf(tail, a, b)), float(_beta.ppf(1.0 - tail, a, b))


def correct_rate(p_obs: float, fpr: float, fnr: float) -> float:
    """Invert labeler noise: ``(p_obs - fpr) / (1 - fpr - fnr)``,
    clipped to [0, 1]."""
    denom = 1.0 - fpr - fnr
    if denom <= 0:
        raise ValueError("fpr + fnr must be < 1")
    return min(1.0, max(0.0, (p_obs - fpr) / denom))


def corrected_usage_rate(used: float, unused: float, fpr: float,
                         fnr: float, level: float = DEFAULT_LEVEL
                         ) -> Estimate:
    """Noise-corrected usage rate from labeled-used / labeled-unused
    counts (raw or discounted)."""
    used = max(float(used), 0.0)
    unused = max(float(unused), 0.0)
    n = used + unused
    obs_lo, obs_hi = beta_interval(used, unused, level)
    if n <= 0:
        return Estimate(None, 0.0, 1.0, 0.0, None, obs_lo, obs_hi, level)
    p_obs = used / n
    return Estimate(
        p=correct_rate(p_obs, fpr, fnr),
        lo=correct_rate(obs_lo, fpr, fnr),
        hi=correct_rate(obs_hi, fpr, fnr),
        n=n, p_obs=p_obs, obs_lo=obs_lo, obs_hi=obs_hi, level=level,
    )


def rate(successes: float, n: float, level: float = DEFAULT_LEVEL
         ) -> Estimate:
    """Uncorrected rate ``successes / n`` with a Beta interval."""
    n = max(float(n), 0.0)
    s = min(max(float(successes), 0.0), n)
    lo, hi = beta_interval(s, n - s, level)
    if n <= 0:
        return Estimate(None, 0.0, 1.0, 0.0, None, lo, hi, level)
    return Estimate(s / n, lo, hi, n, s / n, lo, hi, level)


# ---------------------------------------------------------------------------
# Row adapters
# ---------------------------------------------------------------------------
def _counts(row: Dict[str, Any], names, discounted: bool):
    src = row.get("discounted") if "discounted" in row else row.get(
        "fl_discounted")
    if discounted:
        src = src or {}
        return [float(src.get(n, 0.0)) for n in names]
    return [float(row.get(n, 0) or 0) for n in names]


def _noise(noise, memory_type) -> Tuple[float, float]:
    """``noise`` is a FastLoopConfig or a {memory_type: {fpr, fnr}} map."""
    if hasattr(noise, "noise"):
        return noise.noise(memory_type)
    rates = noise.get(memory_type or "", noise.get("default"))
    return float(rates["fpr"]), float(rates["fnr"])


def memory_usage(row: Dict[str, Any], noise, discounted: bool = False,
                 level: float = DEFAULT_LEVEL) -> Estimate:
    """Corrected usage rate of one memory (``list_fl_memories`` row)."""
    used, unused = _counts(row, ("fl_used", "fl_unused"), discounted)
    fpr, fnr = _noise(noise, row.get("memory_type"))
    return corrected_usage_rate(used, unused, fpr, fnr, level)


def fact_type_usage(row: Dict[str, Any], noise, discounted: bool = False,
                    level: float = DEFAULT_LEVEL) -> Estimate:
    """Corrected usage rate of a fact type (``list_fact_type_stats``)."""
    used, unused = _counts(row, ("labeled_used", "labeled_unused"),
                           discounted)
    fpr, fnr = _noise(noise, row.get("memory_type"))
    return corrected_usage_rate(used, unused, fpr, fnr, level)


def bin_usage(row: Dict[str, Any], noise, discounted: bool = False,
              level: float = DEFAULT_LEVEL) -> Estimate:
    """Corrected usage rate of the memories a retrieval bin kept and
    injected (``kept_used`` / ``kept_unused``)."""
    used, unused = _counts(row, ("kept_used", "kept_unused"), discounted)
    fpr, fnr = _noise(noise, row.get("memory_type"))
    return corrected_usage_rate(used, unused, fpr, fnr, level)


def bin_miss_rate(row: Dict[str, Any], discounted: bool = False,
                  level: float = DEFAULT_LEVEL) -> Estimate:
    """Weighted miss rate of a gate bin: of the items the gate turned
    away in this bin (retrieval / redundancy: dropped; novelty:
    rejected), the reliability-weighted share later reported missing."""
    gate = row.get("gate")
    if gate == GATE_NOVELTY:
        n, w = _counts(row, ("rejected", "rejected_then_missed_w"),
                       discounted)
    elif gate in (GATE_RETRIEVAL, GATE_REDUNDANCY, GATE_BUDGET):
        n, w = _counts(row, ("dropped", "dropped_then_missed_w"),
                       discounted)
    else:
        raise ValueError(f"unknown gate {gate!r}")
    return rate(w / FL_MICRO, n, level)


def novelty_later_used(row: Dict[str, Any], discounted: bool = False,
                       level: float = DEFAULT_LEVEL) -> Estimate:
    """Share of resolved admits in a novelty bin that were later labeled
    used (``admitted_later_used`` over later-used + never-used).

    Not noise-corrected: "ever labeled used" over several injections
    compounds the labeler's FPR, so this rate is an upper bound on true
    later use.
    """
    used, never = _counts(row, ("admitted_later_used",
                                "admitted_never_used"), discounted)
    return rate(used, used + never, level)


def weighted_misses(miss_map_w: Dict[str, int]) -> Dict[str, float]:
    """Micro-unit weighted miss map -> weights."""
    return {k: v / FL_MICRO for k, v in (miss_map_w or {}).items()}
