"""The learner's batch loop (Subtask 16): propose, guard, roll back.

Every ``batch_size`` trials of an llm_core (counted on the fast loop's
core clock), the batch loop reads the fast-loop statistics, asks a
:class:`Proposer` for new gate settings and applies at most ONE change
per llm_core at a time. A change is kept only if a quality guardrail
holds over the next ``guard_window`` trials that ran under it;
otherwise the previous settings are restored exactly and the parameter
is held for ``cooldown`` batches.

Parameters are ``(gate, llm_core, memory_type)`` thresholds for the
three gates: ``similarity`` and ``novelty`` per memory type
(:data:`MEMORY_TYPES`), ``redundancy`` per model (memory type ``""``).
Their initial values are the static tuned thresholds
(``memory.static_thresholds``, resolved as the static policy would);
the store keeps only values a batch changed (``bl_settings``), plus the
full settings of every version (``bl_versions``), the settings history
with provenance (``bl_history``), the per-core state (``bl_state``)
and one row per trial (``bl_trials``, also the exploration ledger).

It runs off the request path, inside the fast-loop subscriber, right
after the fast loop applies a trial (:meth:`BatchLoop.on_trial_applied`
is a fast-loop trial hook), so its inputs are deterministic functions
of the episode log: replaying a run's log through the fast loop with a
batch loop attached reproduces the settings trajectory.

Exploration (:class:`aios.memory.gating.learner_policy.LearnerPolicy`):
a trial may run with one parameter one step looser. Such trials are
flagged by an ``explore`` episode event, recorded in ``bl_trials`` and
excluded from the guardrail windows; their statistics feed the fast
loop like any other trial (that is their purpose).

The guardrail compares the mean judge reward of the first
``guard_window`` non-exploration trials under the new settings with the
last ``reference_window`` non-exploration trials under the last
accepted settings: bootstrap lower bound (at ``guard_level``) of the
difference ``post - reference`` must be ``>= -epsilon``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from aios.memory.learner.estimators import (
    Estimate, corrected_usage_rate, rate,
)
from aios.memory.learner.store import (
    FL_MICRO, GATE_BUDGET, GATE_NOVELTY, GATE_REDUNDANCY, GATE_RETRIEVAL,
)

# NOT under ``aios.*``: the golden tests capture every ``aios.*`` record.
logger = logging.getLogger("episode_log.batch_loop")

SIMILARITY = "similarity"
NOVELTY = "novelty"
REDUNDANCY = "redundancy"
GATES = (SIMILARITY, NOVELTY, REDUNDANCY)
# Not a gate: the injector's token budget / max_memories cuts (read-only
# evidence for the cost-aware proposer).
BUDGET = "budget"
# Fast-loop bin table per gate.
BIN_GATE = {SIMILARITY: GATE_RETRIEVAL, NOVELTY: GATE_NOVELTY,
            REDUNDANCY: GATE_REDUNDANCY, BUDGET: GATE_BUDGET}
MEMORY_TYPES = ("profile", "task_context", "conversation")
# A threshold that turns a gate off: novelty admits every write,
# redundancy drops no pair (similarity's off value is 0.0).
OPEN = 1.01
# The fast loop's bins cover [0, 1.02).
BIN_TOP = 1.02
_EPS = 1e-9

Param = Tuple[str, str, str]   # (gate, llm_core, memory_type)
PROPOSERS = ("cost_aware", "generic")


def parameters(llm_core: str) -> List[Param]:
    """Every learnable parameter of one llm_core, in a fixed order."""
    return ([(SIMILARITY, llm_core, mt) for mt in MEMORY_TYPES]
            + [(NOVELTY, llm_core, mt) for mt in MEMORY_TYPES]
            + [(REDUNDANCY, llm_core, "")])


def param_key(param: Param) -> str:
    """``"gate|memory_type"`` (the per-core settings key)."""
    return f"{param[0]}|{param[2]}"


def looser_direction(gate: str) -> int:
    """+1 when a higher threshold keeps more (novelty, redundancy), -1
    when a lower one does (similarity)."""
    return -1 if gate == SIMILARITY else 1


def snap(value: float, width: float) -> float:
    """Round to the bin grid; a value above 1.0 is :data:`OPEN`."""
    if value > 1.0 + _EPS:
        return OPEN
    return round(round(value / width) * width, 6)


def clamp(value: float) -> float:
    return min(OPEN, max(0.0, value))


def looser_value(gate: str, value: float, max_step: float,
                 width: float) -> float:
    """One step (``max_step``, snapped to the grid) looser."""
    if looser_direction(gate) < 0:
        return clamp(snap(max(0.0, value - max_step), width))
    return clamp(snap(value + max_step, width))


def _unit_hash(*parts: Any) -> float:
    """Deterministic uniform [0, 1) from ``parts``."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2 ** 64


def _seed(*parts: Any) -> int:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:8], "big")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
ANCHOR_UPDATES = ("best_mean", "significant", "fixed")
REMOVAL_GUARDS = ("off", "cost_benefit", "usage_only")
# The fixed anchor keeps at most this many trials.
ANCHOR_MAX_TRIALS = 160


class BatchLoopConfigError(ValueError):
    """Raised for an invalid ``memory.gate_learner.batch_loop`` block."""


