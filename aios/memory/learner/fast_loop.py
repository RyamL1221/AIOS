"""The learner's fast loop (Subtask 14): per-trial statistics updates.

After each trial the fast loop folds that trial's episode events
(write, retrieval, injection, response, usage, reward, miss, tier) into
the ``LearnerStore`` statistics: per memory, per fact type, per gate
score bin, and one row per trial. It is OBSERVATION ONLY: nothing here
changes a gate decision, a stored memory, a prompt or injected content.
The batch loop (Subtask 16) reads these statistics.

* :func:`apply_trial` is the update rule: a function of the trial's
  events (plus the user's earlier events, for memory metadata) and the
  store. It is incremental and idempotent: every event is recorded under
  a content key in ``fl_applied`` and an event already applied is
  skipped, so it can be called again as late events of the trial arrive
  (counts are additive).
* :class:`FastLoopSubscriber` is the online driver, an episode-logger
  subscriber like the miss subscriber. It buffers each trial's events
  and applies the trial once its reward and all of its miss events have
  arrived; events that arrive after that (usage, a conversation write,
  a tier change) are applied incrementally. Online it runs the updates
  on a background worker thread, so the episode logger's callers (some
  are on the request path) only pay for an enqueue. It never raises.
* ``scripts/fast_loop.py replay`` feeds saved episode logs through the
  same subscriber in synchronous mode.

Outcomes that resolve later are credited when they resolve: a memory
admitted in trial 3 and first used in trial 7 adds
``admitted_later_used`` to the novelty bin recorded at its admit.

Statistics are raw counts; the noise correction (labeler FPR/FNR) and
miss-reliability weighting are applied at read time by
``aios.memory.learner.estimators``. Misses are stored raw and as a
weighted sum (weight per fact category, ``memory.gate_learner.
miss_weights``), in integer micro-units.

Clocks: a trial gets a ``user`` clock (its user's applied-trial count)
and a ``core`` clock (its llm_core's applied-trial count) when first
applied. Memory rows decay on the user clock, fact-type and gate-bin
rows on the core clock (``discount_gamma`` per trial).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import queue
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from aios.memory.learner.store import (
    FL_BIN,
    FL_FACT,
    FL_MEMORY,
    FL_MICRO,
    FastLoopBatch,
    GATE_BUDGET,
    GATE_NOVELTY,
    GATE_REDUNDANCY,
    GATE_RETRIEVAL,
)

# NOT under ``aios.*``: the golden tests capture every ``aios.*`` record.
logger = logging.getLogger("episode_log.fast_loop")

# ---------------------------------------------------------------------------
# Defaults (sources recorded in docs/FAST_LOOP.md)
# ---------------------------------------------------------------------------
# Miss reliability weight per fact category = 1 - the category's decoy
# false-relevance rate ON pm_v1 (Subtask 15: the saved Subtask-14 Step-6
# trials re-judged by gpt-5.4, 6 replicates, 864 decoys drawn from other
# pm_v1 dev users; docs/MISS_ATTRIBUTION.md). profile_style is 0.0 by
# decision (13 / 13 style decoys judged relevant). The Subtask-11 values
# (generated users, persona decoys) are in docs/FAST_LOOP.md.
DEFAULT_MISS_WEIGHTS: Dict[str, float] = {
    "profile_name": 0.888,       # 11 / 98
    "profile_tool": 0.625,       # 6 / 16
    "profile_language": 0.951,   # 2 / 41
    "profile_style": 0.0,        # 13 / 13, excluded
    "task_project": 0.549,       # 46 / 102
    "task_experiment": 0.592,    # 42 / 103
    "task_blocker": 0.373,       # 69 / 110
    "task_next_step": 0.304,     # 265 / 381
    # Any other category: 1 - the overall rate (454 / 864 = 52.5%).
    "default": 0.475,
}

# Usage-labeler noise per memory type for labeler v2, from the Subtask-15
# pm_v1 re-validation (docs/USAGE_LABELER.md), pooled leave-one-user-out
# predictions: FPR on same-user HARD negatives (stored memories that were
# not injected: unused by construction), FNR on injected memories a
# GPT-5.4 judge called used. Every type has >= 50 negatives; the FNRs
# rest on fewer than 50 positives for conversation (41) and profile (29).
DEFAULT_LABELER_NOISE: Dict[str, Dict[str, float]] = {
    "conversation": {"fpr": 0.055, "fnr": 0.171},   # 564 neg / 41 pos
    "profile": {"fpr": 0.06, "fnr": 0.138},         # 168 / 29
    "task_context": {"fpr": 0.024, "fnr": 0.018},   # 167 / 55
    # Pooled over all types (899 / 125).
    "default": {"fpr": 0.05, "fnr": 0.096},
}

# Event types the fast loop consumes.
HANDLED_EVENTS = (
    "write", "retrieval", "injection", "response", "usage", "reward",
    "store_count", "miss", "tier",
)
# Events the fast loop does not count but hands to its trial hooks.
HOOK_ONLY_EVENTS = ("explore",)
# Application order within one batch (retrieval before injection before
# usage; writes first so a memory's metadata is known).
_ORDER = {
    "write": 0, "tier": 1, "retrieval": 2, "injection": 3,
    "response": 4, "usage": 5, "reward": 6, "store_count": 7, "miss": 8,
}

ATTR_RETRIEVAL_GATE = "retrieval_gate"
ATTR_INJECTION_GATE = "injection_gate"
ATTR_WRITE_GATE = "write_gate"
SHADOW_PREFIX = "shadow:"


class FastLoopConfigError(ValueError):
    """Raised for an invalid fast-loop / miss-weight / noise config."""


@dataclass(frozen=True)
class FastLoopConfig:
    """Validated ``memory.gate_learner`` fast-loop settings.

    ``fast_loop``: ``{enabled, discount_gamma, bin_width}``;
    ``miss_weights``: ``{fact_category: weight in [0, 1]}`` (key
    ``default`` for unlisted categories); ``labeler_noise``:
    ``{memory_type: {fpr, fnr}}`` (key ``default`` likewise).
    """

    enabled: bool = False
    discount_gamma: float = 0.98
    bin_width: float = 0.02
    miss_weights: Dict[str, float] = field(
        default_factory=lambda: dict(DEFAULT_MISS_WEIGHTS))
    labeler_noise: Dict[str, Dict[str, float]] = field(
        default_factory=lambda: {
            k: dict(v) for k, v in DEFAULT_LABELER_NOISE.items()})

    _FAST_LOOP_KEYS = ("enabled", "discount_gamma", "bin_width")

    @classmethod
    def from_config(cls, memory_config: Optional[Dict[str, Any]]
                    ) -> "FastLoopConfig":
        """Build from the ``memory`` config dict, validating every key.

        Missing blocks yield the defaults. Any invalid value raises
        :class:`FastLoopConfigError` naming the key, so a bad config
        fails at kernel startup.
        """
        gl = (memory_config or {}).get("gate_learner") or {}
        if not isinstance(gl, dict):
            raise FastLoopConfigError(
                "memory.gate_learner must be a mapping")
        problems: List[str] = []
        block = gl.get("fast_loop")
        if block is None:
            block = {}
        if not isinstance(block, dict):
            raise FastLoopConfigError(
                "memory.gate_learner.fast_loop must be a mapping")
        unknown = sorted(set(block) - set(cls._FAST_LOOP_KEYS))
        if unknown:
            problems.append(
                f"memory.gate_learner.fast_loop: unknown key(s) {unknown}; "
                f"valid keys: {list(cls._FAST_LOOP_KEYS)}")
        enabled = block.get("enabled", False)
        if not isinstance(enabled, bool):
            problems.append(
                f"memory.gate_learner.fast_loop.enabled={enabled!r} must be "
                "true or false")
            enabled = False

        def _num(key, default, lo, hi, lo_open):
            value = block.get(key, default)
            if isinstance(value, bool) or not isinstance(
                    value, (int, float)):
                problems.append(
                    f"memory.gate_learner.fast_loop.{key}={value!r} must be "
                    "a number")
                return default
            ok = (value > lo if lo_open else value >= lo) and value <= hi
            if not ok:
                bracket = "(" if lo_open else "["
                problems.append(
                    f"memory.gate_learner.fast_loop.{key}={value!r} must be "
                    f"in {bracket}{lo}, {hi}]")
                return default
            return float(value)

        gamma = _num("discount_gamma", 0.98, 0.0, 1.0, True)
        width = _num("bin_width", 0.02, 0.0, 1.02, True)

        weights = dict(DEFAULT_MISS_WEIGHTS)
        mw = gl.get("miss_weights")
        if mw is not None:
            if not isinstance(mw, dict):
                problems.append(
                    "memory.gate_learner.miss_weights must be a mapping")
            else:
                for cat, w in mw.items():
                    if isinstance(w, bool) or not isinstance(
                            w, (int, float)) or not 0.0 <= w <= 1.0:
                        problems.append(
                            f"memory.gate_learner.miss_weights.{cat}={w!r} "
                            "must be a number in [0, 1]")
                    else:
                        weights[str(cat)] = float(w)

        noise = {k: dict(v) for k, v in DEFAULT_LABELER_NOISE.items()}
        ln = gl.get("labeler_noise")
        if ln is not None:
            if not isinstance(ln, dict):
                problems.append(
                    "memory.gate_learner.labeler_noise must be a mapping")
            else:
                for mt, rates in ln.items():
                    if not isinstance(rates, dict) or set(rates) - {
                            "fpr", "fnr"}:
                        problems.append(
                            f"memory.gate_learner.labeler_noise.{mt} must "
                            "be a mapping with keys fpr and fnr")
                        continue
                    merged = dict(noise.get(mt, noise["default"]))
                    for k, v in rates.items():
                        if isinstance(v, bool) or not isinstance(
                                v, (int, float)) or not 0.0 <= v < 1.0:
                            problems.append(
                                f"memory.gate_learner.labeler_noise.{mt}."
                                f"{k}={v!r} must be a number in [0, 1)")
                        else:
                            merged[k] = float(v)
                    if merged["fpr"] + merged["fnr"] >= 1.0:
                        problems.append(
                            f"memory.gate_learner.labeler_noise.{mt}: "
                            "fpr + fnr must be < 1 (the labeler must be "
                            "better than chance)")
                    noise[str(mt)] = merged
        if problems:
            raise FastLoopConfigError(
                "Invalid fast-loop configuration: " + "; ".join(problems)
                + ". Fix memory.gate_learner in config.yaml.")
        return cls(enabled=enabled, discount_gamma=gamma, bin_width=width,
                   miss_weights=weights, labeler_noise=noise)

    def miss_weight(self, category: Optional[str]) -> float:
        """Reliability weight of a miss of fact ``category``."""
        if category in self.miss_weights:
            return self.miss_weights[category]
        return self.miss_weights.get("default", 1.0)

    def noise(self, memory_type: Optional[str]) -> Tuple[float, float]:
        """``(fpr, fnr)`` of the usage labeler for ``memory_type``."""
        rates = self.labeler_noise.get(
            memory_type or "", self.labeler_noise.get("default"))
        return float(rates["fpr"]), float(rates["fnr"])

    def bin(self, score: float) -> int:
        """Bin index of a score in [0, 1.02) (clamped at both ends)."""
        last = int(math.floor(1.02 / self.bin_width - 1e-9))
        idx = int(math.floor(float(score) / self.bin_width + 1e-9))
        return max(0, min(idx, last))


# ---------------------------------------------------------------------------
# Event helpers
# ---------------------------------------------------------------------------
def canonical_event(event: Dict[str, Any]) -> Dict[str, Any]:
    """The event as the episode log stores it (a JSON round trip), so the
    online path and an offline replay see identical values."""
    return json.loads(json.dumps(event, ensure_ascii=False, default=str))


def event_key(event: Dict[str, Any]) -> str:
    """Content key of a canonical event (idempotency)."""
    blob = json.dumps(event, sort_keys=True, ensure_ascii=False,
                      default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def _tid(trial_id: Any) -> Optional[str]:
    return None if trial_id is None else str(trial_id)


def _micro(weight: float) -> int:
    return int(round(float(weight) * FL_MICRO))


# ---------------------------------------------------------------------------
# The update rule
# ---------------------------------------------------------------------------
class _TrialCtx:
    """State for building one batch."""

    def __init__(self, store, namespace, batch, cfg, user_clock,
                 core_clock, user_id, llm_core, index, prior_meta):
        self.store = store
        self.ns = namespace
        self.batch = batch
        self.cfg = cfg
        self.uclock = user_clock
        self.cclock = core_clock
        self.user_id = user_id
        self.core = llm_core or ""
        self.index = index
        self.prior_meta = prior_meta
        self._meta_cache: Dict[str, Dict[str, Any]] = {}

    # contributions ------------------------------------------------------
    def mem(self, mid, counter, delta=1):
        self.batch.contributions.append(
            (FL_MEMORY, (mid,), counter, self.uclock, int(delta)))

    def fact(self, core, mt, ft, counter, delta=1, clock=None):
        self.batch.contributions.append(
            (FL_FACT, (core or "", mt or "", ft or ""), counter,
             self.cclock if clock is None else clock, int(delta)))

    def bin(self, gate, core, mt, b, counter, delta=1, clock=None):
        self.batch.contributions.append(
            (FL_BIN, (gate, core or "", mt or "", int(b)), counter,
             self.cclock if clock is None else clock, int(delta)))

    def trial_inc(self, col, delta):
        self.batch.trial_increments[col] = (
            self.batch.trial_increments.get(col, 0) + int(delta))

    # memory metadata -----------------------------------------------------
    def meta(self, mid: str) -> Dict[str, Any]:
        """A memory's metadata as known so far (this batch first)."""
        if mid in self._meta_cache:
            return self._meta_cache[mid]
        row = self.store.get_fl_memory(mid, namespace=self.ns) or {}
        m = {
            "memory_type": row.get("memory_type") or "",
            "fact_type": row.get("fact_type") or "",
            "llm_core": row.get("llm_core") or "",
            "admit_bin": row.get("fl_admit_bin"),
            "admit_core": row.get("fl_admit_llm_core") or "",
            "admit_mt": row.get("fl_admit_memory_type") or "",
            "first_used": row.get("fl_first_used_clock"),
            "never_used": row.get("fl_never_used") or 0,
        }
        prior = self.prior_meta.get(mid)
        if prior and not m["memory_type"]:
            for k in ("memory_type", "fact_type", "llm_core"):
                if prior.get(k):
                    m[k] = prior[k]
            self.batch.memory_meta.setdefault(mid, {}).update({
                k: prior[k] for k in ("memory_type", "fact_type",
                                      "llm_core") if prior.get(k)})
        self._meta_cache[mid] = m
        return m

    def fact_key(self, mid: str) -> Tuple[str, str, str]:
        m = self.meta(mid)
        mt = m["memory_type"]
        return (m["llm_core"] or self.core, mt, m["fact_type"] or mt)


