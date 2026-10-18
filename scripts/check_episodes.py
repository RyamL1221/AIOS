#!/usr/bin/env python3
"""Episode-log invariant checker (Subtask 9 dev-monitoring).

Given a run-scoped episode log (``logs/episodes/<run_id>.jsonl``, written
by ``aios/memory/learner/episodes.py``) and the gate mode it was produced
under, assert every structural invariant the pipeline is supposed to hold.
Used standalone (``python scripts/check_episodes.py <log> --mode static``)
and imported by ``scripts/e2e_smoke.py``.

The gate mode is one of ``none`` | ``static`` | ``linucb`` | ``native``.
Mode drives the mode-conditional checks (gate-signal nullness, redundancy
detail, extraction tokens).

Invariants checked (each is an independent, named check; the set is easy
to extend — add a function to ``_CHECKS``):

* ``required_events`` — every trial_id has at least one of each required
  event (``write``, ``retrieval``, ``injection``, ``response``,
  ``usage``, ``reward``, ``store_count``). The required set is the module
  constant ``REQUIRED_EVENTS`` — extend it there.
* ``write_gate_signal`` — ``max_sim`` and ``threshold`` on every ``write``
  event are non-null under ``static``/``linucb`` and null under
  ``none``/``native``.
* ``redundancy_detail`` — ``redundancy_pairwise`` on every ``injection``
  event is a list under ``static``/``linucb`` and null under
  ``none``/``native``.
* ``retrieval_threshold`` — a ``retrieval`` event with candidates carries
  the applied ``threshold`` (similarity) and ``redundancy_threshold``
  under ``static``/``linucb``, both null under ``none``/``native``
  (Subtask 15).
* ``extraction_tokens`` — a positive extraction token count appears only
  in ``native`` mode (and must NOT appear in the other three).
* ``response_tokens`` — every ``response`` event has a positive provider
  prompt-or-completion token count.
* ``reward_range`` — every ``reward`` event's ``reward_value`` and each
  judge score lie within the judge's ``[1, 5]`` range.
* ``store_count_monotonic`` — within a single user's session the
  ``store_count`` never decreases (ordered by trial_id).
* ``fast_loop`` (only with ``--fast-loop-sidecar``, Subtask 14) — every
  trial with a ``reward`` event has a ``trial_stats`` row in the sidecar,
  and the sidecar's fast-loop statistics equal a fresh replay of the log
  (the full canonical snapshot when the sidecar holds only this run;
  otherwise this run's trial rows).

Exit code: 0 if every check passes, 1 if any fails.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

# Gate modes.
MODES = ("none", "static", "linucb", "native")

# Modes in which the gates actually run (so gate signals are populated).
_GATED_MODES = ("static", "linucb")
# Write-event decisions. ``update`` / ``noop`` (Subtask 13) are an
# in-place update of an existing memory and an update that changed
# nothing; neither goes through the novelty gate.
_UPDATE_DECISIONS = ("update", "noop")
_WRITE_DECISIONS = ("admit", "reject") + _UPDATE_DECISIONS

# Valid miss-attribution categories (Subtask 11). Mirrors
# aios.memory.learner.attribution.ATTRIBUTION_CATEGORIES; duplicated here
# so the checker stays importable without the aios package on the path.
_VALID_ATTRIBUTIONS = (
    "injected_unused",
    "injection_gate",
    "retrieval_gate",
    "retrieval_miss",
    "write_gate",
    "never_written",
)

# Valid tier-event actions (Subtask 12). Mirrors
# aios.memory.learner.write_tiers.TIER_ACTIONS.
_VALID_TIER_ACTIONS = ("promote", "expire")

# Events every trial must have at least one of. Extend here.
REQUIRED_EVENTS = (
    "write",
    "retrieval",
    "injection",
    "response",
    "usage",
    "reward",
    "store_count",
)

# Events required ONLY when a precondition holds for that trial. The usage
# labeler emits a ``usage`` event per trial ONLY when at least one memory
# was injected (nothing to label otherwise) — so a trial whose injection
# was empty legitimately has no ``usage`` event. Map: event -> predicate
# over the trial's events; when the predicate is False, the event is not
# required for that trial.
def _trial_injected_something(trial_events: List[Dict[str, Any]]) -> bool:
    for e in trial_events:
        if e.get("event") == "injection" and (e.get("injected") or []):
            return True
    return False


CONDITIONAL_EVENTS = {
    "usage": _trial_injected_something,
}

# The judge's score range (holistic reward + per-dimension judge scores).
JUDGE_MIN = 1.0
JUDGE_MAX = 5.0


# --------------------------------------------------------------------------
# Result types
# --------------------------------------------------------------------------
@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class CheckReport:
    log_path: str
    mode: str
    results: List[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.passed for r in self.results)

    def add(self, name: str, passed: bool, detail: str = "") -> None:
        self.results.append(CheckResult(name, passed, detail))


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------
def load_events(log_path: str) -> List[Dict[str, Any]]:
    """Load a JSONL episode log into a list of event dicts."""
    events: List[Dict[str, Any]] = []
    with open(log_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            events.append(json.loads(line))
    return events


def _norm_trial(tid: Any) -> Optional[str]:
    """Canonicalize a trial id for grouping.

    The agent/injector events carry ``trial_id`` as a string (e.g.
    ``"0"``) while the harness report path emits it as an int (``0``);
    both denote the same trial, so group on the string form. ``None``
    stays ``None``.
    """
    if tid is None:
        return None
    return str(tid)


def _by_trial(events: List[Dict[str, Any]]) -> Dict[Any, List[Dict[str, Any]]]:
    out: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    for e in events:
        out[_norm_trial(e.get("trial_id"))].append(e)
    return out


# --------------------------------------------------------------------------
# Individual checks. Each takes (events, mode) and returns (passed, detail).
# --------------------------------------------------------------------------
def _check_required_events(events, mode):
    by_trial = _by_trial(events)
    if not by_trial:
        return False, "no events / no trials in log"
    missing: List[str] = []
    for tid, evs in by_trial.items():
        present = {e.get("event") for e in evs}
        gap = []
        for ev in REQUIRED_EVENTS:
            if ev in present:
                continue
            # Conditionally-required events are only required when their
            # precondition holds for this trial.
            pred = CONDITIONAL_EVENTS.get(ev)
            if pred is not None and not pred(evs):
                continue
            gap.append(ev)
        if gap:
            missing.append(f"trial {tid!r} missing {gap}")
    if missing:
        return False, "; ".join(missing)
    return True, f"{len(by_trial)} trials, all required events present"


def _check_write_gate_signal(events, mode):
    writes = [e for e in events if e.get("event") == "write"]
    if not writes:
        return False, "no write events"
    gated = mode in _GATED_MODES
    bad: List[str] = []
    for e in writes:
        ms, th = e.get("max_sim"), e.get("threshold")
        if e.get("decision") not in _WRITE_DECISIONS:
            bad.append(
                f"trial {e.get('trial_id')!r}: unknown write decision "
                f"{e.get('decision')!r}"
            )
            continue
        # Updates and no-ops (Subtask 13) are not gated: no probe ran,
        # so both signals are null in every mode.
        if gated and e.get("decision") not in _UPDATE_DECISIONS:
            if ms is None or th is None:
                bad.append(
                    f"trial {e.get('trial_id')!r} mem {e.get('memory_id')!r}: "
                    f"max_sim={ms} threshold={th} (expected non-null)"
                )
        else:
            if ms is not None or th is not None:
                bad.append(
                    f"trial {e.get('trial_id')!r} mem {e.get('memory_id')!r}: "
                    f"max_sim={ms} threshold={th} (expected null)"
                )
    if bad:
        return False, "; ".join(bad[:5]) + (
            f" (+{len(bad) - 5} more)" if len(bad) > 5 else ""
        )
    kind = "non-null" if gated else "null"
    return True, f"{len(writes)} write events, gate signals {kind} as expected"


def _check_redundancy_detail(events, mode):
    injections = [e for e in events if e.get("event") == "injection"]
    if not injections:
        return False, "no injection events"
    gated = mode in _GATED_MODES
    bad: List[str] = []
    for e in injections:
        detail = e.get("redundancy_pairwise")
        if gated:
            if not isinstance(detail, list):
                bad.append(
                    f"trial {e.get('trial_id')!r}: redundancy_pairwise="
                    f"{type(detail).__name__} (expected list)"
                )
        else:
            if detail is not None:
                bad.append(
                    f"trial {e.get('trial_id')!r}: redundancy_pairwise="
                    f"{type(detail).__name__} (expected null)"
                )
    if bad:
        return False, "; ".join(bad[:5])
    kind = "list" if gated else "null"
    return True, f"{len(injections)} injection events, redundancy detail {kind}"


def _check_retrieval_threshold(events, mode):
    """Retrieval events with candidates carry the applied similarity and
    redundancy thresholds under static / linucb, null under none /
    native (Subtask 15). A retrieval with no candidates ran no gate."""
    gated = mode in _GATED_MODES
    bad: List[str] = []
    n = 0
    for e in events:
        if e.get("event") != "retrieval" or not e.get("candidates"):
            continue
        n += 1
        for key in ("threshold", "redundancy_threshold"):
            val = e.get(key)
            if gated and not isinstance(val, (int, float)):
                bad.append(f"trial {e.get('trial_id')!r}: {key}={val!r} "
                           "(expected a number)")
            elif not gated and val is not None:
                bad.append(f"trial {e.get('trial_id')!r}: {key}={val!r} "
                           "(expected null)")
    if bad:
        return False, "; ".join(bad[:5])
    kind = "numbers" if gated else "null"
    return True, f"{n} gated retrieval events, thresholds {kind}"


def _extraction_count(e: Dict[str, Any]) -> float:
    """Total extraction tokens on a write event (0 when absent/empty).

    ``extraction_tokens`` (native only) is a dict carrying the fixed-
    tokenizer ``prompt_tokens`` (primary) plus provider usage. We treat
    the write as having extraction when any numeric token field is > 0.
    """
    et = e.get("extraction_tokens")
    if not isinstance(et, dict):
        return 0.0
    total = 0.0
    for v in et.values():
        if isinstance(v, (int, float)):
            total += v
        elif isinstance(v, dict):  # nested provider-usage dict
            for vv in v.values():
                if isinstance(vv, (int, float)):
                    total += vv
    return total


def _check_extraction_tokens(events, mode):
    writes = [e for e in events if e.get("event") == "write"]
    with_extraction = [e for e in writes if _extraction_count(e) > 0]
    if mode == "native":
        if not with_extraction:
            return False, (
                "native mode: no write event has extraction_tokens > 0"
            )
        return True, (
            f"{len(with_extraction)}/{len(writes)} writes carry extraction "
            "tokens (native)"
        )
    # Non-native: extraction tokens must never be positive.
    if with_extraction:
        ids = [e.get("memory_id") for e in with_extraction[:5]]
        return False, (
            f"mode {mode}: {len(with_extraction)} writes have extraction "
            f"tokens > 0 (expected none); e.g. {ids}"
        )
    return True, f"no extraction tokens in {mode} mode as expected"


def _check_response_tokens(events, mode):
    responses = [e for e in events if e.get("event") == "response"]
    if not responses:
        return False, "no response events"
    bad: List[str] = []
    for e in responses:
        pt = e.get("provider_prompt_tokens") or 0
        ct = e.get("provider_completion_tokens") or 0
        if (pt + ct) <= 0:
            bad.append(
                f"trial {e.get('trial_id')!r}: prompt={pt} completion={ct}"
            )
    if bad:
        return False, "; ".join(bad[:5])
    return True, f"{len(responses)} responses, all with provider tokens > 0"


def _check_reward_range(events, mode):
    rewards = [e for e in events if e.get("event") == "reward"]
    if not rewards:
        return False, "no reward events"
    bad: List[str] = []
    for e in rewards:
        rv = e.get("reward_value")
        if rv is not None and not (JUDGE_MIN <= rv <= JUDGE_MAX):
            bad.append(
                f"trial {e.get('trial_id')!r}: reward_value={rv} "
                f"out of [{JUDGE_MIN},{JUDGE_MAX}]"
            )
        for k, v in (e.get("judge_scores") or {}).items():
            if isinstance(v, (int, float)) and not (
                JUDGE_MIN <= v <= JUDGE_MAX
            ):
                bad.append(
                    f"trial {e.get('trial_id')!r}: {k}={v} "
                    f"out of [{JUDGE_MIN},{JUDGE_MAX}]"
                )
    if bad:
        return False, "; ".join(bad[:5])
    return True, (
        f"{len(rewards)} rewards, all within [{JUDGE_MIN},{JUDGE_MAX}]"
    )


def _trial_sort_key(tid: Any):
    """Sort trial ids numerically when possible, else lexicographically."""
    try:
        return (0, int(tid))
    except (TypeError, ValueError):
        return (1, str(tid))


def _check_store_count_monotonic(events, mode):
    scs = [e for e in events if e.get("event") == "store_count"]
    if not scs:
        return False, "no store_count events"
    # Group by user, order by trial_id, assert non-decreasing.
    by_user: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    for e in scs:
        by_user[e.get("user_id")].append(e)
    # A probation memory that expires (Subtask 12) is DELETED from the
    # store, so a user's count may drop by at most the number of that
    # user's expire events.
    expired_by_user: Dict[Any, int] = defaultdict(int)
    for e in events:
        if e.get("event") == "tier" and e.get("action") == "expire":
            expired_by_user[e.get("user_id")] += 1
    bad: List[str] = []
    for user, evs in by_user.items():
        evs_sorted = sorted(evs, key=lambda e: _trial_sort_key(e.get("trial_id")))
        prev = None
        allowance = expired_by_user.get(user, 0)
        for e in evs_sorted:
            cur = e.get("stored_count")
            if (prev is not None and cur is not None and cur < prev
                    and prev - cur <= allowance):
                allowance -= prev - cur
            elif prev is not None and cur is not None and cur < prev:
                bad.append(
                    f"user {user!r}: store_count {prev} -> {cur} "
                    f"at trial {e.get('trial_id')!r} (decreased)"
                )
            if cur is not None:
                prev = cur
    if bad:
        return False, "; ".join(bad[:5])
    return True, (
        f"{len(scs)} store_count events across {len(by_user)} users, "
        "non-decreasing"
        + (" (allowing for probation expiries)" if expired_by_user else "")
    )


def _check_miss_events(events, mode):
    """Miss-attribution invariant (Subtask 11).

    For each trial whose ``reward`` event carries N missing facts, the
    trial must have EXACTLY N ``miss`` events, each with a valid
    ``attribution`` category. A reward with no missing facts must have no
    miss events. Trials with no reward (or no missing_facts key) and no
    miss events are vacuously fine — so a run produced WITHOUT the
    missing-fact judge (the default) passes this check trivially.
    """
    by_trial = _by_trial(events)
    if not by_trial:
        # No trials: nothing to check (other checks report emptiness).
        return True, "no trials"
    bad: List[str] = []
    checked = 0
    for tid, evs in by_trial.items():
        rewards = [e for e in evs if e.get("event") == "reward"]
        misses = [e for e in evs if e.get("event") == "miss"]
        # Expected miss count = number of missing_facts on the reward(s).
        n_expected = 0
        for r in rewards:
            n_expected += len(r.get("missing_facts") or [])
        if n_expected == 0 and not misses:
            continue  # trivially fine (judge off / no misses)
        checked += 1
        if len(misses) != n_expected:
            bad.append(
                f"trial {tid!r}: {len(misses)} miss events but reward "
                f"reported {n_expected} missing facts"
            )
        for m in misses:
            att = m.get("attribution")
            if att not in _VALID_ATTRIBUTIONS:
                bad.append(
                    f"trial {tid!r}: miss event has invalid attribution "
                    f"{att!r}"
                )
    if bad:
        return False, "; ".join(bad[:5])
    if checked == 0:
        return True, "no missing facts in this run (judge off / no misses)"
    return True, (
        f"{checked} trial(s) with misses: miss-event count matches "
        "missing_facts and all categories valid"
    )


def _check_write_tiers(events, mode, expect_shadow=None):
    """Write-tier invariants (Subtask 12).

    * every stored write, and every novelty-gate reject, carries a
      ``fact_type`` (unless fact typing is off for the whole run);
    * novelty-gate rejects carry a ``shadow_id`` when the shadow store is
      on (``expect_shadow=True``; inferred from the log when ``None``: if
      any reject has one, all must);
    * ``tier`` events have a valid action, ``expire`` carries a
      ``shadow_id``, and every promoted or expired memory was admitted
      with ``tier="probation"`` and changed tier only once.

    A log written before Subtask 12 (no write event has a ``fact_type``
    key) passes vacuously.
    """
    writes = [e for e in events if e.get("event") == "write"]
    tiers = [e for e in events if e.get("event") == "tier"]
    if not any("fact_type" in e for e in writes):
        if tiers or expect_shadow:
            return False, "tier events / shadow expected but no write " \
                          "event carries write-tier fields"
        return True, "pre-write-tiers log (no fact_type on write events)"

    bad: List[str] = []
    # Writes that went through the tier code: stored, or gate-rejected.
    def _gate_reject(e):
        return e.get("decision") == "reject" and e.get("max_sim") is not None
    tiered = [e for e in writes
              if e.get("decision") == "admit" or _gate_reject(e)]
    typed = [e for e in tiered
             if isinstance(e.get("fact_type"), str) and e.get("fact_type")]
    if typed and len(typed) != len(tiered):
        bad.append(f"{len(tiered) - len(typed)} of {len(tiered)} writes "
                   "have no fact_type")
    for e in tiered:
        if e.get("decision") == "admit" and e.get("tier") not in (
                "active", "probation"):
            bad.append(f"trial {e.get('trial_id')!r} mem "
                       f"{e.get('memory_id')!r}: admit with tier="
                       f"{e.get('tier')!r}")

    # Updates / no-ops (Subtask 13): each names a memory this user was
    # admitted earlier in the log, and says what changed.
    admitted_so_far = set()
    for e in writes:
        key = (e.get("user_id"), e.get("memory_id"))
        if e.get("decision") == "admit":
            admitted_so_far.add(key)
        elif e.get("decision") in _UPDATE_DECISIONS:
            where = (f"trial {e.get('trial_id')!r} "
                     f"{e.get('decision')} of {e.get('memory_id')!r}")
            if not e.get("memory_id") or key not in admitted_so_far:
                bad.append(f"{where}: not admitted earlier in this log")
            if not isinstance(e.get("fact_type"), str):
                bad.append(f"{where}: no fact_type")
            if e.get("decision") == "noop" and e.get("fields_changed"):
                bad.append(f"{where}: noop with fields_changed="
                           f"{e.get('fields_changed')!r}")

    rejects = [e for e in writes if _gate_reject(e)]
    with_shadow = [e for e in rejects if e.get("shadow_id")]
    shadow_on = expect_shadow if expect_shadow is not None else bool(
        with_shadow)
    if shadow_on and len(with_shadow) != len(rejects):
        bad.append(f"{len(rejects) - len(with_shadow)} of {len(rejects)} "
                   "novelty rejects have no shadow_id")
    if expect_shadow is False and with_shadow:
        bad.append(f"{len(with_shadow)} rejects carry a shadow_id but the "
                   "shadow store is off")

    probation_ids = {e.get("memory_id") for e in writes
                     if e.get("decision") == "admit"
                     and e.get("tier") == "probation"}
    seen: Dict[Any, str] = {}
    for t in tiers:
        action, mid = t.get("action"), t.get("memory_id")
        if action not in _VALID_TIER_ACTIONS:
            bad.append(f"tier event has invalid action {action!r}")
            continue
        if mid not in probation_ids:
            bad.append(f"tier {action} for {mid!r}, which was not "
                       "admitted as probation in this log")
        if action == "expire" and not t.get("shadow_id"):
            bad.append(f"tier expire for {mid!r} has no shadow_id")
        if mid in seen:
            bad.append(f"memory {mid!r} has two tier events "
                       f"({seen[mid]}, {action})")
        seen[mid] = action
    if bad:
        return False, "; ".join(bad[:5]) + (
            f" (+{len(bad) - 5} more)" if len(bad) > 5 else "")
    n_promote = sum(1 for a in seen.values() if a == "promote")
    n_expire = sum(1 for a in seen.values() if a == "expire")
    return True, (
        f"{len(typed)}/{len(tiered)} writes typed; "
        f"{len(with_shadow)}/{len(rejects)} novelty rejects shadowed; "
        f"probation {len(probation_ids)} (promoted {n_promote}, expired "
        f"{n_expire}, pending {len(probation_ids) - n_promote - n_expire})"
    )


# Ordered registry of (name, fn). Extend by appending.
_CHECKS: List[tuple] = [
    ("required_events", _check_required_events),
    ("write_gate_signal", _check_write_gate_signal),
    ("redundancy_detail", _check_redundancy_detail),
    ("retrieval_threshold", _check_retrieval_threshold),
    ("extraction_tokens", _check_extraction_tokens),
    ("response_tokens", _check_response_tokens),
    ("reward_range", _check_reward_range),
    ("store_count_monotonic", _check_store_count_monotonic),
    ("miss_events", _check_miss_events),
    ("write_tiers", _check_write_tiers),
]


# --------------------------------------------------------------------------
def check_fast_loop(events: List[Dict[str, Any]], sidecar_path: str,
                    namespace: Optional[str] = None,
                    config=None) -> "tuple[bool, str]":
    """The ``fast_loop`` invariant (Subtask 14): trial rows exist for
    every rewarded trial and the sidecar equals a replay of the log."""
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if root not in sys.path:
        sys.path.insert(0, root)
    from aios.memory.learner.fast_loop import FastLoopConfig, replay_events
    from aios.memory.learner.store import LearnerStore

    if not os.path.exists(sidecar_path):
        return False, f"no sidecar at {sidecar_path}"
    runs = sorted({e.get("run_id") for e in events if e.get("run_id")})
    rewarded = {(e.get("run_id"), _norm_trial(e.get("trial_id")))
                for e in events
                if e.get("event") == "reward" and e.get("trial_id")
                is not None}
    cfg = config or FastLoopConfig()
    online = LearnerStore(sidecar_path, namespace=namespace or "default")
    try:
        rows = {(t["run_id"], t["trial_id"])
                for r in runs
                for t in online.list_trial_stats(run_id=r)}
        missing = sorted(rewarded - rows)
        sidecar_runs = sorted({t["run_id"]
                               for t in online.list_trial_stats()})
        only_this = sidecar_runs == runs
        offline = LearnerStore(":memory:", namespace=namespace or "default")
        replay_events(events, offline, config=cfg)
        if only_this:
            a = online.fast_loop_snapshot()
            b = offline.fast_loop_snapshot()
            scope = "full snapshot"
        else:
            a = {"trials": [t for r in runs
                            for t in online.list_trial_stats(run_id=r)]}
            b = {"trials": [t for r in runs
                            for t in offline.list_trial_stats(run_id=r)]}
            scope = (f"trial rows only (sidecar holds {len(sidecar_runs)} "
                     "runs)")
        diff = [k for k in sorted(set(a) | set(b))
                if json.dumps(a.get(k), sort_keys=True)
                != json.dumps(b.get(k), sort_keys=True)]
    finally:
        online.close()
    problems = []
    if missing:
        problems.append(f"{len(missing)} rewarded trial(s) without a "
                        f"trial_stats row, e.g. {missing[:3]}")
    if diff:
        problems.append(f"online != replay ({scope}) in: "
                        f"{', '.join(diff)}")
    if problems:
        return False, "; ".join(problems)
    return True, (f"{len(rewarded)} rewarded trial(s) all have trial "
                  f"rows; online == replay ({scope})")


# Public API
# --------------------------------------------------------------------------
def check_events(
    events: List[Dict[str, Any]], mode: str, log_path: str = "<events>",
    expect_shadow: Optional[bool] = None,
    fast_loop_sidecar: Optional[str] = None,
) -> CheckReport:
    """Run every invariant check over ``events`` for ``mode``.

    ``expect_shadow`` tells the ``write_tiers`` check whether the shadow
    store was on for the run (``None`` = infer from the log).
    ``fast_loop_sidecar`` (the run's learner sidecar, fast loop on) adds
    the ``fast_loop`` check.

    Returns a :class:`CheckReport`; ``report.ok`` is True iff all pass.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}; got {mode!r}")
    report = CheckReport(log_path=log_path, mode=mode)
    for name, fn in _CHECKS:
        try:
            if fn is _check_write_tiers:
                passed, detail = fn(events, mode, expect_shadow)
            else:
                passed, detail = fn(events, mode)
        except Exception as exc:  # a check crash is a failure, not an abort
            passed, detail = False, f"check raised: {type(exc).__name__}: {exc}"
        report.add(name, passed, detail)
    if fast_loop_sidecar is not None:
        try:
            passed, detail = check_fast_loop(events, fast_loop_sidecar)
        except Exception as exc:
            passed, detail = False, (
                f"check raised: {type(exc).__name__}: {exc}")
        report.add("fast_loop", passed, detail)
    return report