@dataclass(frozen=True)
class BatchLoopConfig:
    """Validated ``memory.gate_learner.batch_loop`` settings.

    ``reference_window`` defaults to ``guard_window``. ``level`` is the
    credibility of the evidence intervals; ``guard_level`` that of the
    guardrail's bootstrap lower bound.
    """

    enabled: bool = False
    batch_size: int = 20
    min_evidence: float = 20.0
    max_step: float = 0.1
    max_drop_usage: float = 0.1
    max_drop_miss: float = 0.05
    # Guardrail defaults (Subtask 16 review): 40 trials under a change vs
    # 80 under the accepted settings, 0.25-point margin. At pm_v1 reward
    # noise this rolls back ~11% of no-effect changes (20 vs 20 / 0.15:
    # ~67%); see docs/BATCH_LOOP.md.
    guard_window: int = 40
    reference_window: Optional[int] = 80
    epsilon: float = 0.25
    guard_level: float = 0.9
    cooldown: int = 3
    explore_rate: float = 0.05
    bootstrap_samples: int = 2000
    seed: int = 0
    discounted: bool = True
    level: float = 0.9
    # Subtask 16 follow-up: which proposer ("cost_aware" saves tokens
    # and lets the guardrail judge quality; "generic" tightens only
    # where usage is low, the first pilot's), and the traffic a
    # parameter needs in the evidence window (discounted items its gate
    # scored) before anything is proposed for it.
    proposer: str = "cost_aware"
    min_traffic: float = 1.0
    # Every guardrail decision must also be non-inferior to an anchor
    # window (the cumulative anchor); false only for the before /
    # after comparison.
    anchor: bool = True
    # When the anchor moves to an accepted change: "best_mean" (its
    # post-window mean is higher; biased upward by noise),
    # "significant" (the one-sided lower bound, at guard_level, of
    # mean(post) - mean(anchor) is > 0) or "fixed" (never: the anchor
    # is every non-exploration trial under the starting settings, up
    # to ANCHOR_MAX_TRIALS, collected until the first guarded change
    # is applied; the default, chosen by the anchor study in
    # docs/BATCH_LOOP.md).
    anchor_update: str = "fixed"
    # Non-inferiority margin of the anchor check; None = epsilon.
    anchor_epsilon: Optional[float] = 0.35
    # Cost-aware: the least estimated tokens a tightening must save per
    # trial to be proposed (smaller ones would spend a guardrail window
    # on a change too small to matter).
    min_token_saving: float = 20.0
    # Removal guard (known issue 34): a cost-aware tightening that would
    # drop more than ``removal_share`` of a memory type's injected items
    # is refused unless it saves at least ``removal_min_saving`` tokens
    # per trial or the type's noise-corrected usage upper bound is <=
    # ``max_drop_usage`` ("cost_benefit", the default chosen by the
    # removal-guard study in docs/BATCH_LOOP.md); "usage_only" requires
    # the usage bound; "off" does not check.
    removal_guard: str = "cost_benefit"
    removal_share: float = 0.5
    removal_min_saving: float = 150.0
    # Early stop: after ``early_stop_trials`` non-exploration trials
    # under a pending change (0 = off), roll it back at once if the
    # one-sided lower bound of mean(post) - mean(reference) is below
    # ``-early_stop_margin`` (severe harm only; the normal decision is
    # unchanged). Checked once per change.
    early_stop_trials: int = 10
    early_stop_margin: float = 1.0

    _KEYS = ("enabled", "batch_size", "min_evidence", "max_step",
             "max_drop_usage", "max_drop_miss", "guard_window",
             "reference_window", "epsilon", "guard_level", "cooldown",
             "explore_rate", "bootstrap_samples", "seed", "discounted",
             "level", "proposer", "min_traffic", "min_token_saving",
             "anchor", "anchor_update", "anchor_epsilon",
             "removal_guard", "removal_share", "removal_min_saving",
             "early_stop_trials", "early_stop_margin")

    @property
    def ref_window(self) -> int:
        return int(self.reference_window or self.guard_window)

    @classmethod
    def from_config(cls, memory_config: Optional[Dict[str, Any]]
                    ) -> "BatchLoopConfig":
        """Build from the ``memory`` config dict; any invalid value
        raises :class:`BatchLoopConfigError` naming the key."""
        gl = (memory_config or {}).get("gate_learner") or {}
        block = gl.get("batch_loop") if isinstance(gl, dict) else None
        if block is None:
            block = {}
        if not isinstance(block, dict):
            raise BatchLoopConfigError(
                "memory.gate_learner.batch_loop must be a mapping")
        problems: List[str] = []
        unknown = sorted(set(block) - set(cls._KEYS))
        if unknown:
            problems.append(f"unknown key(s) {unknown}; valid keys: "
                            f"{list(cls._KEYS)}")
        d = cls()
        out: Dict[str, Any] = {}

        def _bool(key):
            v = block.get(key, getattr(d, key))
            if not isinstance(v, bool):
                problems.append(f"{key}={v!r} must be true or false")
                return getattr(d, key)
            return v

        def _int(key, lo, allow_none=False):
            v = block.get(key, getattr(d, key))
            if v is None and allow_none:
                return None
            if isinstance(v, bool) or not isinstance(v, int) or v < lo:
                problems.append(f"{key}={v!r} must be an integer >= {lo}")
                return getattr(d, key)
            return v

        def _num(key, lo, hi, lo_open=False, hi_open=False):
            v = block.get(key, getattr(d, key))
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                problems.append(f"{key}={v!r} must be a number")
                return getattr(d, key)
            ok = ((v > lo) if lo_open else (v >= lo)) and (
                (v < hi) if hi_open else (v <= hi))
            if not ok:
                problems.append(
                    f"{key}={v!r} must be in {'(' if lo_open else '['}"
                    f"{lo}, {hi}{')' if hi_open else ']'}")
                return getattr(d, key)
            return float(v)

        out["enabled"] = _bool("enabled")
        out["discounted"] = _bool("discounted")
        out["anchor"] = _bool("anchor")
        out["batch_size"] = _int("batch_size", 1)
        out["guard_window"] = _int("guard_window", 2)
        out["reference_window"] = _int("reference_window", 2,
                                       allow_none=True)
        out["cooldown"] = _int("cooldown", 0)
        out["bootstrap_samples"] = _int("bootstrap_samples", 100)
        out["seed"] = _int("seed", 0)
        out["min_evidence"] = _num("min_evidence", 0.0, 1e9, lo_open=True)
        out["max_step"] = _num("max_step", 0.0, OPEN, lo_open=True)
        out["max_drop_usage"] = _num("max_drop_usage", 0.0, 1.0)
        out["max_drop_miss"] = _num("max_drop_miss", 0.0, 1.0)
        out["epsilon"] = _num("epsilon", 0.0, 5.0)
        out["guard_level"] = _num("guard_level", 0.5, 1.0, hi_open=True)
        out["level"] = _num("level", 0.5, 1.0, hi_open=True)
        out["explore_rate"] = _num("explore_rate", 0.0, 1.0, hi_open=True)
        out["min_traffic"] = _num("min_traffic", 0.0, 1e9)
        out["min_token_saving"] = _num("min_token_saving", 0.0, 1e9)
        out["removal_share"] = _num("removal_share", 0.0, 1.0)
        out["removal_min_saving"] = _num("removal_min_saving", 0.0, 1e9)
        out["early_stop_trials"] = _int("early_stop_trials", 0)
        out["early_stop_margin"] = _num("early_stop_margin", 0.0, 5.0)
        rg = block.get("removal_guard", d.removal_guard)
        if rg not in REMOVAL_GUARDS:
            problems.append(f"removal_guard={rg!r} must be one of "
                            f"{list(REMOVAL_GUARDS)}")
            rg = d.removal_guard
        out["removal_guard"] = rg
        proposer = block.get("proposer", d.proposer)
        if proposer not in PROPOSERS:
            problems.append(f"proposer={proposer!r} must be one of "
                            f"{list(PROPOSERS)}")
            proposer = d.proposer
        out["proposer"] = proposer
        au = block.get("anchor_update", d.anchor_update)
        if au not in ANCHOR_UPDATES:
            problems.append(f"anchor_update={au!r} must be one of "
                            f"{list(ANCHOR_UPDATES)}")
            au = d.anchor_update
        out["anchor_update"] = au
        if "anchor_epsilon" in block and block["anchor_epsilon"] is None:
            out["anchor_epsilon"] = None
        else:
            out["anchor_epsilon"] = _num("anchor_epsilon", 0.0, 5.0)
        if problems:
            raise BatchLoopConfigError(
                "Invalid memory.gate_learner.batch_loop: "
                + "; ".join(problems) + ".")
        return cls(**out)


# ---------------------------------------------------------------------------
# Settings (shared by the learner policy and the batch loop)
# ---------------------------------------------------------------------------
class LearnerSettings:
    """Current learner thresholds, per ``(gate, llm_core, memory_type)``.

    A parameter no batch has changed has its initial value, the static
    tuned threshold (resolved like :class:`StaticPolicy`: novelty with
    the write's memory type, similarity with the candidate's, redundancy
    per model). Thread-safe: the policy reads on the request path, the
    batch loop writes from the fast-loop worker.
    """

    def __init__(self, static_config: Optional[Dict[str, Any]] = None):
        import threading

        self._static = static_config or {}
        self._values: Dict[Param, float] = {}
        self._versions: Dict[str, int] = {}
        self._lock = threading.RLock()

    def init_value(self, gate: str, llm_core: str, memory_type: str
                   ) -> float:
        from aios.memory.static_thresholds import resolve_threshold

        key = {SIMILARITY: "similarity_threshold",
               NOVELTY: "novelty_threshold",
               REDUNDANCY: "redundancy_threshold"}[gate]
        block = self._static.get(key)
        if block is None:
            return OPEN if gate != SIMILARITY else 0.0
        if gate == NOVELTY:
            return float(resolve_threshold(block, llm_core, memory_type,
                                           memory_type or None))
        if gate == SIMILARITY:
            return float(resolve_threshold(block, llm_core, "",
                                           memory_type or None))
        return float(resolve_threshold(block, llm_core, ""))

    def value(self, gate: str, llm_core: str, memory_type: str) -> float:
        with self._lock:
            v = self._values.get((gate, llm_core, memory_type))
        if v is not None:
            return v
        return self.init_value(gate, llm_core, memory_type)

    def current(self, llm_core: str) -> Dict[Param, float]:
        """Every parameter of ``llm_core`` with its current value."""
        return {p: self.value(*p) for p in parameters(llm_core)}

    def as_keys(self, llm_core: str) -> Dict[str, float]:
        return {param_key(p): v for p, v in self.current(llm_core).items()}

    def version(self, llm_core: str) -> int:
        with self._lock:
            return self._versions.get(llm_core, 0)

    def apply(self, llm_core: str, changes: Dict[Param, Optional[float]],
              version: int) -> None:
        """Set changed values (None: back to the initial value)."""
        with self._lock:
            for p, v in changes.items():
                if v is None:
                    self._values.pop(p, None)
                else:
                    self._values[p] = float(v)
            self._versions[llm_core] = int(version)

    def load(self, store, namespace: Optional[str] = None) -> None:
        """Load stored settings and versions (kernel restart)."""
        with self._lock:
            self._values = dict(store.bl_settings(namespace=namespace))
            for core in store.bl_cores(namespace=namespace):
                st = store.bl_state(core, namespace=namespace) or {}
                self._versions[core] = int(st.get("version", 0))


