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
