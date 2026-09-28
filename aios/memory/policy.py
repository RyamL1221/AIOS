"""
Adaptive threshold policy for AIOS memory operations.

This module provides ``PolicyManager`` — a standalone learning
component that decides the *thresholds* used by three memory-control
decisions using independent LinUCB contextual bandits:

- ``novelty_threshold``  — admission gate for ``add_memory``: how novel
  a candidate memory must be (vs. what's already stored) to be written.
- ``similarity_threshold`` — relevance gate for ``retrieve_memory``: the
  minimum similarity a retrieved memory must have to be injected.
- ``redundancy_threshold`` — de-duplication gate for ``retrieve_memory``:
  the pairwise-similarity above which two retrieved memories are
  considered redundant (and one is dropped).

Each decision is a *contextual bandit*: given a context (which LLM the
agent runs, and the task type), the bandit picks one discrete threshold
value (an "arm"), and later receives a scalar reward describing how well
that choice served the trial. Over many trials each bandit learns which
threshold works best for each context.

Design notes / decisions
-------------------------
* **LinUCB** (Li et al., 2010) is used because thresholds are chosen
  from a small discrete set and the reward signal is contextual and
  delayed (a judge scores the trial after the fact). LinUCB balances
  exploration/exploitation with a closed-form per-arm ridge regression
  and a UCB bonus, so no arm is starved at initialization.

* **Three independent bandits.** The decisions are semantically
  distinct and their rewards are attributed separately, so they do not
  share parameters. A single reusable ``LinUCBBandit`` class is
  instantiated three times.

* **Action spaces are cosine-similarity-scaled.** All three thresholds
  operate on the same underlying scale as the retriever's exposed
  ``similarity`` field (see ``aios/memory/retrievers.py``), i.e. a
  cosine-similarity-like value in roughly ``[0, 1]`` where higher means
  "more similar / less novel". We discretize each into 6 buckets over a
  sensible sub-range (documented per bandit below) rather than the full
  ``[0, 1]`` because the extreme ends are degenerate (a novelty
  threshold of 0 admits everything; 1 admits nothing).

* **Context vector.** Built deterministically from ``(llm_core,
  task_type)`` as the concatenation of two one-hot blocks plus a bias
  term. ``pipeline_stage`` is deliberately **not** encoded: each bandit
  is already stage-specific (novelty→add, similarity/redundancy→
  retrieve), so a stage feature would be constant within a given
  bandit and carry no information. Keeping it out lowers dimensionality
  and avoids a rank-deficient feature.

* **In-memory only (v1).** State lives for the lifetime of the
  ``PolicyManager`` instance. No checkpointing/persistence.

This module has *no* dependencies on ``MemoryManager``, the kernel
config, or the scheduler — it is importable and testable in isolation.
"""
from __future__ import annotations

import logging
import uuid
from typing import Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)


# Maximum score the trial judge can assign — the fixed upper bound of
# the RAW reward that arrives via report_reward.
#
# (a) Assumed reward range: 1--5, NOT 0--5. The judge's floor is 1, not
#     0. We still divide by the max (5.0) rather than min-max rescaling
#     off the floor; see the rationale at the normalization line in
#     PolicyManager.update.
# (b) Source: the GPT-5.4 judge rubric (paper §Evaluation). Each trial
#     is scored on three dimensions — Profile Usage, Task Usage, and
#     Integration — EACH on a 1--5 scale. The reward reported back is on
#     that same 1--5 scale, so its maximum is a flat 5.0 (a per-dimension
#     score, not a weighted composite of criteria).
# (c) What breaks if this drifts: this constant is the ONLY place the
#     judge's max is encoded. If the judge's scale changes (e.g. to
#     0--10 or 0--1) and this stays 5.0, the reward reaching the bandit
#     is silently mis-scaled relative to the LinUCB exploration bonus.
#     If the true max grows, normalized rewards shrink toward 0 and the
#     UCB bonus dominates forever — reintroducing the exact
#     "always picks arm 0 / never learns" bug this normalization was
#     added to fix, with NO error and NO test failure. So: if the judge
#     rubric's scale ever changes, update THIS one constant.
JUDGE_MAX_SCORE: float = 5.0