# ---------------------------------------------------------------------------
# Estimates over the fast-loop bins
# ---------------------------------------------------------------------------
class GateEstimates:
    """Pooled per-range estimates over one llm_core's gate bins.

    Discounted counts (``discounted: true``) are decayed to the core's
    current clock (retrieval and redundancy bins; novelty evidence is
    always raw, see ``_count``). A range ``[lo, hi)`` pools the bins that lie FULLY
    inside it (a bin straddling a threshold is left out of both sides).
    """

    def __init__(self, store, llm_core: str, fl_config, config:
                 BatchLoopConfig, namespace: Optional[str] = None):
        self.llm_core = llm_core
        self.width = float(fl_config.bin_width)
        self.gamma = float(fl_config.discount_gamma)
        self.fl = fl_config
        self.cfg = config
        self.clock = store.fl_clock("core", llm_core, namespace=namespace)
        self.rows: Dict[Tuple[str, str, int], Dict[str, Any]] = {}
        for row in store.list_gate_bins(namespace=namespace):
            if row["llm_core"] == llm_core:
                self.rows[(row["gate"], row["memory_type"],
                           int(row["bin"]))] = row
        mems = store.list_fl_memories(namespace=namespace)
        # Admitted memories with their admit bin (novelty usage).
        self.admits = [
            m for m in mems
            if m.get("fl_admit_llm_core") == llm_core
            and m.get("fl_admit_bin") is not None]
        # Mean tokens per injection by memory type (all-time).
        inj: Dict[str, List[float]] = {}
        for m in mems:
            if m.get("llm_core") != llm_core or not m.get("fl_injected"):
                continue
            t = inj.setdefault(m.get("memory_type") or "", [0.0, 0.0])
            t[0] += float(m.get("fl_injected_tokens") or 0)
            t[1] += float(m.get("fl_injected") or 0)
        self.tokens_per_injection = {
            k: (v[0] / v[1] if v[1] else 0.0) for k, v in inj.items()}
        # Trials of this core: raw count and discounted weight (the
        # denominator of per-trial rates over discounted counts).
        clocks = [int(t["core_clock"]) for t in store.list_trial_stats(
            namespace=namespace) if t["llm_core"] == llm_core]
        self.trials_raw = float(len(clocks))
        self.trials_discounted = float(sum(
            self.gamma ** max(0, self.clock - c) for c in clocks))

    def _count(self, row: Dict[str, Any], name: str,
               raw: bool = False) -> float:
        # Novelty bins get at most one write per trial, so their
        # discounted counts (x gamma per trial of the core) can never
        # reach ``min_evidence`` in a 0.1-wide range: novelty evidence
        # uses raw counts (as its usage from memory rows does).
        if raw or not self.cfg.discounted or row.get(
                "gate") == GATE_NOVELTY:
            return float(row.get(name) or 0)
        d = row.get("discounted") or {}
        age = max(0, self.clock - int(row.get("d_clock") or self.clock))
        return float(d.get(name, 0.0)) * (self.gamma ** age)

    def bins_in(self, lo: float, hi: float) -> List[int]:
        lo = max(0.0, lo)
        hi = min(BIN_TOP, BIN_TOP if hi >= OPEN - _EPS else hi)
        first = int(math.ceil(lo / self.width - _EPS))
        last = int(math.floor(hi / self.width + _EPS)) - 1
        return list(range(first, last + 1))

    def _pool(self, gate: str, memory_type: Optional[str], lo: float,
              hi: float, names: Sequence[str]) -> Tuple[List[float],
                                                         List[int]]:
        """Pooled counts; discounted, unless the discounted evidence
        (first counter pair's sum) is below ``min_evidence``: a sparse
        range then uses its all-time raw counts, so it cannot stay
        undecidable for ever (``self.last_raw`` tells which)."""
        totals, bins = self._pool_counts(gate, memory_type, lo, hi, names,
                                         raw=False)
        self.last_raw = not self.cfg.discounted or gate == NOVELTY
        if not self.last_raw and self._evidence(names, totals) < (
                self.cfg.min_evidence):
            totals, bins = self._pool_counts(gate, memory_type, lo, hi,
                                             names, raw=True)
            self.last_raw = True
        return totals, bins

    @staticmethod
    def _evidence(names, totals) -> float:
        if names[0] in ("kept_used", "admitted_later_used"):
            return totals[0] + totals[1]
        return totals[0]           # dropped / rejected

    def _pool_counts(self, gate, memory_type, lo, hi, names, raw):
        bins = self.bins_in(lo, hi)
        totals = [0.0] * len(names)
        bgate = BIN_GATE[gate]
        for (g, mt, b), row in self.rows.items():
            if g != bgate or b not in bins:
                continue
            if memory_type is not None and mt != memory_type:
                continue
            for i, n in enumerate(names):
                totals[i] += self._count(row, n, raw=raw)
        return totals, bins

    def usage(self, gate: str, memory_type: Optional[str], lo: float,
              hi: float) -> Tuple[Estimate, List[int]]:
        """Noise-corrected usage of what the range currently lets
        through, per injection: similarity bins' kept-and-injected
        memories (``kept_used`` / ``kept_unused``); for novelty, the
        usage labels of the memories admitted in those bins (raw counts:
        a memory's labels accrue on its user's clock). The fast loop's
        ``admitted_never_used`` resolves only at expiry or the end of a
        run, so it cannot drive an online decision."""
        fpr, fnr = self.fl.noise(memory_type)
        if gate == SIMILARITY:
            (used, unused), bins = self._pool(
                gate, memory_type, lo, hi, ("kept_used", "kept_unused"))
            return corrected_usage_rate(used, unused, fpr, fnr,
                                        self.cfg.level), bins
        if gate == NOVELTY:
            self.last_raw = True
            bins = self.bins_in(lo, hi)
            used = unused = 0.0
            for m in self.admits:
                if int(m["fl_admit_bin"]) not in bins:
                    continue
                if memory_type is not None and (
                        m.get("fl_admit_memory_type") != memory_type):
                    continue
                used += float(m.get("fl_used") or 0)
                unused += float(m.get("fl_unused") or 0)
            return corrected_usage_rate(used, unused, fpr, fnr,
                                        self.cfg.level), bins
        raise ValueError(f"no usage estimate for gate {gate!r}")

    _SEEN = {SIMILARITY: ("kept_used", "kept_unused", "kept_not_injected",
                          "dropped"),
             NOVELTY: ("admitted", "rejected"),
             REDUNDANCY: ("dropped",)}

    def traffic(self, gate: str, memory_type: Optional[str]) -> float:
        """Items the gate scored for the type in the evidence window
        (discounted counts; redundancy: kept retrieval candidates of
        every type, the items it compares)."""
        if gate == REDUNDANCY:
            names = ("kept_used", "kept_unused", "kept_not_injected")
            g, mt = SIMILARITY, None
        else:
            names, g, mt = self._SEEN[gate], gate, memory_type
        totals, _ = self._pool_counts(g, mt, 0.0, BIN_TOP, names,
                                      raw=not self.cfg.discounted)
        return sum(totals)

    def pooled(self, gate: str, memory_type: Optional[str], lo: float,
               hi: float, names: Sequence[str],
               raw: Optional[bool] = None) -> List[float]:
        """Counters of a range (discounted unless ``raw``)."""
        if raw is None:
            raw = not self.cfg.discounted
        totals, _ = self._pool_counts(gate, memory_type, lo, hi, names,
                                      raw=raw)
        return totals

    def seen(self, gate: str, memory_type: Optional[str],
             lo: float = 0.0, hi: float = BIN_TOP) -> float:
        """Raw (all-time) count of items the gate has scored in the
        range: what the evidence that a range is EMPTY rests on."""
        bins = self.bins_in(lo, hi)
        bgate = BIN_GATE[gate]
        total = 0.0
        for (g, mt, b), row in self.rows.items():
            if g != bgate or b not in bins:
                continue
            if memory_type is not None and mt != memory_type:
                continue
            total += sum(float(row.get(n) or 0) for n in self._SEEN[gate])
        return total

    def miss(self, gate: str, memory_type: Optional[str], lo: float,
             hi: float) -> Tuple[Estimate, List[int]]:
        """Weighted miss rate of what the range currently turns away."""
        names = (("rejected", "rejected_then_missed_w") if gate == NOVELTY
                 else ("dropped", "dropped_then_missed_w"))
        (n, w), bins = self._pool(gate, memory_type, lo, hi, names)
        return rate(min(w / FL_MICRO, n), n, self.cfg.level), bins