def _prior_meta(prior_events: Iterable[Dict[str, Any]]
                ) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for e in prior_events or ():
        if (e.get("event") == "write" and e.get("decision") == "admit"
                and e.get("memory_id")):
            out[e["memory_id"]] = {
                "memory_type": e.get("memory_type") or "",
                "fact_type": e.get("fact_type") or "",
                "llm_core": e.get("llm_core") or "",
            }
    return out


def apply_trial(store, namespace: Optional[str],
                trial_events: Iterable[Dict[str, Any]],
                prior_events: Iterable[Dict[str, Any]] = (),
                config: Optional[FastLoopConfig] = None) -> bool:
    """Fold one trial's events into the store's fast-loop statistics.

    ``trial_events`` are events of ONE ``(run_id, trial_id)``. The first
    application needs the trial's ``reward`` event (it fixes the trial's
    clocks and creates its ``trial_stats`` row); later calls apply only
    events not applied yet. ``prior_events`` (the user's earlier events)
    fill in metadata of memories the store has no row for. Returns True
    when anything was applied.
    """
    cfg = config or FastLoopConfig()
    events = [
        canonical_event(e) for e in trial_events
        if isinstance(e, dict) and e.get("event") in HANDLED_EVENTS
        and e.get("trial_id") is not None
    ]
    if not events:
        return False
    run_id = events[0].get("run_id") or ""
    trial_id = _tid(events[0].get("trial_id"))
    events = [e for e in events
              if (e.get("run_id") or "") == run_id
              and _tid(e.get("trial_id")) == trial_id]

    existing = store.get_trial_stats(run_id, trial_id, namespace=namespace)
    applied = (store.fl_applied_keys(run_id, trial_id, namespace=namespace)
               if existing else set())
    keyed: List[Tuple[str, Dict[str, Any]]] = []
    seen = set()
    for e in events:
        k = event_key(e)
        if k in applied or k in seen:
            continue
        seen.add(k)
        keyed.append((k, e))
    if not keyed:
        return False
    reward = next((e for _, e in keyed if e["event"] == "reward"), None)
    if existing is None and reward is None:
        return False

    batch = FastLoopBatch(run_id=run_id, trial_id=trial_id,
                          gamma=cfg.discount_gamma,
                          on_time=existing is None)
    if existing is None:
        user_id = reward.get("user_id") or next(
            (e.get("user_id") for _, e in keyed if e.get("user_id")), "")
        core = reward.get("llm_core") or next(
            (e.get("llm_core") for _, e in keyed if e.get("llm_core")), "")
        uclock = store.fl_clock("user", user_id, namespace=namespace) + 1
        cclock = store.fl_clock("core", core, namespace=namespace) + 1
        batch.new_trial = {
            "user_id": user_id, "llm_core": core, "user_clock": uclock,
            "core_clock": cclock,
            "missing_expected": len(reward.get("missing_facts") or []),
            "reward": reward.get("reward_value"),
        }
        batch.clock_updates = {("user", user_id): uclock,
                               ("core", core): cclock}
        index = {"cand": {}, "injected": [], "red": {}, "dtm": {},
                 "budget": {}}
    else:
        user_id, core = existing["user_id"], existing["llm_core"]
        uclock, cclock = existing["user_clock"], existing["core_clock"]
        index = existing["trial_index"] or {}
        index.setdefault("cand", {})
        index.setdefault("injected", [])
        index.setdefault("red", {})
        index.setdefault("dtm", {})
        index.setdefault("budget", {})
    index_before = json.dumps(index, sort_keys=True)

    ctx = _TrialCtx(store, namespace, batch, cfg, uclock, cclock,
                    user_id, core, index, _prior_meta(prior_events))
    keyed.sort(key=lambda ke: _ORDER.get(ke[1]["event"], 99))
    for k, e in keyed:
        handler = _HANDLERS.get(e["event"])
        if handler is not None:
            handler(ctx, e)
        batch.applied_keys.append(k)
    if json.dumps(index, sort_keys=True) != index_before:
        batch.trial_set["trial_index"] = index
    store.apply_fast_loop_batch(batch, namespace=namespace)
    return True