# ---------------------------------------------------------------------
# Context feature space
# ---------------------------------------------------------------------

# Known LLM cores, one-hot encoded. Unrecognized model strings fall into
# the trailing "other" slot so the feature vector is always fixed-length
# regardless of the exact model configured. Matching is done on a
# normalized (lowercased) family prefix so e.g. "qwen2.5:7b" and
# "qwen3:4b" both map to the "qwen" family.
KNOWN_LLM_FAMILIES: Tuple[str, ...] = ("qwen", "llama", "gpt")

# Known task types, one-hot encoded. "other" trailing slot as above.
KNOWN_TASK_TYPES: Tuple[str, ...] = ("profile", "task")

# Feature vector layout:
#   [ llm one-hot (len(KNOWN_LLM_FAMILIES) + 1) ]
#   [ task one-hot (len(KNOWN_TASK_TYPES) + 1)   ]
#   [ bias term (1)                              ]
CONTEXT_DIM: int = (
    (len(KNOWN_LLM_FAMILIES) + 1)
    + (len(KNOWN_TASK_TYPES) + 1)
    + 1
)


def _one_hot(value: str, categories: Tuple[str, ...]) -> List[float]:
    """One-hot encode *value* over *categories* with a trailing
    "other" slot.

    Matching is a case-insensitive substring test against each
    category (so ``"qwen2.5:7b"`` matches the ``"qwen"`` family). The
    first matching category wins; if none match, the trailing slot is
    set. Exactly one slot is ever hot.

    Args:
        value: The raw string to encode (may be ``None``/empty).
        categories: Ordered known categories.

    Returns:
        A list of ``len(categories) + 1`` floats with exactly one 1.0.
    """
    vec = [0.0] * (len(categories) + 1)
    normalized = (value or "").strip().lower()
    for i, cat in enumerate(categories):
        if cat in normalized:
            vec[i] = 1.0
            return vec
    vec[-1] = 1.0  # "other"
    return vec


def build_context_vector(llm_core: str, task_type: str) -> np.ndarray:
    """Build the fixed-length context feature vector.

    Deterministic: identical ``(llm_core, task_type)`` always yields
    an identical vector. ``pipeline_stage`` is intentionally excluded
    (see module docstring — each bandit is already stage-specific).

    Args:
        llm_core: The agent's LLM model string (e.g. "qwen2.5:7b").
        task_type: The task type (e.g. "profile" or "task").

    Returns:
        A 1-D ``np.ndarray`` of length ``CONTEXT_DIM``.
    """
    features: List[float] = []
    features.extend(_one_hot(llm_core, KNOWN_LLM_FAMILIES))
    features.extend(_one_hot(task_type, KNOWN_TASK_TYPES))
    features.append(1.0)  # bias
    return np.asarray(features, dtype=float)


# ---------------------------------------------------------------------
# LinUCB bandit
# ---------------------------------------------------------------------