def _ev(kind: str, est: Estimate, lo: float, hi: float,
        bins: List[int], raw: bool = False) -> Dict[str, Any]:
    r = lambda x: None if x is None else round(float(x), 6)
    return {"kind": kind, "n": r(est.n), "p": r(est.p), "lo": r(est.lo),
            "hi": r(est.hi), "range": [r(lo), r(hi)],
            "bins": [bins[0], bins[-1]] if bins else [],
            "counts": "raw" if raw else "discounted"}


def _empty_ev(n_seen: float, lo: float, hi: float,
              bins: List[int]) -> Dict[str, Any]:
    """Evidence for tightening across a range the gate has never scored
    anything in (of ``n_seen`` items of the type): the move drops
    nothing, so the batch loop accepts it without a guardrail window."""
    r = lambda x: round(float(x), 6)
    return {"kind": "usage", "n": r(n_seen), "p": 0.0, "lo": 0.0,
            "hi": 0.0, "range": [r(lo), r(hi)],
            "bins": [bins[0], bins[-1]] if bins else [], "empty": True}


# ---------------------------------------------------------------------------
# Proposals
# ---------------------------------------------------------------------------
@dataclass
class Proposal:
    """One proposed parameter move with its evidence."""

    parameter: Param
    old_value: float
    new_value: float
    direction: str            # "tighten" | "loosen"
    evidence: Dict[str, Any]
    proposer: str = "generic"

    def to_dict(self) -> Dict[str, Any]:
        return {"parameter": {"gate": self.parameter[0],
                              "llm_core": self.parameter[1],
                              "memory_type": self.parameter[2]},
                "old_value": self.old_value, "new_value": self.new_value,
                "direction": self.direction, "evidence": self.evidence,
                "proposer": self.proposer}


class Proposer:
    """Interface: ``propose(estimates, current_settings, history)`` ->
    list of :class:`Proposal`. The batch loop enforces the limits (one
    step, evidence, interval support, cooldown, one change at a
    time)."""

    name = "base"

    def propose(self, estimates: GateEstimates,
                current_settings: Dict[Param, float],
                history: List[Dict[str, Any]]) -> List[Proposal]:
        raise NotImplementedError


class GenericProposer(Proposer):
    """Per parameter: loosen when the bins it currently turns away (one
    step's worth) show a weighted miss rate whose lower bound exceeds
    ``max_drop_miss``; otherwise tighten to the strictest threshold
    within one step whose newly dropped bins have a usage upper bound
    ``<= max_drop_usage``. Redundancy is loosen-only: the fast loop has
    no usage evidence by pair similarity for kept pairs."""

    name = "generic"

    def __init__(self, config: BatchLoopConfig, bin_width: float):
        self.cfg = config
        self.width = bin_width

    def _edges(self, lo: float, hi: float) -> List[float]:
        w = self.width
        first = int(math.ceil(lo / w - _EPS))
        last = int(math.floor(min(hi, 1.0) / w + _EPS))
        return [round(k * w, 6) for k in range(first, last + 1)]

    def propose(self, estimates, current_settings, history):
        cfg, out = self.cfg, []
        for param, value in current_settings.items():
            gate, _core, mt = param
            p = self._one(estimates, gate, mt, value, cfg)
            if p is not None:
                new, direction, ev = p
                if abs(new - value) > _EPS:
                    out.append(Proposal(param, value, new, direction, ev,
                                        self.name))
        return out

    def _supported_miss(self, est):
        return (est.n >= self.cfg.min_evidence
                and est.lo > self.cfg.max_drop_miss)

    def _supported_usage(self, est):
        return (est.n >= self.cfg.min_evidence
                and est.hi <= self.cfg.max_drop_usage)

    def _one(self, est: GateEstimates, gate: str, mt: str, t: float,
             cfg: BatchLoopConfig):
        mtype = mt if gate != REDUNDANCY else None
        step = cfg.max_step
        if gate == SIMILARITY:
            lo = max(0.0, t - step)
            if t > _EPS:
                m, bins = est.miss(gate, mtype, lo, t)
                if self._supported_miss(m):
                    return (clamp(snap(lo, self.width)), "loosen",
                            _ev("miss", m, lo, t, bins, est.last_raw))
            return self._tighten(est, gate, mtype, t, self._edges(
                t + _EPS, t + step), lambda new: (t, new))
        if gate == NOVELTY:
            hi = min(BIN_TOP, t + step) if t < OPEN - _EPS else t
            if t < OPEN - _EPS:
                m, bins = est.miss(gate, mtype, t, hi)
                if self._supported_miss(m):
                    return (looser_value(gate, t, step, self.width),
                            "loosen",
                            _ev("miss", m, t, hi, bins, est.last_raw))
            top = BIN_TOP if t >= OPEN - _EPS else t
            return self._tighten(est, gate, mtype, t, list(reversed(
                self._edges(max(0.0, t - step), t - _EPS))),
                lambda new: (new, top))
        # redundancy: drop iff pair similarity > t; loosen only.
        return self._redundancy(est, t, step)

    def _tighten(self, est, gate, mtype, t, edges, rng):
        """The furthest edge (within one step) whose newly dropped range
        supports tightening: a usage upper bound <= max_drop_usage, or a
        range the gate never scored anything in (of at least
        ``min_evidence`` items of the type)."""
        best = None
        total = est.seen(gate, mtype)
        # Free moves (empty ranges) only on the similarity gate, and no
        # closer than one step to the lowest score ever seen (Subtask 16
        # follow-up, known issue 30): an empty range next to the data
        # is where the next candidate lands.
        limit = (_free_limit(est, mtype, self.cfg.max_step, self.width)
                 if gate == SIMILARITY else None)
        for new in edges:
            lo, hi = rng(new)
            bins = est.bins_in(lo, hi)
            if total >= self.cfg.min_evidence and est.seen(
                    gate, mtype, lo, hi) == 0:
                if limit is not None and new <= limit + _EPS:
                    best = (new, "tighten", _empty_ev(total, lo, hi, bins))
                continue
            u, bins = est.usage(gate, mtype, lo, hi)
            if self._supported_usage(u):
                best = (new, "tighten",
                        _ev("usage", u, lo, hi, bins, est.last_raw))
        return best

    def _redundancy(self, est, t, step):
        if t < OPEN - _EPS:
            hi = min(BIN_TOP, t + step)
            m, bins = est.miss(REDUNDANCY, None, t, hi)
            if self._supported_miss(m):
                return (looser_value(REDUNDANCY, t, step, self.width),
                        "loosen",
                        _ev("miss", m, t, hi, bins, est.last_raw))
        return None


