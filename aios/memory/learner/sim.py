"""Synthetic episode-event streams with known ground truth (Subtask 14).

Generates the episode events a kernel run would log (write, retrieval,
injection, response, usage, reward, miss, store_count), in the same
shapes and order as ``logs/episodes/*.jsonl``, from a model whose truth
is known, so the fast loop and the estimators (and, later, the batch
loop and learner of Subtasks 16-19) can be tested against it.

The model, per user:

* memories of each type, each with a true usefulness ``p_i``
  (``Beta(usefulness_a, usefulness_b)``) and a base similarity to the
  user's queries; each trial a memory's query similarity is the base
  plus Gaussian noise. A memory is truly useful in a trial with
  probability ``p_i * shape(s)``: ``shape`` is constant 1, or a step
  (``step_low`` below ``step_at``, ``step_high`` above), so true
  usefulness rises with similarity;
* fixed-threshold gates: similarity (keep iff ``s >= T``), redundancy
  (drop a lower-ranked kept memory whose drawn pairwise similarity to a
  kept one exceeds ``T``), novelty (admit a conversation write iff its
  drawn ``max_sim < T``) and an injection cap;
* a usage labeler that calls a truly-used injected memory "used" with
  probability ``1 - FNR`` and an unused one with probability ``FPR``,
  per memory type;
* a missing-fact judge: a truly-useful memory that was not injected is
  reported missing with probability ``1 - miss_flip``; a non-useful one
  with probability ``false_relevance``; plus ``style_noise`` extra
  ``profile_style`` misses per trial (a separate random stream, so the
  rest of the run is identical with and without it);
* change points: ``(memory_index, trial, new_p)`` sets ``p_i`` of the
  ``memory_index``-th initial memory of every user from ``trial`` on.

Everything is deterministic under ``seed``.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Fact category used for each memory type's misses.
_TYPE_CATEGORIES = {
    "profile": ("profile_tool", "profile_language", "profile_name"),
    "task_context": ("task_project", "task_blocker", "task_next_step"),
    "conversation": ("task_next_step", "task_experiment"),
}


def _default_noise() -> Dict[str, Tuple[float, float]]:
    from aios.memory.learner.fast_loop import DEFAULT_LABELER_NOISE

    return {mt: (r["fpr"], r["fnr"])
            for mt, r in DEFAULT_LABELER_NOISE.items() if mt != "default"}


@dataclass
class SimConfig:
    seed: int = 0
    run_id: str = "sim"
    llm_core: str = "sim-model"
    n_users: int = 4
    n_trials: int = 50
    # Initial memories per user, by type (written at trial 0).
    initial: Dict[str, int] = field(default_factory=lambda: {
        "profile": 1, "task_context": 1, "conversation": 2})
    # One conversation write candidate per trial (after the response).
    conversation_writes: bool = True
    usefulness_a: float = 1.0
    usefulness_b: float = 1.0
    base_sim_range: Tuple[float, float] = (0.35, 0.75)
    sim_noise: float = 0.08
    shape: str = "constant"      # "constant" | "step"
    step_at: float = 0.55
    step_low: float = 0.1
    step_high: float = 0.9
    # Gates (None = gate off).
    similarity_threshold: Optional[float] = None
    novelty_threshold: Optional[float] = None
    redundancy_threshold: Optional[float] = None
    max_inject: int = 5
    novelty_max_sim_range: Tuple[float, float] = (0.5, 1.0)
    # Labeler noise per memory type: (fpr, fnr). Defaults to the rates
    # the estimators assume (fast_loop.DEFAULT_LABELER_NOISE).
    labeler_noise: Dict[str, Tuple[float, float]] = field(
        default_factory=lambda: _default_noise())
    # Miss judge.
    missing_facts: bool = True
    miss_flip: float = 0.25
    false_relevance: float = 0.2
    style_noise: float = 0.0
    # (memory_index, trial, new_p).
    change_points: Sequence[Tuple[int, int, float]] = ()


@dataclass
class SimMemory:
    memory_id: str
    user_id: str
    memory_type: str
    p: float
    base_sim: float
    admitted: bool = True
    shadow_id: Optional[str] = None
    max_sim: Optional[float] = None
    p_history: List[Tuple[int, float]] = field(default_factory=list)
    injected: int = 0
    true_used: int = 0
    labeled_used: int = 0


@dataclass
class SimResult:
    events: List[Dict[str, Any]]
    memories: Dict[str, SimMemory]
    config: SimConfig

    def shape(self, s: float) -> float:
        return _shape(self.config, s)


def _shape(cfg: SimConfig, s: float) -> float:
    if cfg.shape == "step":
        return cfg.step_high if s >= cfg.step_at else cfg.step_low
    return 1.0


def _clip01(x: float) -> float:
    return min(1.0, max(0.0, x))


def simulate(cfg: SimConfig) -> SimResult:
    """Generate the event stream (users in sequence, like the harness)."""
    rng = random.Random(cfg.seed)
    style_rng = random.Random(cfg.seed * 7919 + 17)
    events: List[Dict[str, Any]] = []
    memories: Dict[str, SimMemory] = {}
    ts = [1_000_000.0]

    def emit(event: str, user_id: str, trial: int, **fields):
        ts[0] += 0.01
        rec = {"event": event, "ts": round(ts[0], 2),
               "run_id": cfg.run_id, "trial_id": str(trial),
               "user_id": user_id, "llm_core": cfg.llm_core}
        rec.update(fields)
        events.append(rec)

    trial_counter = 0
    for u in range(cfg.n_users):
        user_id = f"{cfg.run_id}_user{u}"
        stored: List[SimMemory] = []
        shadows: List[SimMemory] = []
        initial: List[SimMemory] = []
        n_conv = 0
        for t in range(cfg.n_trials):
            trial = trial_counter
            trial_counter += 1
            # change points
            for idx, at, new_p in cfg.change_points:
                if t == at and idx < len(initial):
                    m = initial[idx]
                    m.p = new_p
                    m.p_history.append((trial, new_p))
            # ---- writes before the query (initial memories) ----
            if t == 0:
                k = 0
                for mt, count in cfg.initial.items():
                    for _ in range(count):
                        m = SimMemory(
                            memory_id=f"{user_id}-{mt}-{k}",
                            user_id=user_id, memory_type=mt,
                            p=rng.betavariate(cfg.usefulness_a,
                                              cfg.usefulness_b),
                            base_sim=rng.uniform(*cfg.base_sim_range),
                        )
                        m.p_history.append((trial, m.p))
                        k += 1
                        memories[m.memory_id] = m
                        stored.append(m)
                        initial.append(m)
                        emit("write", user_id, trial, memory_type=mt,
                             gate="novelty",
                             threshold=cfg.novelty_threshold,
                             max_sim=(0.0 if cfg.novelty_threshold
                                      is not None else None),
                             decision="admit", memory_id=m.memory_id,
                             content_tokens=20, extraction_tokens=None,
                             memory_text=f"text of {m.memory_id}",
                             fact_type=f"{mt}:new" if mt != "conversation"
                             else "conversation",
                             fields_changed=[], nearest_memory_id=None,
                             shadow_id=None, tier="active")
            elif cfg.initial.get("task_context"):
                tc = next((m for m in stored
                           if m.memory_type == "task_context"), None)
                if tc is not None:
                    emit("write", user_id, trial,
                         memory_type="task_context", gate=None,
                         threshold=None, max_sim=None, decision="update",
                         memory_id=tc.memory_id, content_tokens=20,
                         extraction_tokens=None,
                         memory_text=f"text of {tc.memory_id} t{t}",
                         fact_type="task_context:multi",
                         fields_changed=["next_steps"],
                         nearest_memory_id=tc.memory_id, shadow_id=None,
                         tier=None)
            # ---- retrieval ----
            sims = {m.memory_id: _clip01(rng.gauss(m.base_sim,
                                                   cfg.sim_noise))
                    for m in stored}
            # every memory (stored or shadow) gets a usefulness draw
            useful: Dict[str, bool] = {}
            for m in stored + shadows:
                s = sims.get(m.memory_id)
                if s is None:
                    s = _clip01(rng.gauss(m.base_sim, cfg.sim_noise))
                useful[m.memory_id] = rng.random() < m.p * _shape(cfg, s)
            kept = [m for m in stored
                    if cfg.similarity_threshold is None
                    or sims[m.memory_id] >= cfg.similarity_threshold]
            emit("retrieval", user_id, trial, query_tokens=12,
                 candidates=[{"id": m.memory_id,
                              "score": sims[m.memory_id],
                              "raw_cosine": None,
                              "text": f"text of {m.memory_id}"}
                             for m in stored],
                 kept_ids=[m.memory_id for m in kept], threshold=None)
            # ---- injection (redundancy, then the cap) ----
            ranked = sorted(kept, key=lambda m: -sims[m.memory_id])
            survivors: List[SimMemory] = []
            drops = []
            for m in ranked:
                if cfg.redundancy_threshold is not None and survivors:
                    other = survivors[rng.randrange(len(survivors))]
                    pair = rng.uniform(0.1, 0.95)
                    if pair > cfg.redundancy_threshold:
                        drops.append({"dropped_id": m.memory_id,
                                      "kept_id": other.memory_id,
                                      "similarity": pair})
                        continue
                survivors.append(m)
            injected = survivors[: cfg.max_inject]
            emit("injection", user_id, trial,
                 injected=[{"id": m.memory_id,
                            "text": f"text of {m.memory_id}"}
                           for m in injected],
                 redundancy_drops=(drops if cfg.redundancy_threshold
                                   is not None else None),
                 redundancy_pairwise=None,
                 memory_block_text="block",
                 memory_block_tokens=10 * len(injected))
            emit("response", user_id, trial, response_text="answer",
                 model=cfg.llm_core, provider_prompt_tokens=100,
                 provider_completion_tokens=50)
            # ---- conversation write (after the response) ----
            if cfg.conversation_writes:
                conv = SimMemory(
                    memory_id=f"{user_id}-conv-{n_conv}", user_id=user_id,
                    memory_type="conversation",
                    p=rng.betavariate(cfg.usefulness_a, cfg.usefulness_b),
                    base_sim=rng.uniform(*cfg.base_sim_range))
                n_conv += 1
                conv.p_history.append((trial, conv.p))
                max_sim = None
                admit = True
                if cfg.novelty_threshold is not None:
                    max_sim = rng.uniform(*cfg.novelty_max_sim_range)
                    admit = max_sim < cfg.novelty_threshold
                conv.max_sim = max_sim
                if admit:
                    memories[conv.memory_id] = conv
                    stored.append(conv)
                else:
                    conv.admitted = False
                    conv.shadow_id = f"sh-{conv.memory_id}"
                    memories[conv.memory_id] = conv
                    shadows.append(conv)
                emit("write", user_id, trial, memory_type="conversation",
                     gate="novelty", threshold=cfg.novelty_threshold,
                     max_sim=max_sim,
                     decision="admit" if admit else "reject",
                     memory_id=conv.memory_id if admit else None,
                     content_tokens=30, extraction_tokens=None,
                     memory_text=f"text of {conv.memory_id}",
                     fact_type="conversation", fields_changed=[],
                     nearest_memory_id=None,
                     shadow_id=None if admit else conv.shadow_id,
                     tier="active" if admit else None)
            # ---- usage labels ----
            labels = []
            for m in injected:
                truly = useful[m.memory_id]
                fpr, fnr = cfg.labeler_noise.get(m.memory_type, (0.0, 0.0))
                said = (rng.random() >= fnr) if truly else (
                    rng.random() < fpr)
                m.injected += 1
                m.true_used += int(truly)
                m.labeled_used += int(said)
                labels.append({"memory_id": m.memory_id,
                               "semantic": 0.0, "lexical": 0.0,
                               "used": bool(said)})
            if labels:
                emit("usage", user_id, trial, labels=labels,
                     semantic_threshold=0.7, lexical_threshold=0.35,
                     labeler_version="sim")
            # ---- misses ----
            misses = []
            if cfg.missing_facts:
                inj_ids = {m.memory_id for m in injected}
                kept_ids = {m.memory_id for m in kept}
                drop_ids = {d["dropped_id"] for d in drops}
                for m in stored + shadows:
                    # Skip the injected ones and this trial's own write
                    # (made after the query, so it has no draw).
                    if m.memory_id in inj_ids or m.memory_id not in useful:
                        continue
                    p_report = ((1.0 - cfg.miss_flip) if useful[m.memory_id]
                                else cfg.false_relevance)
                    if rng.random() >= p_report:
                        continue
                    if not m.admitted:
                        attribution, matched = (
                            "write_gate", "shadow:" + m.shadow_id)
                    elif m.memory_id not in kept_ids:
                        attribution, matched = "retrieval_gate", m.memory_id
                    elif m.memory_id in drop_ids:
                        attribution, matched = "injection_gate", m.memory_id
                    else:
                        attribution, matched = "injection_gate", m.memory_id
                    cats = _TYPE_CATEGORIES.get(m.memory_type,
                                                ("task_project",))
                    misses.append({
                        "fact_id": f"f-{trial}-{len(misses)}",
                        "text": f"fact of {m.memory_id}",
                        "category": cats[rng.randrange(len(cats))],
                        "value": m.memory_id,
                        "attribution": attribution, "matched": matched,
                    })
                if cfg.style_noise > 0:
                    n_style = _poisson(style_rng, cfg.style_noise)
                    for _ in range(n_style):
                        if not stored:
                            break
                        m = stored[style_rng.randrange(len(stored))]
                        attr = ("retrieval_gate"
                                if m.memory_id not in kept_ids
                                else "injected_unused"
                                if m.memory_id in inj_ids
                                else "injection_gate")
                        misses.append({
                            "fact_id": f"f-{trial}-style-{len(misses)}",
                            "text": "The user prefers a terse style.",
                            "category": "profile_style",
                            "value": "terse", "attribution": attr,
                            "matched": m.memory_id,
                        })
            used_count = sum(1 for lab in labels if lab["used"])
            emit("reward", user_id, trial,
                 reward_value=float(min(5, 2 + used_count)),
                 judge_scores={"profile_usage_score": 3},
                 missing_facts=[{"fact_id": x["fact_id"],
                                 "text": x["text"],
                                 "category": x["category"],
                                 "value": x["value"]} for x in misses])
            for x in misses:
                emit("miss", user_id, trial, fact_id=x["fact_id"],
                     fact_text=x["text"], fact_category=x["category"],
                     attribution=x["attribution"],
                     matched_memory_id=x["matched"], match_score=0.9,
                     match_rule="value", fact_value=x["value"])
            emit("store_count", user_id, trial, stored_count=len(stored))
    return SimResult(events=events, memories=memories, config=cfg)


def _poisson(rng: random.Random, lam: float) -> int:
    # Knuth; lam is small here.
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def shuffle_late(events: List[Dict[str, Any]], seed: int = 0,
                 types: Sequence[str] = ("usage",),
                 max_shift: int = 25) -> List[Dict[str, Any]]:
    """Move each event of ``types`` up to ``max_shift`` positions later
    (some past their trial's reward), keeping everything else in order.
    Models out-of-order arrival on the online path."""
    rng = random.Random(seed)
    out = [e for e in events if e["event"] not in types]
    moved = [(i, e) for i, e in enumerate(events) if e["event"] in types]
    # Insert from the back so earlier insert positions stay valid.
    positions = []
    for i, e in moved:
        base = sum(1 for j in range(i) if events[j]["event"] not in types)
        positions.append((min(len(out), base + rng.randint(0, max_shift)),
                          i, e))
    for pos, _, e in sorted(positions, key=lambda x: (x[0], x[1]),
                            reverse=True):
        out.insert(pos, e)
    return out


# ===========================================================================
# Closed-loop simulator (Subtask 16)
# ===========================================================================
# Drives the REAL learner policy, fast loop and batch loop: each trial's
# gate decisions come from the learner's current settings, its events go
# through a synchronous fast-loop subscriber (whose trial hook runs the
# batch loop), and the batch loop's changes shape the next trials. The
# truth is planted per memory type:
#
# * a memory of type ``mt`` is truly useful in a trial with probability
#   ``p_high[mt]`` when its query similarity is >= ``step_at[mt]``, else
#   ``p_low[mt]`` (so the best similarity threshold for ``mt`` is
#   ``step_at[mt]`` when ``p_low`` is ~0, and 0.0 when it is not);
# * a conversation write whose ``max_sim`` is >= ``dup_at`` is a
#   duplicate (never useful), so the best novelty threshold for
#   conversation is ``dup_at``;
# * the judge's reward is ``base + gain * min(cap, useful injected)``
#   plus Gaussian noise (``reward_sd``), clipped to [1, 5]: quality
#   depends on which useful memories were injected;
# * an injected memory costs ``tokens[mt]`` tokens;
# * the usage labeler and the missing-fact judge are noisy as in
#   :func:`simulate`.
#
# ``harm`` (gate, memory_type, value, from_trial) forces a value on the
# proposer's output from a trial on (a deliberately harmful proposer is
# passed as ``proposer`` instead). ``change_points`` are
# ``(trial, memory_type, new_step_at)``.

@dataclass
class ClosedLoopConfig:
    seed: int = 0
    run_id: str = "cl"
    llm_core: str = "sim-model"
    n_users: int = 6
    n_rounds: int = 80             # trials per user (users round-robin)
    step_at: Dict[str, float] = field(default_factory=lambda: {
        "profile": 0.0, "task_context": 0.0, "conversation": 0.5})
    p_high: Dict[str, float] = field(default_factory=lambda: {
        "profile": 0.9, "task_context": 0.8, "conversation": 0.5})
    p_low: Dict[str, float] = field(default_factory=lambda: {
        "profile": 0.9, "task_context": 0.8, "conversation": 0.0})
    base_sim_range: Dict[str, Tuple[float, float]] = field(
        default_factory=lambda: {"profile": (0.3, 0.6),
                                 "task_context": (0.3, 0.6),
                                 "conversation": (0.15, 0.85)})
    sim_noise: float = 0.04
    conv_max_sim_range: Tuple[float, float] = (0.55, 1.0)
    dup_at: float = 0.9
    # One conversation write per trial (False: profile + task only, a
    # fast stationary loop for guardrail tests).
    conversation_writes: bool = True
    # Stored conversation memories per user (the oldest leaves the
    # candidate set beyond this; keeps a long run fast).
    max_conversation: int = 25
    # Session order: False runs the users round-robin (every user
    # accumulates memories in parallel, so rewards drift with the trial
    # index); True runs each user's n_rounds interactions in a row and
    # then the next user, as the harness does with a dataset (memory
    # accumulates within a session and starts fresh with each user).
    user_major: bool = False
    max_inject: int = 8
    tokens: Dict[str, int] = field(default_factory=lambda: {
        "profile": 60, "task_context": 80, "conversation": 120})
    base: float = 3.0
    gain: float = 0.5
    cap: int = 4
    # Token budget of the injected block (None: no budget). Injection
    # keeps the ranked kept memories (most similar first, after
    # max_inject) and drops from the tail until the block fits, as the
    # injector's max_memory_tokens does: numerous similar memories can
    # displace less similar, more valuable ones.
    token_budget: Optional[int] = None
    # Reward per useful injected memory by type (None: ``gain`` for
    # every type, counting at most ``cap`` memories). With it the reward
    # is base + the sum over useful injected memories, capped at 5.
    gain_by_type: Optional[Dict[str, float]] = None
    reward_sd: float = 0.45
    labeler_noise: Dict[str, Tuple[float, float]] = field(
        default_factory=lambda: _default_noise())
    miss_flip: float = 0.25
    false_relevance: float = 0.03
    change_points: Sequence[Tuple[int, str, float]] = ()


@dataclass
class ClosedLoopResult:
    events: List[Dict[str, Any]]
    store: Any
    # (core_clock, settings) after every batch; ``accepted_trajectory``
    # only after batches that leave no change pending.
    settings_trajectory: List[Tuple[int, Dict[str, float]]]
    accepted_trajectory: List[Tuple[int, Dict[str, float]]]
    rewards: List[float]
    tokens: List[int]
    explore_trials: int
    trials: int
    config: ClosedLoopConfig


def _sized_text(memory_id: str, tokens: int) -> str:
    """Injected text whose fixed-tokenizer length is about ``tokens``
    (the fast loop measures injected tokens from the text)."""
    return f"text of {memory_id} " + " ".join(["note"] * max(0, tokens - 6))


def run_closed_loop(cfg: ClosedLoopConfig, batch_config, static_config,
                    fast_config=None, proposer=None,
                    store=None) -> ClosedLoopResult:
    """Run the closed loop; returns the event stream, the store and the
    settings after every batch."""
    from aios.memory.gating.learner_policy import LearnerPolicy
    from aios.memory.gating.types import (
        GATE_NOVELTY, GATE_REDUNDANCY, GATE_SIMILARITY, GateContext,
    )
    from aios.memory.learner.batch_loop import BatchLoop
    from aios.memory.learner.fast_loop import (
        FastLoopConfig, FastLoopSubscriber,
    )
    from aios.memory.learner.store import LearnerStore

    fcfg = fast_config or FastLoopConfig(enabled=True)
    store = store or LearnerStore(":memory:")
    rng = random.Random(cfg.seed)
    events: List[Dict[str, Any]] = []
    ts = [2_000_000.0]
    sub = FastLoopSubscriber(store, fcfg, asynchronous=False)
    policy = LearnerPolicy(static_config, batch_config, fcfg.bin_width)
    trajectory: List[Tuple[int, Dict[str, float]]] = []
    accepted: List[Tuple[int, Dict[str, float]]] = []

    def push(rec: Dict[str, Any]) -> None:
        ts[0] += 0.01
        rec["ts"] = round(ts[0], 2)
        events.append(rec)
        sub.process(rec)

    def emit_explore(**fields):
        push(dict(fields, event="explore"))

    def emit_batch(**fields):
        trajectory.append((fields["core_clock"], dict(fields["settings"])))
        if fields.get("pending") is None:
            accepted.append((fields["core_clock"],
                             dict(fields["settings"])))
        push(dict(fields, event="batch"))

    policy._emit_explore = emit_explore
    loop = BatchLoop(store, batch_config, fcfg, policy.settings,
                     proposer=proposer, emit=emit_batch)
    sub.trial_hooks.append(loop.on_trial_applied)

    core = cfg.llm_core
    step_at = dict(cfg.step_at)
    users = [f"{cfg.run_id}_u{u}" for u in range(cfg.n_users)]
    stored: Dict[str, List[Dict[str, Any]]] = {u: [] for u in users}
    shadows: Dict[str, List[Dict[str, Any]]] = {u: [] for u in users}
    n_mem = [0]
    rewards: List[float] = []
    tokens_out: List[int] = []
    explore_n = 0
    trial_no = 0

    def base_event(event, u, tid):
        return {"event": event, "run_id": cfg.run_id, "trial_id": tid,
                "user_id": u, "llm_core": core}

    def new_memory(u, mt, max_sim=None):
        n_mem[0] += 1
        lo, hi = cfg.base_sim_range[mt]
        return {"id": f"{u}-{mt}-{n_mem[0]}", "type": mt,
                "base": rng.uniform(lo, hi), "max_sim": max_sim,
                "dup": max_sim is not None and max_sim >= cfg.dup_at}

    def write(u, tid, m, decision, threshold, shadow_id=None):
        push(dict(base_event("write", u, tid), memory_type=m["type"],
                  gate="novelty", threshold=threshold,
                  max_sim=m["max_sim"] if m["max_sim"] is not None
                  else 0.0, decision=decision,
                  memory_id=m["id"] if decision == "admit" else None,
                  content_tokens=20, extraction_tokens=None,
                  memory_text=f"text of {m['id']}",
                  fact_type=(m["type"] if m["type"] == "conversation"
                             else f"{m['type']}:new"),
                  fields_changed=[], nearest_memory_id=None,
                  shadow_id=shadow_id,
                  tier="active" if decision == "admit" else None))

    order = ([(r, u) for u in users for r in range(cfg.n_rounds)]
             if cfg.user_major else
             [(r, u) for r in range(cfg.n_rounds) for u in users])
    for r, u in order:
        if True:
            tid = str(trial_no)
            trial_no += 1
            for at, mt, new_step in cfg.change_points:
                if trial_no - 1 == at:
                    step_at[mt] = new_step
            if r == 0:
                for mt in ("profile", "task_context"):
                    m = new_memory(u, mt)
                    d = policy.decide(GateContext(
                        gate=GATE_NOVELTY, llm_core=core, task_type=mt,
                        memory_type=mt, user_id=u, trial_id=tid,
                        run_id=cfg.run_id, max_sim=0.0, has_type=False))
                    stored[u].append(m)
                    write(u, tid, m, "admit", d.threshold)
            # ---- retrieval through the similarity gate ----
            cands = list(stored[u])
            shadow_now = list(shadows[u])
            sims = {m["id"]: _clip01(rng.gauss(m["base"], cfg.sim_noise))
                    for m in cands}
            types = sorted({m["type"] for m in cands})
            sd = policy.decide(GateContext(
                gate=GATE_SIMILARITY, llm_core=core, task_type="",
                user_id=u, trial_id=tid, run_id=cfg.run_id,
                candidate_memory_types=types))
            by_type = sd.thresholds_by_type or {}
            kept = [m for m in cands
                    if sims[m["id"]] >= by_type.get(m["type"],
                                                    sd.threshold)]
            push(dict(base_event("retrieval", u, tid), query_tokens=12,
                      candidates=[{"id": m["id"], "score": sims[m["id"]],
                                   "raw_cosine": None,
                                   "text": f"text of {m['id']}",
                                   "memory_type": m["type"]}
                                  for m in cands],
                      kept_ids=[m["id"] for m in kept],
                      threshold=sd.threshold,
                      redundancy_threshold=None,
                      thresholds_by_type=sd.thresholds_by_type,
                      settings_version=sd.settings_version))
            policy.decide(GateContext(
                gate=GATE_REDUNDANCY, llm_core=core, user_id=u,
                trial_id=tid, run_id=cfg.run_id))
            ranked = sorted(kept, key=lambda m: -sims[m["id"]])
            injected = ranked[: cfg.max_inject]
            if cfg.token_budget is not None:
                while injected and sum(cfg.tokens[m["type"]]
                                       for m in injected) > cfg.token_budget:
                    injected = injected[:-1]
            block = sum(cfg.tokens[m["type"]] for m in injected)
            push(dict(base_event("injection", u, tid),
                      injected=[{"id": m["id"],
                                 "text": _sized_text(m["id"],
                                                     cfg.tokens[m["type"]])}
                                for m in injected],
                      redundancy_drops=[], redundancy_pairwise=[],
                      memory_block_text="block", memory_block_tokens=block))
            # ---- truth ----
            useful = {}
            for m in cands + shadow_now:
                s = sims.get(m["id"])
                if s is None:
                    s = _clip01(rng.gauss(m["base"], cfg.sim_noise))
                mt = m["type"]
                p = (cfg.p_high[mt] if s >= step_at[mt] else cfg.p_low[mt])
                if m["dup"]:
                    p = 0.0
                useful[m["id"]] = rng.random() < p
            push(dict(base_event("response", u, tid), response_text="a",
                      model=core, provider_prompt_tokens=100,
                      provider_completion_tokens=50))
            # ---- conversation write through the novelty gate ----
            if cfg.conversation_writes:
                conv = new_memory(
                    u, "conversation",
                    max_sim=rng.uniform(*cfg.conv_max_sim_range))
                nd = policy.decide(GateContext(
                    gate=GATE_NOVELTY, llm_core=core,
                    task_type="conversation", memory_type="conversation",
                    user_id=u, trial_id=tid, run_id=cfg.run_id,
                    max_sim=conv["max_sim"], has_type=True))
                if conv["max_sim"] < nd.threshold:
                    stored[u].append(conv)
                    convs = [m for m in stored[u]
                             if m["type"] == "conversation"]
                    if len(convs) > cfg.max_conversation:
                        stored[u].remove(convs[0])
                    write(u, tid, conv, "admit", nd.threshold)
                else:
                    conv["shadow"] = f"sh-{conv['id']}"
                    shadows[u].append(conv)
                    write(u, tid, conv, "reject", nd.threshold,
                          shadow_id=conv["shadow"])
            # ---- usage labels ----
            labels = []
            for m in injected:
                fpr, fnr = cfg.labeler_noise.get(m["type"], (0.0, 0.0))
                said = (rng.random() >= fnr) if useful[m["id"]] else (
                    rng.random() < fpr)
                labels.append({"memory_id": m["id"], "used": bool(said)})
            if labels:
                push(dict(base_event("usage", u, tid), labels=labels,
                          labeler_version="sim"))
            # ---- reward and misses ----
            n_useful = sum(1 for m in injected if useful[m["id"]])
            if cfg.gain_by_type is not None:
                value = sum(cfg.gain_by_type.get(m["type"], 0.0)
                            for m in injected if useful[m["id"]])
            else:
                value = cfg.gain * min(cfg.cap, n_useful)
            reward = cfg.base + value + rng.gauss(0.0, cfg.reward_sd)
            reward = round(min(5.0, max(1.0, reward)), 4)
            rewards.append(reward)
            tokens_out.append(block)
            inj_ids = {m["id"] for m in injected}
            kept_ids = {m["id"] for m in kept}
            misses = []
            for m in cands + shadow_now:
                if m["id"] in inj_ids:
                    continue
                # A duplicate's facts are its original's: never missing.
                p_rep = ((1.0 - cfg.miss_flip) if useful[m["id"]]
                         else 0.0 if m["dup"] else cfg.false_relevance)
                if rng.random() >= p_rep:
                    continue
                if m.get("shadow"):
                    attr, matched = "write_gate", "shadow:" + m["shadow"]
                elif m["id"] not in kept_ids:
                    attr, matched = "retrieval_gate", m["id"]
                else:
                    attr, matched = "injection_gate", m["id"]
                cats = _TYPE_CATEGORIES[m["type"]]
                misses.append((f"f-{tid}-{len(misses)}",
                               cats[rng.randrange(len(cats))], attr,
                               matched))
            push(dict(base_event("reward", u, tid), reward_value=reward,
                      judge_scores={}, missing_facts=[
                          {"fact_id": f, "text": f"fact {f}",
                           "category": c, "value": "v"}
                          for f, c, _, _ in misses]))
            for f, c, attr, matched in misses:
                push(dict(base_event("miss", u, tid), fact_id=f,
                          fact_text=f"fact {f}", fact_category=c,
                          attribution=attr, matched_memory_id=matched,
                          match_score=0.9, match_rule="value",
                          fact_value="v"))
            push(dict(base_event("store_count", u, tid),
                      stored_count=len(stored[u])))
            if sd.explore is not None:
                explore_n += 1
    sub.drain()
    return ClosedLoopResult(events=events, store=store,
                            settings_trajectory=trajectory,
                            accepted_trajectory=accepted,
                            rewards=rewards, tokens=tokens_out,
                            explore_trials=explore_n, trials=trial_no,
                            config=cfg)