def check_log(log_path: str, mode: str,
              expect_shadow: Optional[bool] = None,
              fast_loop_sidecar: Optional[str] = None) -> CheckReport:
    """Load ``log_path`` and run :func:`check_events`."""
    events = load_events(log_path)
    return check_events(events, mode, log_path=log_path,
                        expect_shadow=expect_shadow,
                        fast_loop_sidecar=fast_loop_sidecar)


def format_report(report: CheckReport) -> str:
    lines = [f"Episode-log checks: {report.log_path} (mode={report.mode})"]
    for r in report.results:
        mark = "PASS" if r.passed else "FAIL"
        lines.append(f"  [{mark}] {r.name}: {r.detail}")
    lines.append(f"  => {'ALL PASS' if report.ok else 'FAILED'}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check an episode log's invariants.")
    ap.add_argument("log", help="path to logs/episodes/<run_id>.jsonl")
    ap.add_argument("--mode", required=True, choices=MODES,
                    help="gate mode the log was produced under")
    ap.add_argument("--shadow", choices=("on", "off"), default=None,
                    help="whether the shadow store was on for the run "
                         "(default: infer from the log)")
    ap.add_argument("--fast-loop-sidecar", default=None,
                    help="the run's learner sidecar (fast loop on): adds "
                         "the fast_loop check")
    args = ap.parse_args(argv)

    report = check_log(
        args.log, args.mode,
        expect_shadow=None if args.shadow is None else args.shadow == "on",
        fast_loop_sidecar=args.fast_loop_sidecar)
    print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