class CostAwareProposer(Proposer):
    """Saves tokens and lets the guardrail judge quality (Subtask 16
    follow-up). Per parameter with traffic, at most one candidate:

    * **loosen** when the range one step past the threshold (what it
      turns away) shows a weighted miss rate whose lower bound exceeds
      ``max_drop_miss`` (as the generic proposer);
    * otherwise **tighten** one step when that drops memories that are
      currently INJECTED (it saves tokens): similarity, the kept and
      injected candidates of the type in ``[T, T + step)``; novelty, the
      memories admitted in ``[T - step, T)``. It does NOT need low
      usage: memories that are used can still displace more valuable
      ones from the token budget, and the guardrail decides whether
      quality holds. Ranked by estimated tokens saved per trial x (1 -
      corrected usage) x (1 - weighted miss rate of their budget cuts);
    * a **free move** (similarity only) when nothing was ever scored in
      the range: up to one step below the lowest score the gate has
      seen for the type, never into the data.

    Redundancy is loosen-only (no token estimate for kept pairs).
    """

    name = "cost_aware"

    def __init__(self, config: BatchLoopConfig, bin_width: float):
        self.cfg = config
        self.width = bin_width
        self._loosen = GenericProposer(config, bin_width)

    def propose(self, estimates, current_settings, history):
        """Up to two candidates per parameter, a loosening and a
        tightening (the framework picks one, by priority and cooldown),
        so a loosening on cooldown does not hide the tightening."""
        out = []
        for param, value in current_settings.items():
            gate, _core, mt = param
            for cand in self._candidates(estimates, gate, mt, value):
                new, direction, ev = cand
                if abs(new - value) > _EPS:
                    out.append(Proposal(param, value, new, direction, ev,
                                        self.name))
        return out

    def _candidates(self, est: GateEstimates, gate: str, mt: str,
                    t: float) -> List[tuple]:
        step = self.cfg.max_step
        mtype = mt if gate != REDUNDANCY else None
        out = []
        # Loosening: misses of what is turned away.
        if gate == SIMILARITY and t > _EPS:
            lo = max(0.0, t - step)
            m, bins = est.miss(gate, mtype, lo, t)
            if self._loosen._supported_miss(m):
                out.append((clamp(snap(lo, self.width)), "loosen",
                            _ev("miss", m, lo, t, bins, est.last_raw)))
        elif gate == NOVELTY and t < OPEN - _EPS:
            hi = min(BIN_TOP, t + step)
            m, bins = est.miss(gate, mtype, t, hi)
            if self._loosen._supported_miss(m):
                out.append((looser_value(gate, t, step, self.width),
                            "loosen",
                            _ev("miss", m, t, hi, bins, est.last_raw)))
        elif gate == REDUNDANCY:
            red = self._loosen._redundancy(est, t, step)
            return [red] if red else []
        # Tightening: a free move first (it costs nothing and is applied
        # with the others); a real tightening once the data is reached.
        if gate == SIMILARITY:
            tight = self._free(est, mt, t) or self._tighten_similarity(
                est, mt, t)
        else:
            tight = self._tighten_novelty(est, mt, t)
        if tight is not None:
            out.append(tight)
        return out

    def _rates(self, est, names, gate, mt, lo, hi):
        """Range counters and the trial count they are per: discounted,
        or raw when the discounted evidence is below min_evidence."""
        raw = not self.cfg.discounted
        c = est.pooled(gate, mt, lo, hi, names, raw=raw)
        if not raw and sum(c) < self.cfg.min_evidence:
            raw = True
            c = est.pooled(gate, mt, lo, hi, names, raw=True)
        trials = est.trials_raw if raw else est.trials_discounted
        return c, trials, raw

    def _tighten_similarity(self, est, mt, t):
        # The move crosses any stretch with no injected candidate (it
        # drops nothing there) and one step (max_step) into the data.
        injected_bins = sorted(
            b for (g, m, b), row in est.rows.items()
            if g == GATE_RETRIEVAL and m == mt
            and b * self.width >= t - _EPS
            and float(row.get("kept_used") or 0)
            + float(row.get("kept_unused") or 0) > 0)
        if not injected_bins:
            return None
        start = max(t, injected_bins[0] * self.width)
        # On the grid, never more than one step past the data start.
        t2 = min(1.0, _grid_floor(start + self.cfg.max_step, self.width))
        if t2 <= t + _EPS:
            return None
        (used, unused, kni), trials, raw = self._rates(
            est, ("kept_used", "kept_unused", "kept_not_injected"),
            SIMILARITY, mt, t, t2)
        injected = used + unused
        if injected <= 0 or trials <= 0:
            return None
        saved = injected / trials * est.tokens_per_injection.get(mt, 0.0)
        if saved < max(self.cfg.min_token_saving, _EPS):
            return None
        u_est, bins = est.usage(SIMILARITY, mt, t, t2)
        u = u_est.p or 0.0
        cut, cut_w = est.pooled(BUDGET, mt, t, t2,
                                ("dropped", "dropped_then_missed_w"),
                                raw=raw)
        m = min(1.0, (cut_w / FL_MICRO) / cut) if cut else 0.0
        ev = _cost_ev(injected + kni, saved, u, m, t, t2, bins, raw)
        ev["data_from"] = round(start, 6)
        # What share of the type's injected items the move drops, and
        # the type's usage (the removal guard's inputs).
        all_used, all_unused = est.pooled(SIMILARITY, mt, t, BIN_TOP,
                                          ("kept_used", "kept_unused"),
                                          raw=raw)
        total = all_used + all_unused
        ev["removal_share"] = round(injected / total, 6) if total else None
        ev["type_usage_hi"] = round(
            est.usage(SIMILARITY, mt, t, BIN_TOP)[0].hi, 6)
        return (t2, "tighten", ev)

    def _tighten_novelty(self, est, mt, t):
        top = BIN_TOP if t >= OPEN - _EPS else t
        # On the grid, never more than one step below the threshold.
        t2 = _grid_ceil(top - self.cfg.max_step, self.width)
        if t2 >= top - _EPS:
            return None
        bins = est.bins_in(t2, top)
        mems = [m for m in est.admits
                if int(m["fl_admit_bin"]) in bins
                and m.get("fl_admit_memory_type") == mt]
        tokens = sum(float(m.get("fl_injected_tokens") or 0) for m in mems)
        if not mems or tokens <= 0 or est.trials_raw <= 0:
            return None
        saved = tokens / est.trials_raw
        if saved < max(self.cfg.min_token_saving, _EPS):
            return None
        u = est.usage(NOVELTY, mt, t2, top)[0].p or 0.0
        ev = _cost_ev(len(mems), saved, u, 0.0, t2, top, bins, True)
        total = sum(float(m.get("fl_injected_tokens") or 0)
                    for m in est.admits
                    if m.get("fl_admit_memory_type") == mt)
        ev["removal_share"] = round(tokens / total, 6) if total else None
        ev["type_usage_hi"] = round(
            est.usage(NOVELTY, mt, 0.0, BIN_TOP)[0].hi, 6)
        return (t2, "tighten", ev)

    def _free(self, est, mt, t):
        """Similarity: up to one step below the lowest score ever seen
        for the type, if that is above ``t`` (the range drops nothing)."""
        total = est.seen(SIMILARITY, mt)
        if total < self.cfg.min_evidence:
            return None
        target = _free_limit(est, mt, self.cfg.max_step, self.width)
        if target is None or target <= t + _EPS:
            return None
        bins = est.bins_in(t, target)
        return (target, "tighten", _empty_ev(total, t, target, bins))


def _grid_floor(value: float, width: float) -> float:
    return round(math.floor(value / width + _EPS) * width, 6)


def _grid_ceil(value: float, width: float) -> float:
    return round(math.ceil(value / width - _EPS) * width, 6)


def _free_limit(est: "GateEstimates", mt: Optional[str], max_step: float,
                width: float) -> Optional[float]:
    """The highest similarity threshold a free move may reach for type
    ``mt``: one step (``max_step``) below the lowest score the gate has
    ever seen for it, on the bin grid (None: nothing seen)."""
    seen_bins = [b for (g, m, b), row in est.rows.items()
                 if g == GATE_RETRIEVAL and (mt is None or m == mt)
                 and any(float(row.get(n) or 0) for n in
                         GateEstimates._SEEN[SIMILARITY])]
    if not seen_bins:
        return None
    edge = min(seen_bins) * width - max_step
    return clamp(round(math.floor(edge / width + _EPS) * width, 6))


def _cost_ev(n, saved, usage, miss, lo, hi, bins, raw):
    r = lambda x: round(float(x), 6)
    return {"kind": "cost", "n": r(n), "est_tokens_per_trial": r(-saved),
            "usage": r(usage), "miss": r(miss),
            "score": r(saved * (1.0 - usage) * (1.0 - miss)),
            "range": [r(lo), r(hi)],
            "bins": [bins[0], bins[-1]] if bins else [],
            "counts": "raw" if raw else "discounted"}


def make_proposer(config: BatchLoopConfig, bin_width: float) -> Proposer:
    if config.proposer == "generic":
        return GenericProposer(config, bin_width)
    return CostAwareProposer(config, bin_width)