class LinUCBBandit:
    """A single LinUCB contextual bandit over a discrete action set.

    Implements the disjoint-model LinUCB algorithm: each arm ``a`` keeps
    a ridge-regression estimate of ``E[reward | context]`` via a matrix
    ``A_a`` (``d x d``, initialized to identity) and a vector ``b_a``
    (``d``, initialized to zero). For a context ``x`` the arm's score is

        p_a = theta_a . x + alpha * sqrt(x . A_a^{-1} . x)

    where ``theta_a = A_a^{-1} b_a``. The first term is the expected
    reward; the second is the exploration (UCB) bonus. The arm with the
    highest score is selected. Because the exploration bonus is large
    while an arm's ``A_a`` is still near-identity, every arm is tried
    before the policy commits — no arm is starved at initialization.

    State is in-memory and lives for the object's lifetime.

    Attributes:
        actions: The discrete action values (threshold buckets).
        n_arms: Number of arms (== ``len(actions)``).
        d: Context dimensionality.
        alpha: Exploration parameter (higher = more exploration).
    """

    def __init__(
        self,
        actions: List[float],
        context_dim: int,
        alpha: float = 1.0,
    ):
        """Initialize the bandit.

        Args:
            actions: Discrete action values (each an "arm"). Must be
                non-empty.
            context_dim: Dimensionality ``d`` of the context vectors.
            alpha: Exploration parameter (must be >= 0). Defaults to 1.0.

        Raises:
            ValueError: If ``actions`` is empty, ``context_dim`` < 1,
                or ``alpha`` < 0.
        """
        if not actions:
            raise ValueError("actions must be a non-empty list")
        if context_dim < 1:
            raise ValueError("context_dim must be >= 1")
        if alpha < 0:
            raise ValueError("alpha must be >= 0")

        self.actions: List[float] = list(actions)
        self.n_arms: int = len(self.actions)
        self.d: int = context_dim
        self.alpha: float = float(alpha)

        # Per-arm ridge-regression state.
        self._A: List[np.ndarray] = [
            np.identity(self.d) for _ in range(self.n_arms)
        ]
        self._b: List[np.ndarray] = [
            np.zeros(self.d) for _ in range(self.n_arms)
        ]
        # Reward updates received, tracked PER ARM. Counts every
        # ``update`` call for the played arm regardless of the reward
        # value (a reward of 0.0 is still learning signal), so it is a
        # truer "has this arm been validated" signal than inspecting
        # ``_b`` (which a 0.0 reward leaves unchanged).
        #
        # Per-arm (not whole-bandit) is deliberate: a caller asking
        # "can I trust this arm's decision yet?" must key on the arm
        # that MADE the decision, because reward attribution is per-arm
        # (see MemoryManager._record_decision, which stores the selected
        # arm) and LinUCB's optimism means a never-rewarded arm can
        # still be *selected*. A whole-bandit counter would falsely
        # report "validated" for an untested arm the moment any sibling
        # arm was rewarded once. The whole-bandit total is still exposed
        # via the ``update_count`` property (sum over arms) for logging.
        self._arm_update_counts: List[int] = [
            0 for _ in range(self.n_arms)
        ]

    def _validate_context(self, context: np.ndarray) -> np.ndarray:
        """Coerce and validate a context vector to shape ``(d,)``."""
        x = np.asarray(context, dtype=float).reshape(-1)
        if x.shape[0] != self.d:
            raise ValueError(
                f"context has dim {x.shape[0]}, expected {self.d}"
            )
        return x

    def arm_scores(self, context: np.ndarray) -> np.ndarray:
        """Return the LinUCB score for every arm given *context*.

        The score is ``mean + alpha * bonus`` — the exploitation
        estimate plus the exploration (UCB) bonus. The selected arm is
        ``argmax`` of this vector. Note that early on, untried arms
        carry a large bonus (optimism), so a freshly-rewarded arm may
        still score below untried ones until they are explored — this
        is the intended LinUCB behavior. To inspect *learning*
        specifically, use ``arm_mean_estimates`` (the exploitation term
        alone).

        Args:
            context: Context vector of length ``d``.

        Returns:
            ``np.ndarray`` of length ``n_arms`` with each arm's score.
        """
        x = self._validate_context(context)
        scores = np.empty(self.n_arms)
        for a in range(self.n_arms):
            A_inv = np.linalg.inv(self._A[a])
            theta = A_inv @ self._b[a]
            mean = float(theta @ x)
            bonus = self.alpha * float(np.sqrt(x @ A_inv @ x))
            scores[a] = mean + bonus
        return scores

    def arm_mean_estimates(self, context: np.ndarray) -> np.ndarray:
        """Return the exploitation term (theta_a . x) for every arm.

        This is the learned expected-reward estimate without the
        exploration bonus, useful for verifying that reward actually
        moves an arm's estimate (learning) independent of UCB optimism.

        Args:
            context: Context vector of length ``d``.

        Returns:
            ``np.ndarray`` of length ``n_arms`` with each arm's mean.
        """
        x = self._validate_context(context)
        means = np.empty(self.n_arms)
        for a in range(self.n_arms):
            theta = np.linalg.inv(self._A[a]) @ self._b[a]
            means[a] = float(theta @ x)
        return means

    def select_arm(self, context: np.ndarray) -> Tuple[float, int]:
        """Select the best arm for *context*.

        Ties are broken by the lowest arm index (via ``argmax``), which
        is deterministic.

        Args:
            context: Context vector of length ``d``.

        Returns:
            Tuple ``(action_value, arm_index)``.
        """
        scores = self.arm_scores(context)
        arm_index = int(np.argmax(scores))
        return self.actions[arm_index], arm_index

    def update(
        self,
        arm_index: int,
        context: np.ndarray,
        reward: float,
    ) -> None:
        """Update the chosen arm with an observed reward.

        Applies the standard LinUCB rank-1 update:
        ``A_a += x x^T`` and ``b_a += reward * x``.

        Args:
            arm_index: Index of the arm that was played.
            context: The context the decision was made under.
            reward: Observed scalar reward.

        Raises:
            IndexError: If ``arm_index`` is out of range.
        """
        if not (0 <= arm_index < self.n_arms):
            raise IndexError(
                f"arm_index {arm_index} out of range "
                f"[0, {self.n_arms})"
            )
        x = self._validate_context(context)
        self._A[arm_index] += np.outer(x, x)
        self._b[arm_index] += float(reward) * x
        self._arm_update_counts[arm_index] += 1

    @property
    def update_count(self) -> int:
        """Total number of reward updates applied to this bandit
        (summed over all arms).

        Zero means the bandit is still at its optimistic init and has
        received no learning signal on any arm. NOTE: for the bootstrap
        fail-open, prefer ``arm_update_count(arm_index)`` — a nonzero
        whole-bandit total does not mean the *currently-selected* arm
        has been validated.
        """
        return sum(self._arm_update_counts)

    def arm_update_count(self, arm_index: int) -> int:
        """Number of reward updates applied to a specific arm.

        Zero means this arm has never received reward evidence, even if
        other arms of the same bandit have. This is the signal the
        bootstrap fail-open keys on: an unrewarded arm's total-wipeout
        rejection should not be trusted.

        Raises:
            IndexError: If ``arm_index`` is out of range.
        """
        if not (0 <= arm_index < self.n_arms):
            raise IndexError(
                f"arm_index {arm_index} out of range "
                f"[0, {self.n_arms})"
            )
        return self._arm_update_counts[arm_index]