# ---- handlers -------------------------------------------------------------
def _on_write(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    decision = e.get("decision")
    mt = e.get("memory_type") or ""
    ft = e.get("fact_type") or mt
    core = e.get("llm_core") or ctx.core
    max_sim = e.get("max_sim")
    b = ctx.cfg.bin(max_sim) if isinstance(max_sim, (int, float)) else None
    if decision == "admit":
        ctx.fact(core, mt, ft, "admits")
        if e.get("tier") == "probation":
            ctx.fact(core, mt, ft, "probation_admits")
        mid = e.get("memory_id")
        if mid:
            ctx.batch.memory_meta.setdefault(mid, {}).update({
                "memory_type": mt, "fact_type": ft, "llm_core": core,
                "user_id": e.get("user_id") or ctx.user_id,
                "written_trial_id": ctx.batch.trial_id,
                "fl_run_id": ctx.batch.run_id,
            })
            cache = ctx._meta_cache.setdefault(mid, ctx.meta(mid))
            cache.update({"memory_type": mt, "fact_type": ft,
                          "llm_core": core})
            if b is not None:
                ctx.batch.memory_set.setdefault(mid, {}).update({
                    "fl_admit_bin": b, "fl_admit_llm_core": core,
                    "fl_admit_memory_type": mt,
                })
                cache.update({"admit_bin": b, "admit_core": core,
                              "admit_mt": mt})
        if b is not None:
            ctx.bin(GATE_NOVELTY, core, mt, b, "admitted")
    elif decision == "reject":
        ctx.fact(core, mt, ft, "rejects")
        if b is not None:
            ctx.bin(GATE_NOVELTY, core, mt, b, "rejected")
        sid = e.get("shadow_id")
        if sid:
            ctx.batch.refs[SHADOW_PREFIX + sid] = {
                "bin": b, "llm_core": core, "memory_type": mt,
                "fact_type": ft, "clock": ctx.cclock,
            }
    elif decision == "update":
        ctx.fact(core, mt, ft, "updates")
    elif decision == "noop":
        ctx.fact(core, mt, ft, "noops")


def _on_tier(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    mid = e.get("memory_id")
    if not mid:
        return
    core, mt, ft = ctx.fact_key(mid)
    action = e.get("action")
    if action == "promote":
        ctx.fact(core, mt, ft, "probation_promotions")
    elif action == "expire":
        ctx.fact(core, mt, ft, "probation_expiries")
        _mark_never_used(ctx, mid)


def _mark_never_used(ctx: _TrialCtx, mid: str) -> None:
    m = ctx.meta(mid)
    if m["admit_bin"] is None or m["first_used"] is not None or m[
            "never_used"]:
        return
    ctx.bin(GATE_NOVELTY, m["admit_core"], m["admit_mt"], m["admit_bin"],
            "admitted_never_used")
    ctx.batch.memory_set.setdefault(mid, {})["fl_never_used"] = ctx.cclock
    m["never_used"] = ctx.cclock


def _on_retrieval(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    kept = {i for i in (e.get("kept_ids") or []) if i}
    core = e.get("llm_core") or ctx.core
    for c in e.get("candidates") or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        mid = c["id"]
        is_kept = mid in kept
        ctx.mem(mid, "fl_retrievals")
        if is_kept:
            ctx.mem(mid, "fl_kept")
        score = c.get("score")
        if not isinstance(score, (int, float)):
            score = c.get("raw_cosine")
        if not isinstance(score, (int, float)):
            continue
        b = ctx.cfg.bin(score)
        mt = ctx.meta(mid)["memory_type"]
        ctx.index["cand"][mid] = [b, mt, bool(is_kept), core]
        if not is_kept:
            ctx.bin(GATE_RETRIEVAL, core, mt, b, "dropped")


def _on_injection(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    from aios.memory.learner.episodes import count_tokens

    injected = []
    for item in e.get("injected") or []:
        if isinstance(item, dict) and item.get("id"):
            mid = item["id"]
            injected.append(mid)
            ctx.mem(mid, "fl_injected")
            tokens = count_tokens(item.get("text") or "")
            if tokens:
                ctx.mem(mid, "fl_injected_tokens", tokens)
            ctx.batch.memory_max.setdefault(mid, {})[
                "last_injected_trial"] = ctx.uclock
            core, mt, ft = ctx.fact_key(mid)
            ctx.fact(core, mt, ft, "injected")
    ctx.index["injected"] = sorted(set(ctx.index["injected"]) | set(
        injected))
    ctx.trial_inc("injected_count", len(injected))
    ctx.trial_inc("block_tokens", int(e.get("memory_block_tokens") or 0))
    core = e.get("llm_core") or ctx.core
    for d in e.get("redundancy_drops") or []:
        if not isinstance(d, dict):
            continue
        sim = d.get("similarity")
        dropped = d.get("dropped_id")
        if not dropped or not isinstance(sim, (int, float)):
            continue
        b = ctx.cfg.bin(sim)
        mt = ctx.meta(dropped)["memory_type"]
        ctx.bin(GATE_REDUNDANCY, core, mt, b, "dropped")
        ctx.index["red"][dropped] = [b, mt, core]
        # The retrieval event's kept_ids are taken after BOTH retrieve
        # gates, so the retrieval handler counted this candidate as a
        # similarity drop. It passed the similarity gate: undo the drop;
        # the loop below counts it as kept but not injected.
        cand = ctx.index["cand"].get(dropped)
        if cand is not None and not cand[2]:
            ctx.bin(GATE_RETRIEVAL, cand[3], cand[1], cand[0], "dropped",
                    -1)
            cand[2] = True
    injected_set = set(injected)
    for mid, (b, mt, kept, core) in sorted(ctx.index["cand"].items()):
        if kept and mid not in injected_set:
            ctx.bin(GATE_RETRIEVAL, core, mt, b, "kept_not_injected")
            if mid not in ctx.index["red"]:
                # Kept by both retrieve gates, not injected: cut by the
                # token budget / max_memories (Subtask 16 follow-up).
                ctx.bin(GATE_BUDGET, core, mt, b, "dropped")
                ctx.index["budget"][mid] = [b, mt, core]


def _on_usage(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    for label in e.get("labels") or []:
        if not isinstance(label, dict) or not label.get("memory_id"):
            continue
        mid = label["memory_id"]
        used = bool(label.get("used"))
        ctx.mem(mid, "fl_used" if used else "fl_unused")
        core, mt, ft = ctx.fact_key(mid)
        ctx.fact(core, mt, ft, "labeled_used" if used else "labeled_unused")
        ctx.trial_inc("used_count" if used else "unused_count", 1)
        cand = ctx.index["cand"].get(mid)
        if cand is not None and cand[2]:
            b, bmt, _, bcore = cand
            ctx.bin(GATE_RETRIEVAL, bcore, bmt, b,
                    "kept_used" if used else "kept_unused")
        if used:
            ctx.batch.memory_max.setdefault(mid, {})[
                "last_used_trial"] = ctx.uclock
            _resolve_first_use(ctx, mid)


def _resolve_first_use(ctx: _TrialCtx, mid: str) -> None:
    """Credit ``admitted_later_used`` at the memory's admit bin once, at
    the clock of its EARLIEST use (moving the credit if an earlier use
    arrives late)."""
    m = ctx.meta(mid)
    prev = m["first_used"]
    if prev is not None and ctx.cclock >= prev:
        return
    ctx.batch.memory_set.setdefault(mid, {})[
        "fl_first_used_clock"] = ctx.cclock
    m["first_used"] = ctx.cclock
    if m["admit_bin"] is None:
        return
    args = (GATE_NOVELTY, m["admit_core"], m["admit_mt"], m["admit_bin"])
    if prev is not None:
        ctx.bin(*args, "admitted_later_used", -1, clock=prev)
    ctx.bin(*args, "admitted_later_used", 1)
    if m["never_used"]:
        ctx.bin(*args, "admitted_never_used", -1, clock=m["never_used"])
        ctx.batch.memory_set[mid]["fl_never_used"] = 0
        m["never_used"] = 0


def _on_reward(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    if ctx.batch.new_trial is None and e.get("reward_value") is not None:
        ctx.batch.trial_set["reward"] = e.get("reward_value")


def _on_miss(ctx: _TrialCtx, e: Dict[str, Any]) -> None:
    attribution = e.get("attribution") or "unknown"
    category = e.get("fact_category") or "unknown"
    micro = _micro(ctx.cfg.miss_weight(category))
    for key in ("attr:" + attribution, "fact:" + category):
        ctx.batch.trial_misses[key] = ctx.batch.trial_misses.get(key, 0) + 1
        ctx.batch.trial_misses_w[key] = (
            ctx.batch.trial_misses_w.get(key, 0) + micro)
    matched = e.get("matched_memory_id")
    if not matched:
        return
    if matched.startswith(SHADOW_PREFIX):
        if attribution != ATTR_WRITE_GATE:
            return
        ref = ctx.batch.refs.get(matched) or ctx.store.get_fl_ref(
            matched, namespace=ctx.ns)
        if not ref:
            return
        if ref.get("bin") is not None:
            # A reject counts once in rejected_then_missed, however many
            # of its facts are later missed (across trials), weighted by
            # its most reliable miss: the bin's rate stays in [0, 1]. The
            # credit goes to the reject's own clock, so the result does
            # not depend on the order the misses arrive in.
            prev = ref.get("missed_micro")
            if prev is None or micro > prev:
                args = (GATE_NOVELTY, ref["llm_core"], ref["memory_type"],
                        ref["bin"])
                clock = ref.get("clock")
                if prev is None:
                    ctx.bin(*args, "rejected_then_missed", clock=clock)
                ctx.bin(*args, "rejected_then_missed_w",
                        micro - (prev or 0), clock=clock)
                ref = dict(ref, missed_micro=micro)
                ctx.batch.refs[matched] = ref
        ctx.fact(ref["llm_core"], ref["memory_type"], ref["fact_type"],
                 "write_gate_misses")
        ctx.fact(ref["llm_core"], ref["memory_type"], ref["fact_type"],
                 "write_gate_misses_w", micro)
        return
    ctx.mem(matched, "miss:" + attribution)
    ctx.mem(matched, "missw:" + attribution, micro)
    red = ctx.index["red"].get(matched)
    target = None
    if attribution == ATTR_RETRIEVAL_GATE and red is None:
        cand = ctx.index["cand"].get(matched)
        if cand is not None and not cand[2]:
            b, mt, _, core = cand
            target = (GATE_RETRIEVAL, core, mt, b)
    elif attribution in (ATTR_INJECTION_GATE, ATTR_RETRIEVAL_GATE):
        # A redundancy drop (logs from before the attribution fix call
        # it retrieval_gate).
        if red is not None:
            b, mt, core = red
            target = (GATE_REDUNDANCY, core, mt, b)
        elif (attribution == ATTR_INJECTION_GATE
              and matched in ctx.index.get("budget", {})):
            # Cut by the token budget / max_memories: a displacement.
            b, mt, core = ctx.index["budget"][matched]
            target = (GATE_BUDGET, core, mt, b)
    if target is not None:
        # A drop counts once per trial in dropped_then_missed, however
        # many of its facts were missed, weighted by its most reliable
        # miss: the bin's rate stays in [0, 1].
        key = f"{target[0]}|{matched}"
        prev = ctx.index["dtm"].get(key)
        if prev is None or micro > prev:
            if prev is None:
                ctx.bin(*target, "dropped_then_missed")
            ctx.bin(*target, "dropped_then_missed_w", micro - (prev or 0))
            ctx.index["dtm"][key] = micro


_HANDLERS = {
    "write": _on_write,
    "tier": _on_tier,
    "retrieval": _on_retrieval,
    "injection": _on_injection,
    "usage": _on_usage,
    "reward": _on_reward,
    "miss": _on_miss,
}


def finalize_run(store, namespace: Optional[str], run_id: str,
                 config: Optional[FastLoopConfig] = None) -> int:
    """Close a run: every memory the run admitted (with a novelty bin)
    that was never labeled used and has not expired gets
    ``admitted_never_used``. Idempotent. Returns the memories marked.

    Not called online (a run has no end event); ``scripts/fast_loop.py
    replay --finalize`` and ``finalize`` call it.
    """
    cfg = config or FastLoopConfig()
    batch = FastLoopBatch(run_id=run_id, trial_id="__finalize__",
                          gamma=cfg.discount_gamma, on_time=False)
    marked = 0
    for row in store.list_fl_run_memories(run_id, namespace=namespace):
        if (row["fl_admit_bin"] is None
                or row["fl_first_used_clock"] is not None
                or row["fl_never_used"]):
            continue
        core = row["fl_admit_llm_core"]
        clock = store.fl_clock("core", core, namespace=namespace)
        batch.contributions.append(
            (FL_BIN, (GATE_NOVELTY, core, row["fl_admit_memory_type"],
                      int(row["fl_admit_bin"])),
             "admitted_never_used", clock, 1))
        batch.memory_set[row["memory_id"]] = {"fl_never_used": clock}
        marked += 1
    if marked:
        store.apply_fast_loop_batch(batch, namespace=namespace)
    return marked


# ---------------------------------------------------------------------------
# Online / replay driver
# ---------------------------------------------------------------------------
class FastLoopSubscriber:
    """Applies trials to the store as their events stream by.

    Register with ``episode_logger.subscribe(subscriber.on_event)``.
    ``asynchronous=True`` (online) hands each event to one background
    worker thread; ``False`` (replay, tests) processes it inline. Both
    use the same :meth:`process`, so a replay of a log reproduces the
    online statistics.
    """

    def __init__(self, store, config: FastLoopConfig,
                 namespace: Optional[str] = None,
                 asynchronous: bool = True,
                 max_pending_trials: int = 256,
                 max_applied_trials: int = 4096,
                 max_queue: int = 100_000) -> None:
        self._store = store
        self._cfg = config
        self._ns = namespace
        self._lock = threading.RLock()
        self._pending: "OrderedDict[tuple, List[dict]]" = OrderedDict()
        self._applied: "OrderedDict[tuple, None]" = OrderedDict()
        self._max_pending = max_pending_trials
        self._max_applied = max_applied_trials
        # (run_id, user_id) -> admitted write events (memory metadata).
        self._user_writes: "OrderedDict[tuple, deque]" = OrderedDict()
        self.latencies_ms: deque = deque(maxlen=10_000)
        self.dropped_events = 0
        # Trial hooks (Subtask 16, the batch loop): called as
        # ``hook((run_id, trial_id), events)`` right after a trial's
        # FIRST application, with its events plus its ``explore`` events
        # (which the fast loop itself does not count).
        self.trial_hooks: List[Any] = []
        self._extras: "OrderedDict[tuple, List[dict]]" = OrderedDict()
        self._queue: Optional[queue.Queue] = None
        if asynchronous:
            self._queue = queue.Queue(maxsize=max_queue)
            self._worker = threading.Thread(
                target=self._run, name="fast-loop", daemon=True)
            self._worker.start()

    # ------------------------------------------------------------------
    def on_event(self, event: Dict[str, Any]) -> None:
        """Episode-logger subscriber callback. Never raises."""
        try:
            if self._queue is None:
                self.process(event)
                return
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                self.dropped_events += 1
                logger.warning("fast-loop queue full; event dropped")
        except Exception:  # pragma: no cover - defensive
            logger.warning("fast-loop subscriber failed (swallowed)",
                           exc_info=True)

    def _run(self) -> None:
        while True:
            event = self._queue.get()
            try:
                self.process(event)
            except Exception:  # pragma: no cover - defensive
                logger.warning("fast-loop update failed (swallowed)",
                               exc_info=True)
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 30.0) -> bool:
        """Wait until every queued event has been processed."""
        if self._queue is None:
            return True
        deadline = time.time() + timeout
        while self._queue.unfinished_tasks:
            if time.time() > deadline:
                return False
            time.sleep(0.01)
        return True

    # ------------------------------------------------------------------
    def process(self, event: Dict[str, Any]) -> None:
        """Handle one event (inline). Never raises."""
        try:
            with self._lock:
                self._process(event)
        except Exception:
            logger.warning("fast-loop event failed (swallowed)",
                           exc_info=True)

    def _process(self, event: Dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        etype = event.get("event")
        if etype in HOOK_ONLY_EVENTS:
            tid = _tid(event.get("trial_id"))
            if tid is not None:
                k = (event.get("run_id") or "", tid)
                self._extras.setdefault(k, []).append(dict(event))
                self._extras.move_to_end(k)
                while len(self._extras) > self._max_applied:
                    self._extras.popitem(last=False)
            return
        if etype not in HANDLED_EVENTS:
            return
        event = canonical_event(event)
        tid = _tid(event.get("trial_id"))
        if tid is None:
            return
        run_id = event.get("run_id") or ""
        key = (run_id, tid)
        if etype == "write" and event.get("decision") == "admit":
            ukey = (run_id, event.get("user_id"))
            writes = self._user_writes.setdefault(ukey, deque(maxlen=2048))
            writes.append(event)
            self._user_writes.move_to_end(ukey)
            while len(self._user_writes) > self._max_pending:
                self._user_writes.popitem(last=False)

        if key in self._applied or (
                key not in self._pending
                and self._store.get_trial_stats(
                    run_id, tid, namespace=self._ns) is not None):
            # Late event of an applied trial: apply incrementally.
            self._apply(key, [event], late=True)
            return

        buf = self._pending.setdefault(key, [])
        buf.append(event)
        self._pending.move_to_end(key)
        if etype == "reward":
            # Another trial of this user still waiting for misses will
            # not get them: apply it with what arrived.
            for other in [k for k, evs in self._pending.items()
                          if k != key and k[0] == run_id
                          and self._has_reward(evs)
                          and self._user(evs) == event.get("user_id")]:
                self._apply(other, self._pending.pop(other))
        if self._ready(buf):
            self._apply(key, self._pending.pop(key))
        while len(self._pending) > self._max_pending:
            old_key, old = self._pending.popitem(last=False)
            if self._has_reward(old):
                self._apply(old_key, old)
            else:
                logger.warning(
                    "fast loop dropped %d buffered events of trial %s "
                    "(no reward)", len(old), old_key)

    @staticmethod
    def _has_reward(events: List[dict]) -> bool:
        return any(e.get("event") == "reward" for e in events)

    @staticmethod
    def _user(events: List[dict]) -> Optional[str]:
        return next((e.get("user_id") for e in events
                     if e.get("event") == "reward"), None)

    @staticmethod
    def _ready(events: List[dict]) -> bool:
        reward = next((e for e in events if e.get("event") == "reward"),
                      None)
        if reward is None:
            return False
        expected = len(reward.get("missing_facts") or [])
        got = sum(1 for e in events if e.get("event") == "miss")
        return got >= expected

    def _apply(self, key: tuple, events: List[dict],
               late: bool = False) -> None:
        user_id = next((e.get("user_id") for e in events
                        if e.get("user_id")), None)
        prior = list(self._user_writes.get((key[0], user_id), ()))
        t0 = time.perf_counter()
        applied = apply_trial(self._store, self._ns, events, prior,
                              self._cfg)
        ms = (time.perf_counter() - t0) * 1000.0
        if applied and not late:
            self.latencies_ms.append(ms)
            logger.info("fast loop applied trial %s/%s in %.1f ms",
                        key[0], key[1], ms)
            extras = self._extras.pop(key, [])
            for hook in list(self.trial_hooks):
                try:
                    hook(key, list(events) + extras)
                except Exception:
                    logger.warning("fast-loop trial hook failed "
                                   "(swallowed)", exc_info=True)
        self._applied[key] = None
        self._applied.move_to_end(key)
        while len(self._applied) > self._max_applied:
            self._applied.popitem(last=False)

    def drain(self) -> int:
        """Apply every buffered trial that has its reward (end of a
        replay). Returns the trials applied."""
        with self._lock:
            ready = [k for k, evs in self._pending.items()
                     if self._has_reward(evs)]
            for k in ready:
                self._apply(k, self._pending.pop(k))
        return len(ready)


def register_fast_loop(memory_manager, episode_logger,
                       memory_config: Optional[Dict[str, Any]]):
    """Register the fast-loop subscriber when it is enabled.

    Called once at kernel startup. Reuses the write tiers' sidecar store
    when they opened one (one connection per file). Returns the
    subscriber, or ``None`` when the fast loop is off.
    """
    config = getattr(memory_manager, "_fast_loop_config", None)
    if config is None:
        config = FastLoopConfig.from_config(memory_config)
    if not config.enabled:
        return None
    store = getattr(memory_manager, "_write_tier_store", None)
    learner_cfg = (memory_config or {}).get("gate_learner", {}) or {}
    if store is None:
        from aios.memory.learner.store import LearnerStore

        store = LearnerStore(
            learner_cfg.get("sidecar_path",
                            ".aios_state/gate_learner.sqlite"),
            namespace=learner_cfg.get("namespace", "default"),
        )
    subscriber = FastLoopSubscriber(store, config, asynchronous=True)
    episode_logger.subscribe(subscriber.on_event)
    memory_manager._fast_loop = subscriber
    return subscriber


# ---------------------------------------------------------------------------
# Offline replay
# ---------------------------------------------------------------------------
def read_episode_log(path: str) -> List[Dict[str, Any]]:
    """Events of one episode-log JSONL file, in file order (blank and
    unparseable lines skipped)."""
    events = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


def replay_events(events: Iterable[Dict[str, Any]], store,
                  namespace: Optional[str] = None,
                  config: Optional[FastLoopConfig] = None,
                  finalize: bool = False,
                  trial_hooks: Iterable[Any] = ()) -> Dict[str, int]:
    """Apply saved events through the online subscriber, inline.

    The same code path as the kernel's subscriber, so replaying a run's
    log into an empty sidecar reproduces the statistics the kernel
    wrote online. ``trial_hooks`` (e.g. a batch loop's
    ``on_trial_applied``) run after each trial's first application, as
    online. ``finalize`` also closes every run seen
    (:func:`finalize_run`). Returns ``{"events", "trials",
    "finalized"}``.
    """
    cfg = config or FastLoopConfig()
    sub = FastLoopSubscriber(store, cfg, namespace=namespace,
                             asynchronous=False)
    sub.trial_hooks.extend(trial_hooks)
    runs: List[str] = []
    n = 0
    for e in events:
        n += 1
        if isinstance(e, dict) and e.get("run_id") and (
                e.get("run_id") not in runs):
            runs.append(e["run_id"])
        sub.process(e)
    sub.drain()
    finalized = 0
    if finalize:
        for run_id in runs:
            finalized += finalize_run(store, namespace, run_id, cfg)
    trials = sum(len(store.list_trial_stats(run_id=r, namespace=namespace))
                 for r in runs)
    return {"events": n, "trials": trials, "finalized": finalized}