def check_proposal(p: Proposal, config: BatchLoopConfig) -> Optional[str]:
    """Why the framework refuses ``p`` (None when it is acceptable)."""
    gate = p.parameter[0]
    delta = p.new_value - p.old_value
    if abs(delta) <= _EPS:
        return "no change"
    if not 0.0 <= p.new_value <= OPEN + _EPS:
        return "out of range"
    free = bool((p.evidence or {}).get("empty"))
    # A free move drops nothing, so it may span several steps; a cost
    # tightening's step is counted from where its data starts
    # (``data_from``: nothing below it was ever injected).
    data_from = (p.evidence or {}).get("data_from")
    if data_from is not None:
        delta_step = p.new_value - max(p.old_value, float(data_from))
    else:
        delta_step = delta
    if not free and abs(delta_step) > config.max_step + 1e-6 and not (
            p.new_value >= OPEN - _EPS
            and abs(delta) <= config.max_step + 0.02):
        return "more than one step"
    looser = (delta * looser_direction(gate)) > 0
    if (p.direction == "loosen") != looser:
        return "direction does not match the move"
    ev = p.evidence or {}
    n = ev.get("n") or 0
    if n < config.min_evidence:
        return f"evidence n={n} < min_evidence"
    if p.direction == "tighten":
        if ev.get("kind") == "cost":
            if (ev.get("est_tokens_per_trial") or 0) >= 0:
                return "a cost tightening must save tokens"
            reason = _removal_refusal(ev, config)
            if reason:
                return reason
        elif ev.get("kind") != "usage" or ev.get("hi") is None or (
                ev["hi"] > config.max_drop_usage):
            return "usage upper bound does not support tightening"
    else:
        if ev.get("kind") != "miss" or ev.get("lo") is None or (
                ev["lo"] <= config.max_drop_miss):
            return "miss lower bound does not support loosening"
    return None


def _removal_refusal(ev: Dict[str, Any], config: BatchLoopConfig
                     ) -> Optional[str]:
    """The removal guard (known issue 34): None when the tightening may
    go ahead."""
    share = ev.get("removal_share")
    if config.removal_guard == "off" or share is None or (
            share <= config.removal_share):
        return None
    usage_hi = ev.get("type_usage_hi")
    unused = usage_hi is not None and usage_hi <= config.max_drop_usage
    saving = -(ev.get("est_tokens_per_trial") or 0.0)
    if unused or (config.removal_guard == "cost_benefit"
                  and saving >= config.removal_min_saving):
        return None
    return (f"removes {share:.0%} of the type's injected items for "
            f"{saving:.0f} tokens per trial (type usage upper bound "
            f"{usage_hi})")


# ---------------------------------------------------------------------------
# Guardrail
# ---------------------------------------------------------------------------
def guardrail(reference: Sequence[float], post: Sequence[float],
              config: BatchLoopConfig, seed: int,
              require_gain: bool = False,
              epsilon: Optional[float] = None) -> Dict[str, Any]:
    """Bootstrap the difference ``mean(post) - mean(reference)``; accept
    iff its lower bound at ``guard_level`` is ``>= -epsilon``
    (non-inferiority), or ``>= 0`` with ``require_gain`` (a change that
    costs tokens must buy quality). ``epsilon`` overrides the config's
    margin (the anchor check's own margin)."""
    import numpy as np

    eps = config.epsilon if epsilon is None else float(epsilon)

    ref = np.asarray(reference, dtype=float)
    new = np.asarray(post, dtype=float)
    rng = np.random.default_rng(seed)
    b = config.bootstrap_samples
    ri = rng.integers(0, len(ref), size=(b, len(ref)))
    ni = rng.integers(0, len(new), size=(b, len(new)))
    diffs = new[ni].mean(axis=1) - ref[ri].mean(axis=1)
    lower = float(np.quantile(diffs, 1.0 - config.guard_level))
    diff = float(new.mean() - ref.mean())
    return {"n_reference": int(len(ref)), "n_post": int(len(new)),
            "mean_reference": round(float(ref.mean()), 6),
            "mean_post": round(float(new.mean()), 6),
            "diff": round(diff, 6), "lower_bound": round(lower, 6),
            "level": config.guard_level, "epsilon": eps,
            "require_gain": bool(require_gain),
            "accept": bool(lower >= (0.0 if require_gain
                                     else -eps) - 1e-12)}


# ---------------------------------------------------------------------------
# The batch loop
# ---------------------------------------------------------------------------
def _settings_hash(settings: Dict[str, float]) -> str:
    return json.dumps({k: round(v, 6) for k, v in sorted(settings.items())},
                      sort_keys=True)