# ---------------------------------------------------------------------
# Policy manager
# ---------------------------------------------------------------------


class PolicyManager:
    """Manages the three independent adaptive-threshold bandits.

    Instantiates one ``LinUCBBandit`` per memory-control decision and
    exposes a uniform ``select_threshold`` / ``update`` API keyed by
    bandit name. All state is in-memory for the manager's lifetime.

    Bandit names (use these exact strings):
        - ``"novelty_threshold"``
        - ``"similarity_threshold"``
        - ``"redundancy_threshold"``
    """

    # Discretized action spaces (threshold buckets). All are on the
    # cosine-similarity scale exposed by the retriever (higher == more
    # similar). Rationale per bandit:
    #
    # ALL THREE bandits were extended DOWNWARD toward near-zero below the
    # prior 0.50 floor while KEEPING their existing upper arms for
    # exploration completeness (Option A). similarity floors at 0.0
    # (11 arms); novelty and redundancy floor at 0.1 (10 arms each) to
    # avoid a degenerate 0.0 arm (see the per-gate note + the
    # ACTION_SPACES comment below). Motivation: a live trace of
    # the 900-trial accum run showed the adaptive similarity gate
    # dropping ALL retained rows on 96.6% of retrievals because
    # genuinely-relevant post-Fix-1 similarities run ~0.45–0.65 — BELOW
    # the old 0.50 floor — so no reachable arm could retain them (see
    # docs/FILTER_TO_HARNESS_DROP_TRACE.md). The added low arms give each
    # bandit a reachable "permissive" region. NOTE the per-gate direction
    # differs, so "low" means different things:
    #
    # novelty_threshold (ADD gate): admit iff max-similarity-to-existing
    #   < threshold. LOWER arm = admit FEWER (stricter). The new 0.0–0.4
    #   arms are the strict extreme (a 0.0 arm admits almost nothing);
    #   the upper 0.50–0.95 arms remain for the permissive/novel-friendly
    #   end. Tuned winners (gpt-4o 0.7, llama 0.6, qwen 0.6) still exact/
    #   near-exact arms.
    #
    # similarity_threshold (RETRIEVE relevance gate): keep iff query
    #   similarity >= threshold. LOWER arm = keep MORE. The new 0.0–0.4
    #   arms are the fix's target: they let the bandit retain the
    #   observed ~0.45–0.65 relevant rows that the 0.50 floor dropped.
    #   Upper arms (incl. tuned winners gpt-4o 0.8, llama 0.5, qwen 0.9)
    #   retained for exploration completeness so a context that wants a
    #   strict threshold can still choose one.
    #
    # redundancy_threshold (RETRIEVE dedup gate): drop a row iff its
    #   pairwise similarity to an already-kept row > threshold. LOWER arm
    #   = drop MORE as redundant (a 0.0 arm collapses everything to one
    #   row — the aggressive-dedup extreme, NOT permissive). Upper arms
    #   (incl. tuned winners gpt-4o/llama 0.5, qwen 0.7) retained. Prior
    #   calibration note still applies: distinct-memory MiniLM pairwise
    #   sims sit ~<=0.45, so realistic dedup lives in the low arms; this
    #   extension makes that region reachable but does not resolve the
    #   embedding-space split (see memory-providers.md "Known calibration
    #   caveat").
    ACTION_SPACES: Dict[str, List[float]] = {
        # novelty/redundancy floor at 0.1 (NOT 0.0): a 0.0 arm is
        # degenerate for these gates — novelty 0.0 admits nothing
        # (reject-all), redundancy 0.0 collapses all retrieved rows to
        # one (dedup-all). similarity keeps its 0.0 arm (keep-all), which
        # is the permissive extreme the retrieve-gate fix targets.
        "novelty_threshold": [
            0.1, 0.2, 0.3, 0.4,
            0.50, 0.59, 0.68, 0.77, 0.86, 0.95,
        ],
        "similarity_threshold": [
            0.0, 0.1, 0.2, 0.3, 0.4,
            0.50, 0.60, 0.70, 0.80, 0.90, 0.95,
        ],
        "redundancy_threshold": [
            0.1, 0.2, 0.3, 0.4,
            0.50, 0.60, 0.70, 0.80, 0.90, 0.95,
        ],
    }

    def __init__(self, alpha: float = 1.0):
        """Initialize the manager and its three bandits.

        Args:
            alpha: Exploration parameter shared by all three bandits.
                Defaults to 1.0.
        """
        self.alpha = float(alpha)
        self.context_dim = CONTEXT_DIM
        # Run marker: a fresh UUID4 hex generated ONCE per PolicyManager
        # construction (i.e. once per kernel process, since the manager
        # is a process-lifetime singleton). Chosen UUID4 over a
        # timestamp id deliberately: policy_trials.jsonl is append-only
        # and never reset (Subtask 12-13 found events from different
        # sessions/model-runs colliding on trial_id and inflating any
        # unwindowed count). A run_id lets a future analysis filter by
        # run instead of by fragile wall-clock windows. UUID4 is
        # collision-free even if two runs start in the same second (a
        # timestamp id is not), and carries no spurious ordering
        # semantics. Stamped on every policy_trials.jsonl line via the
        # PolicyTrialLogger (wired by MemoryManager after construction).
        self.run_id: str = uuid.uuid4().hex
        self._bandits: Dict[str, LinUCBBandit] = {
            name: LinUCBBandit(
                actions=actions,
                context_dim=CONTEXT_DIM,
                alpha=self.alpha,
            )
            for name, actions in self.ACTION_SPACES.items()
        }
        logger.info(
            "PolicyManager initialized: bandits=%s, context_dim=%d, "
            "alpha=%.3f, run_id=%s",
            list(self._bandits.keys()),
            self.context_dim,
            self.alpha,
            self.run_id,
        )

    @property
    def bandit_names(self) -> List[str]:
        """The names of the managed bandits."""
        return list(self._bandits.keys())

    def _get_bandit(self, bandit_name: str) -> LinUCBBandit:
        """Return the named bandit or raise a clear error."""
        try:
            return self._bandits[bandit_name]
        except KeyError:
            raise KeyError(
                f"unknown bandit '{bandit_name}'; valid names: "
                f"{list(self._bandits.keys())}"
            )

    def select_threshold(
        self,
        bandit_name: str,
        llm_core: str,
        task_type: str,
    ) -> Tuple[float, int, np.ndarray]:
        """Select a threshold for the named decision under a context.

        Args:
            bandit_name: One of ``bandit_names``.
            llm_core: The agent's LLM model string.
            task_type: The task type.

        Returns:
            Tuple ``(threshold_value, arm_index, context_vector)``. The
            caller keeps ``arm_index`` and ``context_vector`` so it can
            later attribute a reward to this exact decision via
            ``update``.
        """
        bandit = self._get_bandit(bandit_name)
        context = build_context_vector(llm_core, task_type)
        threshold_value, arm_index = bandit.select_arm(context)
        logger.debug(
            "select_threshold[%s]: llm=%s task=%s -> "
            "value=%.3f arm=%d",
            bandit_name,
            llm_core,
            task_type,
            threshold_value,
            arm_index,
        )
        return threshold_value, arm_index, context

    def update_count(self, bandit_name: str) -> int:
        """Return how many reward updates the named bandit has received
        (summed over all arms).

        NOTE: for the bootstrap fail-open, prefer
        ``arm_update_count`` — a nonzero whole-bandit total does not
        mean the *currently-selected* arm has been validated. This
        whole-bandit view is retained for logging / diagnostics.

        Args:
            bandit_name: One of ``bandit_names``.

        Returns:
            The total reward-update count for that bandit.
        """
        return self._get_bandit(bandit_name).update_count

    def arm_update_count(self, bandit_name: str, arm_index: int) -> int:
        """Return how many reward updates a specific arm has received.

        Zero means the arm has never been rewarded, even if sibling
        arms of the same bandit have. This is the signal the bootstrap
        fail-open keys on: the total-wipeout rejection made by a
        *specific* selected arm should be trusted only once that arm
        itself has real reward evidence — reward attribution is per-arm
        (the selected arm is what ``report_reward`` credits), and
        LinUCB's optimism means a never-rewarded arm can still be
        selected.

        Args:
            bandit_name: One of ``bandit_names``.
            arm_index: The arm returned by ``select_threshold``.

        Returns:
            The reward-update count for that arm.
        """
        return self._get_bandit(bandit_name).arm_update_count(arm_index)

    def update(
        self,
        bandit_name: str,
        arm_index: int,
        context_vector: np.ndarray,
        reward_value: float,
    ) -> None:
        """Apply a reward to a previously-selected decision.

        This is the reward path ``MemoryManager.report_reward`` calls
        (once per recorded decision) when a trial's judge reward flows
        back into the kernel.

        Args:
            bandit_name: One of ``bandit_names``.
            arm_index: The arm returned by ``select_threshold``.
            context_vector: The context returned by ``select_threshold``.
            reward_value: Observed *raw* judge reward (on the judge's
                1--5 scale). It is normalized here before reaching the
                bandit; callers pass the reward unchanged.
        """
        # Normalize the raw judge reward to the same scale as the UCB
        # exploration bonus BEFORE it reaches the bandit. This is the
        # single choke point every bandit reward flows through
        # (MemoryManager.report_reward calls this once per decision, and
        # this is the sole caller of LinUCBBandit.update), so normalizing
        # here covers all three bandits and any future bandit with one
        # conversion. Simple max-scale division (r / JUDGE_MAX_SCORE) is
        # used rather than a min-max rescale off the 1.0 floor: the
        # master design specifies r / 5.0, it keeps the transform a
        # single well-known constant, and preserving the judge's floor as
        # a nonzero reward (1/5 = 0.2, not 0.0) is harmless for LinUCB —
        # the bandit compares arms by *relative* reward, so a constant
        # offset does not change which arm wins. alpha is untouched.
        #
        # Why this line exists at all (for a reader without git-blame):
        # LinUCB picks the arm with the highest (mean estimate + UCB
        # bonus). At alpha=1.0 with this module's context geometry
        # (x·x = 3: two one-hot slots + a bias term), an unexplored
        # arm's bonus is alpha * sqrt(x^T A^-1 x) ≈ 1.7. A raw judge
        # reward of up to 5.0 would swamp that ~1.7 bonus, so whichever
        # arm happened to be tried first would keep winning and the
        # others would never be explored ("always picks arm 0"). Dividing
        # by JUDGE_MAX_SCORE puts the reward in ~[0.2, 1.0], comparable
        # to the ~1.7 bonus, so exploration and exploitation stay
        # balanced. If you change this formula, re-check it against that
        # bonus magnitude — not just the constant.
        normalized_reward = float(reward_value) / JUDGE_MAX_SCORE
        bandit = self._get_bandit(bandit_name)
        bandit.update(arm_index, context_vector, normalized_reward)
        logger.debug(
            "update[%s]: arm=%d raw_reward=%.4f normalized=%.4f",
            bandit_name,
            arm_index,
            reward_value,
            normalized_reward,
        )

    def arm_scores(
        self,
        bandit_name: str,
        llm_core: str,
        task_type: str,
    ) -> np.ndarray:
        """Return per-arm LinUCB scores for a context (inspection/test).

        Args:
            bandit_name: One of ``bandit_names``.
            llm_core: The agent's LLM model string.
            task_type: The task type.

        Returns:
            ``np.ndarray`` of per-arm scores.
        """
        bandit = self._get_bandit(bandit_name)
        context = build_context_vector(llm_core, task_type)
        return bandit.arm_scores(context)

    def arm_mean_estimates(
        self,
        bandit_name: str,
        llm_core: str,
        task_type: str,
    ) -> np.ndarray:
        """Return per-arm learned mean estimates (inspection/test).

        The exploitation term alone (no UCB bonus), for verifying that
        reward moves an arm's estimate.

        Args:
            bandit_name: One of ``bandit_names``.
            llm_core: The agent's LLM model string.
            task_type: The task type.

        Returns:
            ``np.ndarray`` of per-arm mean estimates.
        """
        bandit = self._get_bandit(bandit_name)
        context = build_context_vector(llm_core, task_type)
        return bandit.arm_mean_estimates(context)