class BatchLoop:
    """Runs the batch loop for every llm_core (one instance per
    sidecar). ``emit(**fields)`` writes a ``batch`` episode event."""

    def __init__(self, store, config: BatchLoopConfig, fl_config,
                 settings: LearnerSettings,
                 proposer: Optional[Proposer] = None,
                 emit: Optional[Callable[..., None]] = None,
                 namespace: Optional[str] = None):
        self.store = store
        self.cfg = config
        self.fl = fl_config
        self.settings = settings
        self.proposer = proposer or make_proposer(config,
                                                  fl_config.bin_width)
        self.emit = emit
        self.ns = namespace

    # -- trial hook -------------------------------------------------------
    def on_trial_applied(self, key: Tuple[str, str],
                         events: List[Dict[str, Any]]) -> None:
        """Fast-loop trial hook: record the trial, run a batch when the
        core's clock reaches a multiple of ``batch_size``."""
        run_id, trial_id = key
        ts = self.store.get_trial_stats(run_id, trial_id,
                                        namespace=self.ns)
        if ts is None:
            return
        core, clock = ts["llm_core"], int(ts["core_clock"])
        explore = next((e for e in events if e.get("event") == "explore"),
                       None)
        version = None
        for e in events:
            if e.get("event") == "retrieval" and e.get(
                    "settings_version") is not None:
                version = int(e["settings_version"])
        if version is None and explore is not None:
            version = explore.get("settings_version")
        if version is None:
            version = self.settings.version(core)
        reward = ts.get("reward")
        self.store.bl_put_trial({
            "run_id": run_id, "trial_id": trial_id, "llm_core": core,
            "core_clock": clock, "reward": reward,
            "settings_version": version, "explore": explore is not None,
            "explore_param": ({"gate": explore.get("gate"),
                               "memory_type": explore.get("memory_type"),
                               "base_value": explore.get("base_value"),
                               "explore_value": explore.get(
                                   "explore_value")}
                              if explore else None),
        }, namespace=self.ns)
        user_id = ts.get("user_id")
        if self._early_due(core):
            self.run_batch(core, clock, run_id=run_id, trial_id=trial_id,
                           user_id=user_id, early=True)
        if clock % self.cfg.batch_size == 0:
            self.run_batch(core, clock, run_id=run_id, trial_id=trial_id,
                           user_id=user_id)

    def _early_due(self, core: str) -> bool:
        """A pending change has just reached ``early_stop_trials``
        non-exploration trials and has not been checked early."""
        n = self.cfg.early_stop_trials
        if n <= 0:
            return False
        st = self.store.bl_state(core, namespace=self.ns)
        pending = (st or {}).get("pending")
        if not pending or pending.get("early_checked"):
            return False
        post = self._window(self.store.bl_trials(core, namespace=self.ns),
                            lambda v: v == int(pending["version"]))
        return len(post) >= n

    # -- one batch --------------------------------------------------------
    def _state(self, core: str) -> Dict[str, Any]:
        st = self.store.bl_state(core, namespace=self.ns)
        if st is None:
            st = {"version": 0, "batch_index": 0, "pending": None,
                  "cooldowns": {}, "accepted_hashes": []}
        return st

    def _block_tokens(self, rows) -> Optional[float]:
        """Mean injected block tokens per trial of ``bl_trials`` rows."""
        vals = []
        for t in rows:
            ts = self.store.get_trial_stats(t["run_id"], t["trial_id"],
                                            namespace=self.ns)
            if ts is not None:
                vals.append(float(ts.get("block_tokens") or 0))
        return round(sum(vals) / len(vals), 3) if vals else None

    def _window(self, trials, versions_ok: Callable[[int], bool],
                max_clock: Optional[int] = None) -> List[Dict[str, Any]]:
        out = []
        for t in trials:
            if t["explore"] or t["reward"] is None:
                continue
            if t["settings_version"] is None or not versions_ok(
                    int(t["settings_version"])):
                continue
            if max_clock is not None and t["core_clock"] > max_clock:
                continue
            out.append(t)
        return out

    def run_batch(self, core: str, clock: int, run_id: str = "",
                  trial_id: Optional[str] = None,
                  user_id: Optional[str] = None,
                  early: bool = False) -> Dict[str, Any]:
        """Evaluate a pending change, then maybe apply one new change.
        Returns the ``batch`` event fields. ``early``: only the early
        stop check of the pending change (no proposal; an event only
        when it rolls the change back)."""
        cfg = self.cfg
        st = self._state(core)
        st["batch_index"] = int(st.get("batch_index", 0)) + 1
        bidx = st["batch_index"]
        history: List[Dict[str, Any]] = []
        changes: Dict[Param, Optional[float]] = {}
        new_versions: Dict[int, Dict[str, float]] = {}
        cur_keys = self.settings.as_keys(core)
        if self.store.bl_version_settings(core, int(st["version"]),
                                          namespace=self.ns) is None:
            # First batch of this core: record its initial settings.
            new_versions[int(st["version"])] = cur_keys
            st["accepted_hashes"] = [_settings_hash(cur_keys)]
            # The fixed anchor's settings class: the starting settings
            # (and free moves applied before the first guarded change).
            st["anchor_hashes"] = [_settings_hash(cur_keys)]
            history.append({"kind": "init", "version": int(st["version"]),
                            "settings": cur_keys, "core_clock": clock,
                            "batch_index": bidx})
        hashes: Dict[int, Optional[str]] = {}

        def vhash(v: int) -> Optional[str]:
            if v not in hashes:
                s = new_versions.get(v) or self.store.bl_version_settings(
                    core, v, namespace=self.ns)
                hashes[v] = _settings_hash(s) if s is not None else None
            return hashes[v]

        trials = self.store.bl_trials(core, namespace=self.ns)
        guard = None
        pending = st.get("pending")
        status = "idle"
        if pending:
            post = self._window(
                trials, lambda v: v == int(pending["version"]))
            need = cfg.early_stop_trials if early else cfg.guard_window
            if len(post) < need:
                status = "waiting"
            else:
                post = post[: need]
                ref = self._window(
                    trials, lambda v: vhash(v) in pending["from_hashes"],
                    max_clock=int(pending["applied_clock"]))
                ref = ref[-cfg.ref_window:]
                if early:
                    # Severe harm only: margin early_stop_margin, no
                    # gain requirement, no anchor.
                    guard = guardrail(
                        [t["reward"] for t in ref],
                        [t["reward"] for t in post], cfg,
                        _seed(cfg.seed, "early", core, pending["id"]),
                        epsilon=cfg.early_stop_margin)
                    guard["early"] = True
                else:
                    guard = guardrail(
                        [t["reward"] for t in ref],
                        [t["reward"] for t in post], cfg,
                        _seed(cfg.seed, "guard", core, pending["id"]),
                        require_gain=bool(pending.get("require_gain")))
                guard["proposal_id"] = pending["id"]
                # Estimated vs realized token change (block tokens per
                # trial, post window minus reference window).
                tok_ref = self._block_tokens(ref)
                tok_post = self._block_tokens(post)
                guard["tokens_reference"] = tok_ref
                guard["tokens_post"] = tok_post
                guard["realized_token_change"] = (
                    None if tok_ref is None or tok_post is None
                    else round(tok_post - tok_ref, 3))
                guard["est_token_change"] = pending.get(
                    "est_tokens_per_trial")
                # Cumulative anchor: the post window must also be
                # non-inferior to a FIXED window of the best accepted
                # settings so far, so a run of small accepted losses
                # cannot ratchet quality down.
                guard["reference_accept"] = guard["accept"]
                if early:
                    pass
                elif cfg.anchor and cfg.anchor_update == "fixed":
                    a_hashes = st.get("anchor_hashes") or []
                    a_win = self._window(
                        trials, lambda v: vhash(v) in a_hashes,
                        max_clock=st.get("anchor_closed_clock"))
                    a_win = a_win[-ANCHOR_MAX_TRIALS:]
                    g_anchor = guardrail(
                        [t["reward"] for t in a_win],
                        [t["reward"] for t in post], cfg,
                        _seed(cfg.seed, "anchor", core, pending["id"]),
                        epsilon=cfg.anchor_epsilon)
                    guard["anchor"] = {
                        k: g_anchor[k] for k in (
                            "n_reference", "mean_reference", "mean_post",
                            "diff", "lower_bound", "epsilon", "accept")}
                    guard["anchor"]["anchor_proposal_id"] = None
                    guard["accept"] = bool(guard["accept"]
                                           and g_anchor["accept"])
                elif cfg.anchor:
                    anchor = st.get("anchor")
                    if anchor is None:
                        anchor = {"trials": [[t["run_id"], t["trial_id"]]
                                             for t in ref],
                                  "mean": guard["mean_reference"],
                                  "since_clock": clock,
                                  "proposal_id": None}
                        st["anchor"] = anchor
                    by_key = {(t["run_id"], t["trial_id"]): t["reward"]
                              for t in trials}
                    a_rewards = [by_key[(r, i)] for r, i in anchor["trials"]
                                 if by_key.get((r, i)) is not None]
                    g_anchor = guardrail(
                        a_rewards, [t["reward"] for t in post], cfg,
                        _seed(cfg.seed, "anchor", core, pending["id"]),
                        epsilon=cfg.anchor_epsilon)
                    guard["anchor"] = {
                        k: g_anchor[k] for k in (
                            "n_reference", "mean_reference", "mean_post",
                            "diff", "lower_bound", "epsilon", "accept")}
                    guard["anchor"]["anchor_proposal_id"] = anchor.get(
                        "proposal_id")
                    guard["accept"] = bool(guard["accept"]
                                           and g_anchor["accept"])
                param = tuple(pending["parameter"])
                if early and guard["accept"]:
                    # Not severe: the change runs on to its normal
                    # decision; nothing is recorded but the check.
                    pending["early_checked"] = True
                    st["pending"] = pending
                    guard = None
                    status = "early_ok"
                elif guard["accept"]:
                    if cfg.anchor and cfg.anchor_update != "fixed" and (
                            guard["anchor"]["lower_bound"] > 0
                            if cfg.anchor_update == "significant"
                            else guard["mean_post"] > st["anchor"]["mean"]):
                        # The best accepted settings so far: its post
                        # window becomes the (fixed) anchor window.
                        st["anchor"] = {
                            "trials": [[t["run_id"], t["trial_id"]]
                                       for t in post],
                            "mean": guard["mean_post"],
                            "since_clock": clock,
                            "proposal_id": pending["id"]}
                    status = "accepted"
                    st.setdefault("rollbacks", {}).pop(_cooldown_key(
                        tuple(pending["parameter"]),
                        pending.get("direction")), None)
                    st["accepted_hashes"] = [_settings_hash(cur_keys)]
                    history.append({
                        "kind": "accept", "proposal_id": pending["id"],
                        "parameter": list(param),
                        "value": pending["new_value"],
                        "version": int(st["version"]), "guardrail": guard,
                        "core_clock": clock, "batch_index": bidx})
                else:
                    status = ("rolled_back_early" if early
                              else "rolled_back")
                    new_version = int(st["version"]) + 1
                    restore = pending["old_value"]
                    init = self.settings.init_value(*param)
                    changes[param] = (None if abs(restore - init) <= _EPS
                                      else restore)
                    cur_keys = dict(cur_keys)
                    cur_keys[param_key(param)] = restore
                    new_versions[new_version] = cur_keys
                    st["version"] = new_version
                    # The restored settings are the accepted ones.
                    st["accepted_hashes"] = list(pending["from_hashes"])
                    # Repeated rollbacks of the same parameter and
                    # direction back off: the cooldown doubles each time.
                    ckey = _cooldown_key(param, pending.get("direction"))
                    fails = st.setdefault("rollbacks", {})
                    fails[ckey] = int(fails.get(ckey, 0)) + 1
                    st.setdefault("cooldowns", {})[ckey] = (
                        bidx + cfg.cooldown * 2 ** (fails[ckey] - 1))
                    history.append({
                        "kind": "rollback", "proposal_id": pending["id"],
                        "parameter": list(param),
                        "value": restore, "from_value": pending["new_value"],
                        "version": new_version, "guardrail": guard,
                        "core_clock": clock, "batch_index": bidx})
                if status != "early_ok":
                    st["pending"] = None
                    pending = None

        proposals_out: List[Dict[str, Any]] = []
        applied_id = None
        auto_accepted: List[str] = []
        if early:
            if status != "rolled_back_early":
                # Nothing to report: keep the state, emit no event.
                st["batch_index"] = bidx - 1
                self.store.bl_apply(core, st, settings={}, versions={},
                                    history=[], namespace=self.ns)
                return {"status": status}
        elif pending is None:
            est = GateEstimates(self.store, core, self.fl, cfg,
                                namespace=self.ns)
            current = {p: cur_keys[param_key(p)] for p in parameters(core)}
            try:
                proposals = self.proposer.propose(
                    est, current, self.store.bl_history(
                        core, namespace=self.ns))
            except Exception:
                logger.warning("proposer %s failed (swallowed)",
                               getattr(self.proposer, "name", "?"),
                               exc_info=True)
                proposals = []
            cooldowns = st.get("cooldowns", {})
            candidates = []
            for i, p in enumerate(proposals):
                pid = f"{core}#{bidx}#{param_key(p.parameter)}"
                reason = check_proposal(p, cfg)
                if reason is None and p.parameter not in current:
                    reason = "unknown parameter"
                if reason is None and abs(
                        current.get(p.parameter, p.old_value)
                        - p.old_value) > _EPS:
                    reason = "old_value is not the current value"
                if reason is None and max(
                        cooldowns.get(param_key(p.parameter), 0),
                        cooldowns.get(_cooldown_key(
                            p.parameter, p.direction), 0)) >= bidx:
                    reason = "parameter on cooldown"
                if reason is None and est.traffic(
                        p.parameter[0], p.parameter[2]) < cfg.min_traffic:
                    reason = "no traffic in the evidence window"
                d = dict(p.to_dict(), id=pid, accepted_by_framework=(
                    reason is None), reason=reason, selected=False,
                    free=bool((p.evidence or {}).get("empty")))
                proposals_out.append(d)
                if reason is None:
                    candidates.append((p, d))
            free = [(p, d) for p, d in candidates if d["free"]]
            real = [(p, d) for p, d in candidates if not d["free"]]
            # Free moves drop nothing: apply them all at once, without a
            # guardrail window and without taking the batch's slot.
            for p, d in sorted(free, key=lambda c: param_key(
                    c[0].parameter)):
                new_version = int(st["version"]) + 1
                init = self.settings.init_value(*p.parameter)
                changes[p.parameter] = (
                    None if abs(p.new_value - init) <= _EPS
                    else p.new_value)
                cur_keys = dict(cur_keys)
                cur_keys[param_key(p.parameter)] = p.new_value
                new_versions[new_version] = cur_keys
                st["version"] = new_version
                # Trials under the settings it replaces still describe
                # the accepted behavior: they stay in the reference.
                st["accepted_hashes"].append(_settings_hash(cur_keys))
                if st.get("anchor_closed_clock") is None:
                    st.setdefault("anchor_hashes", []).append(
                        _settings_hash(cur_keys))
                common = {"proposal_id": d["id"],
                          "parameter": list(p.parameter),
                          "value": p.new_value, "version": new_version,
                          "core_clock": clock, "batch_index": bidx}
                history.append(dict(
                    common, kind="change", from_value=p.old_value,
                    direction=p.direction, evidence=p.evidence,
                    proposer=p.proposer))
                history.append(dict(common, kind="accept", guardrail=None,
                                    reason="empty range"))
                auto_accepted.append(d["id"])
            if auto_accepted:
                status = ("applied_empty" if status == "idle"
                          else status + "+applied_empty")
            if real:
                ref_n = len(self._window(
                    trials, lambda v: vhash(v) in st["accepted_hashes"]))
                if ref_n < cfg.ref_window:
                    for _, d in real:
                        d["reason"] = (f"reference window has {ref_n} < "
                                       f"{cfg.ref_window} trials")
                    if status == "idle":
                        status = "warming_up"
                else:
                    real.sort(key=_priority)
                    p, d = real[0]
                    d["selected"] = True
                    applied_id = d["id"]
                    new_version = int(st["version"]) + 1
                    init = self.settings.init_value(*p.parameter)
                    changes[p.parameter] = (
                        None if abs(p.new_value - init) <= _EPS
                        else p.new_value)
                    from_hashes = list(st["accepted_hashes"])
                    if st.get("anchor_closed_clock") is None:
                        # The fixed anchor stops growing here.
                        st["anchor_closed_clock"] = clock
                    cur_keys = dict(cur_keys)
                    cur_keys[param_key(p.parameter)] = p.new_value
                    new_versions[new_version] = cur_keys
                    st["version"] = new_version
                    history.append({
                        "kind": "change", "proposal_id": applied_id,
                        "parameter": list(p.parameter),
                        "from_value": p.old_value, "value": p.new_value,
                        "direction": p.direction, "evidence": p.evidence,
                        "proposer": p.proposer, "version": new_version,
                        "core_clock": clock, "batch_index": bidx})
                    st["pending"] = {
                        "id": applied_id,
                        "parameter": list(p.parameter),
                        "old_value": p.old_value,
                        "new_value": p.new_value,
                        "est_tokens_per_trial": (p.evidence or {}).get(
                            "est_tokens_per_trial"),
                        "direction": p.direction,
                        # Cost-aware: a loosening adds tokens, so it must
                        # show a quality gain, not only non-inferiority.
                        "require_gain": (cfg.proposer == "cost_aware"
                                         and p.direction == "loosen"),
                        "version": new_version, "applied_clock": clock,
                        "from_hashes": from_hashes}
                    status = ("proposed" if status in ("idle",)
                              else status + "+proposed")
            if not candidates and status == "idle":
                status = "no_proposal"

        self.store.bl_apply(core, st, settings=changes,
                            versions=new_versions, history=history,
                            namespace=self.ns)
        self.settings.apply(core, changes, int(st["version"]))
        fields = {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": core, "batch_index": bidx, "core_clock": clock,
            "status": status, "settings_version": int(st["version"]),
            "settings": self.settings.as_keys(core),
            "guardrail": guard, "proposals": proposals_out,
            "applied": applied_id,
            "accepted_without_guardrail": auto_accepted,
            "pending": (st["pending"] or {}).get("id"),
        }
        if self.emit is not None:
            try:
                self.emit(**fields)
            except Exception:  # pragma: no cover - defensive
                logger.warning("batch event emit failed (swallowed)",
                               exc_info=True)
        logger.info("batch loop %s batch %d at clock %d: %s", core, bidx,
                    clock, status)
        return fields


def _cooldown_key(param, direction: Optional[str]) -> str:
    """Cooldowns hold a parameter in ONE direction (a rolled-back
    loosening does not block the next tightening). Entries written
    before the follow-up are keyed by the parameter alone and still
    hold both directions."""
    return f"{param_key(tuple(param))}|{direction or ''}"


def _priority(item):
    """Loosen first (strongest miss evidence first), then tighten (the
    largest move first), ties by parameter key."""
    p, _ = item
    ev = p.evidence or {}
    if p.direction == "loosen":
        return (0, -(ev.get("lo") or 0.0), param_key(p.parameter))
    if ev.get("kind") == "cost":
        # Most tokens saved per trial (usage / miss weighted) first.
        return (1, -(ev.get("score") or 0.0), param_key(p.parameter))
    return (1, -abs(p.new_value - p.old_value), param_key(p.parameter))


def register_batch_loop(memory_manager, episode_logger,
                        memory_config: Optional[Dict[str, Any]]):
    """Attach the batch loop in ``gate_policy.mode: learner``.

    Needs the fast-loop subscriber (registered first) and its store.
    Wires the learner policy (settings, exploration events) and adds the
    batch loop as a fast-loop trial hook. Returns the batch loop or
    None (other modes).
    """
    if getattr(memory_manager, "_gate_policy_mode", None) != "learner":
        return None
    fast = getattr(memory_manager, "_fast_loop", None)
    if fast is None:
        raise RuntimeError("learner mode needs the fast loop running")
    policy = memory_manager.gate_policy
    config = BatchLoopConfig.from_config(memory_config)
    # The fast loop writes the store's own namespace (gate_learner.
    # namespace, set when the store was opened).
    ns = None
    store = fast._store
    policy.wire(store, episode_logger.log_explore, namespace=ns)
    loop = BatchLoop(store, config, fast._cfg, policy.settings,
                     emit=episode_logger.log_batch, namespace=ns)
    fast.trial_hooks.append(loop.on_trial_applied)
    memory_manager._batch_loop = loop
    return loop
