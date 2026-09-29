"""
Memory Manager for the AIOS system.

This module provides the MemoryManager class that serves as the high-level
interface to the memory management system. It uses pluggable memory providers
to enable different storage backends (in-house, Mem0, Zep).
"""
import logging
import time
from collections import OrderedDict
from typing import Optional, Dict, Any, Set

from cerebrum.memory.apis import MemoryQuery, MemoryResponse

from aios.config.config_manager import config as global_config
from .providers import ProviderFactory, MemoryProvider
from .providers.in_house import InHouseProvider
from .providers.zep import ZepProvider
from .write_barrier import MemoryWriteBarrier

logger = logging.getLogger(__name__)


class MemoryManager:
    """
    Memory manager using pluggable providers.
    
    This class serves as a high-level interface to the memory management system,
    delegating operations to a configured memory provider. It supports multiple
    backend providers (in-house, Mem0, Zep) through the provider abstraction layer.
    
    The manager maintains backward compatibility with existing code by defaulting
    to the "in-house" provider when no provider is specified.
    
    Attributes:
        provider (MemoryProvider): The configured memory provider instance
        known_user_ids (Set[str]): User IDs observed in memory metadata
            during add_memory operations.  The ContextInjector reads
            this set to discover which real user_ids have memories in
            the store, enabling cross-agent shared retrieval without
            requiring the requesting agent to already have its own
            memories.
        barrier (MemoryWriteBarrier): Per-user_id write barrier that
            tracks accepted-but-uncommitted ``create_memory``
            operations and lets retrievals scoped to the same
            ``user_id`` wait until those writes drain. Read by
            ``SyscallExecutor`` (acceptance-time stamping) and
            ``ContextInjector`` (inline waits). Configured via
            ``memory.write_barrier.*``.
    """

    # Number of reward updates the SELECTED ``similarity_threshold``
    # arm must have received before its total-wipeout rejection is
    # trusted. Below this, the adaptive retrieve gate fails open on a
    # total wipeout to keep the reward loop alive (see
    # ``_apply_retrieval_policy``); at/above it, that arm's strict
    # rejection is honored and may empty the set. Checked PER ARM (via
    # ``PolicyManager.arm_update_count``), not whole-bandit: the trap is
    # a specific arm that keeps wiping out without ever being validated,
    # and each arm must earn trust independently. Set to 1 so an arm is
    # trusted as soon as it has received ANY real reward signal — one
    # genuine reward is enough to break the "never learns" cycle for
    # that arm. Only the adaptive path consults this; the static/tuned
    # path never does.
    BOOTSTRAP_MIN_UPDATES: int = 1

    # --- Confidence-scaled reject reward (reject-reward-variance) ---
    # Minimum prior rejects an arm must have before its percentile-rank
    # reject reward is trusted over the fixed fallback. Chosen at the
    # knee of a data-based stability check (design doc Subtask 3): rank
    # std vs sample count was 0.36 (n=2), 0.29 (n=3), 0.18 (n=7), and
    # first reached the ~0.15 "stable to within ~1.5 action-space
    # buckets" bar at n=10. Below 10, a median reject's rank can swing
    # +/-0.25-0.36 — worse than the neutral fixed value — so fall back.
    RANK_MIN_SAMPLES: int = 10
    # Bounded rolling per-arm reject-history window. A long-running
    # kernel rejects ~most writes, so an unbounded per-arm list would
    # grow without limit; 200 is ample for a stable percentile (10 arms
    # x 200 floats ~= 16 KB) and keeps the percentile adaptive to recent
    # content drift.
    REJECT_HISTORY_CAP: int = 200
    # Normalized reward band for a reject, centered on the old fixed
    # value (2.0 raw / 0.4 normalized). Expressed on the judge 1--5 scale
    # (PolicyManager.update normalizes by JUDGE_MAX_SCORE=5): a MARGINAL
    # reject (low rank) -> LO (~0.2 normalized, near the admit floor);
    # a DECISIVE reject (high rank) -> HI (~0.6 normalized), which stays
    # BELOW a good admit (0.8-1.0) so a confident reject never out-scores
    # a genuinely useful retrieved memory. Band midpoint (2.0) == the old
    # fixed anchor, so the cross-gate reward scale is preserved.
    REJECT_REWARD_LO: float = 1.0   # normalized 0.2
    REJECT_REWARD_HI: float = 3.0   # normalized 0.6

    def __init__(
        self,
        log_mode: str = "console",
        provider: Optional[str] = None,
    ):
        """
        Initialize the MemoryManager.
        
        Args:
            log_mode: Logging mode for memory operations. Defaults to "console".
            provider: Optional provider type to use. If not specified, uses the
                     provider from configuration or defaults to "in-house".
                     Valid values: "in-house", "mem0", "zep"
        """
        self.log_mode = log_mode
        
        # Registry of user_ids seen in memory metadata.
        # Populated by add_memory; read by ContextInjector.
        # Keys: user_id strings. Values: monotonic timestamp of
        # last write. OrderedDict preserves insertion order; we
        # move-to-end on each write for recency tracking.
        self._known_user_ids: OrderedDict[str, float] = OrderedDict()
        
        # Get configuration
        memory_config = global_config.get_memory_config() or {}
        storage_config = global_config.get_storage_config() or {}
        
        # Determine provider type: explicit parameter > config > default
        provider_type = provider or memory_config.get("provider", "in-house")
        
        # Get provider-specific configuration
        provider_config = self._get_provider_config(
            provider_type, memory_config, storage_config
        )
        
        # Create the provider using the factory
        self.provider = ProviderFactory.create(provider_type, provider_config)

        # Per-user_id write barrier. Owns the pending-write registry
        # consulted by SyscallExecutor (acceptance-time stamping) and
        # ContextInjector (inline waits). Reads memory.write_barrier.*
        # once at construction; defaults are coded in the barrier so
        # omitting the section is safe.
        barrier_config = memory_config.get("write_barrier", {}) or {}
        self.barrier = MemoryWriteBarrier(config=barrier_config)

        # Adaptive threshold policy (LinUCB bandits). Off by default.
        # When disabled we do NOT import or instantiate PolicyManager
        # so the frozen-baseline add/retrieve paths are byte-for-byte
        # unchanged and carry zero policy overhead. When enabled we
        # lazily import and construct the manager here (one-time cost
        # at MemoryManager construction, not on the hot path).
        adaptive_config = (
            memory_config.get("adaptive_policy", {}) or {}
        )
        self._adaptive_enabled: bool = bool(
            adaptive_config.get("enabled", False)
        )
        # Opt-in gate/decision/injection TRACE logging (Subtask 12).
        # Purely additive diagnostic logging: when False (the default)
        # NO trace line is emitted and every existing log line, return
        # value, bandit update, and policy_trials record is byte-for-byte
        # unchanged. Read once here from memory.gate_trace.enabled.
        # getattr-safe for managers built via __new__ (tests).
        self._gate_trace_enabled: bool = bool(
            (memory_config.get("gate_trace", {}) or {}).get(
                "enabled", False
            )
        )
        # The LLM model the agent is currently running. Populated by
        # sync_llm_from_query on chat flows; used only as the bandit
        # context when adaptive policy is enabled. Defaults to
        # "unknown" (a valid one-hot "other" bucket in the policy).
        self._latest_llm_core: str = "unknown"
        # Users for which the "no llm_core resolvable, defaulting to
        # unknown" WARNING has already been logged, so it fires at most
        # once per user_id (Subtask 4). Set of user_id strings.
        self._llm_core_warned_users: Set[str] = set()
        # Records adaptive decisions pending a reward, keyed by
        # memory_id. Each value is a LIST of
        # ``(bandit_name, arm_index, context_vector)`` tuples: a single
        # memory_id can be touched by multiple bandits (novelty at add
        # time; similarity + redundancy at retrieve time), so
        # report_reward must be able to update every decision that
        # touched it. In-memory only (v1); entries are removed once a
        # reward consumes them (see report_reward).
        self._pending_reward_decisions: Dict[str, list] = {}
        self.policy: Optional[Any] = None
        # Per-trial JSONL logger. Inert unless a trial_log path is
        # configured under memory.adaptive_policy.trial_log (so the
        # frozen baseline and unconfigured runs write nothing).
        self.policy_logger: Optional[Any] = None
        # Fixed reward applied to a novelty-gate REJECT decision
        # (Subtask 3 of novelty-reward-attribution). A reject has no
        # future trial outcome to wait for, so it earns this fixed
        # value INLINE at reject time (not via a deferred report_reward
        # key — trial_id is None on the write path, so a deferred
        # synthetic key would collapse all rejects together and never be
        # looked up). Chosen 2.0 on the judge's 1--5 scale (normalized
        # 0.4 by JUDGE_MAX_SCORE=5.0): ABOVE the judge floor (1.0 -> 0.2)
        # so it does not teach "never reject", and BELOW a typical
        # successful-admit reward (3--5 -> 0.6--1.0) so it does not teach
        # "reject everything is as good as admitting useful content".
        # Config-tunable so per-source/retuning is a config change, not
        # a code change. Global (source-blind) for now per Subtask 2.
        self._novelty_reject_reward = float(
            adaptive_config.get("reject_reward", 2.0)
        )
        # Reject-update SUBSAMPLING rate (reject-reward-variance S4). The
        # reject reward fires on ~every reject (~92% of writes), giving a
        # ~11:1 reject:admit UPDATE ratio that swamps the admit signal
        # (prior project S5). Confidence-scaling (S3) fixed the signal
        # being non-discriminative; this fixes the VOLUME. Only a random
        # fraction ``p`` of rejects produce a bandit update. Derivation
        # of the default (from observed ~110 rejects : 10 admits):
        # to hit the target effective reject:admit update ratio <= ~2:1,
        # need reject updates <= 2*10 = 20 from 110 rejects => p <= 20/110
        # = 0.18. p=0.15 => ~16.5 reject updates : 10 admits = ~1.65:1,
        # comfortably inside the target with margin. Config-tunable.
        self._reject_reward_sample_rate = float(
            adaptive_config.get("reject_reward_sample_rate", 0.15)
        )
        # Dedicated RNG for subsampling (research reproducibility without
        # touching global random state). Seeded from config if provided.
        import random as _random
        _seed = adaptive_config.get("reject_reward_sample_seed")
        self._reject_sample_rng = _random.Random(_seed)
        # Per-arm rolling reject max_sim history for the confidence-
        # scaled (percentile-rank) reject reward. Keyed by novelty arm
        # index; each a bounded deque (see REJECT_HISTORY_CAP). Lazily
        # created per arm on first reject.
        from collections import defaultdict, deque
        self._reject_maxsim_history = defaultdict(
            lambda: deque(maxlen=self.REJECT_HISTORY_CAP)
        )
        if self._adaptive_enabled:
            from aios.memory.policy import PolicyManager
            from aios.memory.policy_log import PolicyTrialLogger
            alpha = float(adaptive_config.get("alpha", 1.0))
            self.policy = PolicyManager(alpha=alpha)
            self.policy_logger = PolicyTrialLogger.from_config(
                adaptive_config
            )
            # Propagate the process-lifetime run marker generated by the
            # PolicyManager to the logger so every policy_trials.jsonl
            # line carries run_id (Subtask 14). Guarded: the logger is
            # None when no trial_log path is configured.
            if self.policy_logger is not None:
                self.policy_logger.run_id = self.policy.run_id
            logger.info(
                "Adaptive threshold policy ENABLED (alpha=%.3f, "
                "trial_log=%s, reject_reward=%.3f, run_id=%s)",
                alpha,
                getattr(self.policy_logger, "path", None),
                self._novelty_reject_reward,
                self.policy.run_id,
            )

        # Static (fixed/tuned) threshold gating. Fully independent of
        # the adaptive policy above: this is a non-learning variant of
        # the same three gates that sources each threshold from
        # ``resolve_threshold`` over the ``memory.static_thresholds``
        # config block instead of the LinUCB bandits. Off by default;
        # when disabled the gate branches never fire and the frozen
        # baseline is byte-for-byte unchanged.
        #
        # PRECEDENCE (mutual-exclusivity is a documented, unenforced
        # convention per the config schema): the adaptive ``if`` branch
        # is always checked first, so if both flags are somehow true
        # the adaptive path wins and the static ``elif`` never fires.
        static_config = (
            memory_config.get("static_thresholds", {}) or {}
        )
        self._static_thresholds_config: Dict[str, Any] = static_config
        self._static_thresholds_enabled: bool = bool(
            static_config.get("enabled", False)
        )
        if self._static_thresholds_enabled:
            logger.info(
                "Static threshold gating ENABLED "
                "(adaptive_enabled=%s; adaptive wins if both true)",
                self._adaptive_enabled,
            )

        # Native Mem0 mode detection. When the mem0 provider runs in
        # "native" mode, ALL kernel gate branches (novelty on add;
        # similarity/redundancy on retrieve — adaptive OR static) are
        # bypassed regardless of the gating flags, because native mode
        # is meant to reproduce off-the-shelf Mem0 exactly. This flag is
        # read by ``_gates_active`` (the single guard the add/retrieve
        # branches consult) so the bypass is centralized. A startup
        # WARNING is logged if a gating flag is on while in native mode,
        # since that combination is almost certainly a misconfiguration.
        self._mem0_native_mode: bool = (
            getattr(self.provider, "mode", "kernel") == "native"
        )
        if self._mem0_native_mode and (
            self._adaptive_enabled or self._static_thresholds_enabled
        ):
            logger.warning(
                "mem0 provider is in NATIVE mode but a gating flag is "
                "ON (adaptive_enabled=%s, static_thresholds_enabled=%s). "
                "ALL kernel gates are BYPASSED in native mode; the "
                "gating flags have no effect. Set them false to silence "
                "this warning.",
                self._adaptive_enabled,
                self._static_thresholds_enabled,
            )

    @property
    def known_user_ids(self) -> Set[str]:
        """Backward-compatible set view for existing code."""
        return set(self._known_user_ids.keys())

    @property
    def latest_user_id(self) -> Optional[str]:
        """Return the most recently written user_id, or None."""
        if not self._known_user_ids:
            return None
        # Last key in OrderedDict = most recently moved-to-end
        return next(reversed(self._known_user_ids))

    def _register_user_id(self, user_id: str) -> None:
        """Register a user_id with current timestamp, moving to
        end of the ordered registry."""
        self._known_user_ids[user_id] = time.monotonic()
        self._known_user_ids.move_to_end(user_id)
    
    def _get_provider_config(
        self,
        provider_type: str,
        memory_config: Dict[str, Any],
        storage_config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Get provider-specific configuration.
        
        Extracts the appropriate configuration section based on the provider type.
        
        Args:
            provider_type: The type of provider ("in-house", "mem0", "zep")
            memory_config: The memory configuration section from config
            storage_config: The storage configuration section from config
        
        Returns:
            Dictionary containing provider-specific configuration
        """
        if provider_type == "in-house":
            return storage_config
        elif provider_type == "mem0":
            return memory_config.get("mem0", {})
        elif provider_type == "zep":
            return memory_config.get("zep", {})
        return {}

    def _adaptive_gate_active(self) -> bool:
        """Whether the adaptive gate branch should run.

        True iff adaptive is enabled AND the provider is NOT in native
        Mem0 mode. Native mode bypasses all kernel gates regardless of
        flags (Subtask 3). ``getattr`` defaults keep managers built via
        ``__new__`` (tests) safe.
        """
        return getattr(self, "_adaptive_enabled", False) and not getattr(
            self, "_mem0_native_mode", False
        )

    def _static_gate_active(self) -> bool:
        """Whether the static gate branch should run.

        True iff static thresholds are enabled AND the provider is NOT
        in native Mem0 mode (same bypass rule as the adaptive gate).
        """
        return getattr(
            self, "_static_thresholds_enabled", False
        ) and not getattr(self, "_mem0_native_mode", False)

    def _provider_supports_barrier(self) -> bool:
        """Return True for providers that participate in the
        per-user write barrier.

        The barrier is meaningful only for providers whose writes
        commit asynchronously (Mem0Provider and Mem0-shaped test
        doubles). InHouseProvider and ZepProvider commit
        synchronously inside their own ``add_memory`` calls, so
        the barrier wait would only add latency without changing
        ordering -- Clause 3.5 of the design requires those paths
        stay byte-for-byte identical to the pre-fix behaviour.

        We use an *exclusion* check (``not isinstance(...,
        (InHouseProvider, ZepProvider))``) rather than a positive
        ``isinstance(self.provider, Mem0Provider)`` so Mem0-shaped
        test doubles -- which subclass ``MemoryProvider`` directly
        -- still take the barrier path. This is also a
        defense-in-depth backstop on top of the barrier's own
        ``_enabled`` check.
        """
        return not isinstance(
            self.provider, (InHouseProvider, ZepProvider)
        )
    
    def _analyze_query_to_memory(self, query: MemoryQuery) -> 'MemoryNote':
        """
        Convert a MemoryQuery to a MemoryNote object.
        
        This method extracts parameters from a MemoryQuery and creates a
        MemoryNote object suitable for provider operations.
        
        Args:
            query: Memory query containing parameters
        
        Returns:
            MemoryNote created from query parameters
        """
        from .note import MemoryNote
        
        params = query.params
        valid_keys = [
            "content", "id", "keywords", "links", "retrieval_count",
            "timestamp", "last_accessed", "context", "evolution_history",
            "category", "tags"
        ]
        
        # Extract metadata if present
        metadata = params.get("metadata", {})
        
        # Create filtered data dictionary
        filtered_data = {}
        
        # Add direct parameters
        for k in params:
            if k in valid_keys:
                filtered_data[k] = params[k]
        
        # Handle memory_id specifically
        if "memory_id" in params and "id" not in filtered_data:
            filtered_data["id"] = params["memory_id"]
        
        # Add metadata fields if they exist
        if "tags" in metadata and "tags" not in filtered_data:
            filtered_data["tags"] = metadata.get("tags", [])
        if "keywords" in metadata and "keywords" not in filtered_data:
            filtered_data["keywords"] = metadata.get("keywords", [])
        if "category" in metadata and "category" not in filtered_data:
            filtered_data["category"] = metadata.get("category", "Uncategorized")
        
        memory_note = MemoryNote(**filtered_data)
        
        # Preserve the full metadata dict on the note so
        # that providers can read cross-agent fields
        # (user_id, owner_agent, sharing_policy, memory_type).
        if metadata:
            memory_note.metadata = metadata
        
        return memory_note
    
    def _candidate_max_similarity(
        self, content: str, user_id: Optional[str]
    ) -> float:
        """Return the max similarity of *content* to existing memories.

        Uses the provider's own semantic search (which exposes a
        per-result ``similarity`` field, added in the retrieval-score
        subtask). The candidate's novelty is ``1 - max_similarity``;
        the gate compares ``max_similarity`` against the bandit's
        threshold. Returns ``0.0`` when there are no existing memories
        or no similarity is available (i.e. treat as maximally novel).

        This is a read-only probe; it does not write or mutate state.

        Args:
            content: The candidate memory content.
            user_id: The scope for the search.

        Returns:
            The highest similarity in ``[?, 1]`` among existing
            memories, or ``0.0`` if none.
        """
        max_sim, _ = self._candidate_novelty_probe(
            content, user_id, memory_type=None
        )
        return max_sim

    def _candidate_novelty_probe(
        self,
        content: str,
        user_id: Optional[str],
        memory_type: Optional[str],
    ) -> "tuple[float, bool]":
        """Single-round-trip novelty probe: max similarity + type presence.

        Wraps the same ``retrieve_memory(MemoryQuery(k=5, user_id=...))``
        call that ``_candidate_max_similarity`` uses and, from the *one*
        result set, derives both signals the adaptive novelty gate
        needs:

        - ``max_sim``: the highest ``similarity`` among existing
          memories (``0.0`` when none / unavailable — treat as
          maximally novel), identical to ``_candidate_max_similarity``.
        - ``has_type``: whether any returned memory carries
          ``metadata["memory_type"] == memory_type``. Used by the
          per-task-type bootstrap fail-open: when ``False`` (no memory
          of this type exists yet for this user), the gate admits the
          first-of-type candidate even if the threshold would reject.
          Always ``False`` when ``memory_type`` is falsy (nothing to
          bootstrap).

        This is a read-only probe; it does not write or mutate state.

        Args:
            content: The candidate memory content.
            user_id: The scope for the search.
            memory_type: The candidate's ``memory_type`` (from
                ``_note_task_type``), or ``None`` to skip the
                type-presence check.

        Returns:
            ``(max_sim, has_type)``.
        """
        from cerebrum.memory.apis import MemoryQuery

        probe = MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": content, "k": 5},
        )
        if user_id:
            probe.params["user_id"] = user_id
        try:
            resp = self.provider.retrieve_memory(probe)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "novelty gate: similarity probe failed (%s); "
                "treating candidate as novel",
                e,
            )
            return 0.0, False

        results = getattr(resp, "search_results", None) or []
        sims = [
            r.get("similarity")
            for r in results
            if isinstance(r, dict) and r.get("similarity") is not None
        ]
        max_sim = float(max(sims)) if sims else 0.0

        has_type = False
        if memory_type:
            for r in results:
                if not isinstance(r, dict):
                    continue
                meta = r.get("metadata") or {}
                if meta.get("memory_type") == memory_type:
                    has_type = True
                    break

        return max_sim, has_type

    def _record_decision(self, memory_id: str, decision) -> None:
        """Append an adaptive decision tuple for *memory_id*.

        A decision is ``(bandit_name, arm_index, context_vector,
        trial_id)``. Multiple decisions can attach to one memory_id
        (e.g. a novelty decision at add time, then similarity +
        redundancy decisions at retrieve time). ``report_reward``
        replays and clears all of them.
        """
        self._pending_reward_decisions.setdefault(
            memory_id, []
        ).append(decision)

    @staticmethod
    def _empty_reward_key(trial_id) -> str:
        """Synthetic ``_pending_reward_decisions`` key for a trial whose
        retrieve gate emptied a non-empty candidate set.

        Empty-retrieval trials have no surviving ``memory_id`` to attach
        a decision to, so the gate arm that emptied the set is recorded
        against this trial-scoped key instead. ``report_reward`` looks
        it up from ``trial_metadata["trial_id"]`` and replays it exactly
        like a memory-keyed decision, so the arm receives the trial's
        (typically low) reward and can be penalized. Keyed by trial_id
        so it is consumed once, alongside the real memory decisions.
        """
        return f"__empty__{trial_id}"

    @staticmethod
    def _injector_reward_key(trial_id) -> str:
        """Synthetic ``_pending_reward_decisions`` key for the
        ContextInjector's retrieve-gate pass on a given trial.

        Distinct from ``_empty_reward_key``: ``__empty__{tid}`` means
        "the syscall gate emptied a non-empty set"; ``__injector__{tid}``
        means "the injector's gate pass ran on the assistant's real
        injected content this trial" — the sole reward-eligible retrieve
        gate (Subtask 5/7). Keyed unconditionally (kept OR emptied) so an
        over-aggressive injector arm that drops everything is still
        penalized. ``report_reward`` looks it up from
        ``trial_metadata["trial_id"]``.
        """
        return f"__injector__{trial_id}"

    @staticmethod
    def _extract_trial_id(query) -> Optional[str]:
        """Read the benchmark trial id from a query's metadata.

        Looks in ``query.params["trial_id"]`` and
        ``query.params["metadata"]["trial_id"]``. Returns ``None`` when
        absent. This is the join key to the external benchmark's
        per-trial JSON logs; we never synthesize one.
        """
        params = getattr(query, "params", {}) or {}
        if params.get("trial_id"):
            return str(params["trial_id"])
        meta = params.get("metadata", {}) or {}
        if meta.get("trial_id"):
            return str(meta["trial_id"])
        return None

    def _novelty_gate_admits(
        self, memory_note, user_id: Optional[str], query=None
    ) -> "tuple[bool, Any]":
        """Decide whether to admit *memory_note* via the bandit.

        Consults the ``novelty_threshold`` bandit for a threshold given
        the current context ``(llm_core, task_type)``, then compares the
        candidate's max similarity to existing memories against it:
        admit iff ``max_similarity < threshold`` (i.e. the candidate is
        novel enough).

        Only called when ``self._adaptive_enabled`` is True.

        Args:
            memory_note: The candidate note (has ``.content`` and
                ``.metadata``).
            user_id: Scope for the similarity probe.
            query: The originating MemoryQuery (for trial_id logging).

        Returns:
            Tuple ``(admit, decision)`` where ``decision`` is
            ``(bandit_name, arm_index, context_vector, trial_id)`` to be
            recorded against the written memory_id for later reward
            attribution.
        """
        task_type = self._note_task_type(memory_note)
        # Resolve the run's model from the write request (Subtask 4):
        # request param → synced chat model → unknown. This is what lets
        # profile/task writes (which never trigger sync_llm_from_query)
        # key on the real model instead of "unknown".
        llm_core = self._resolve_llm_core(query)
        threshold, arm_index, context = self.policy.select_threshold(
            "novelty_threshold", llm_core, task_type
        )
        trial_id = self._extract_trial_id(query)
        max_sim, has_type = self._candidate_novelty_probe(
            memory_note.content, user_id, task_type
        )
        admit = self._novelty_admits(max_sim, threshold)
        # Per-task-type bootstrap fail-open (adaptive path ONLY).
        # If the threshold would reject the candidate but there is not
        # yet a single memory of this ``memory_type`` for this user
        # (``has_type`` is False), admit it anyway so the type can
        # bootstrap. Without this, an exploring bandit that picks a
        # strict novelty arm (e.g. 0.1-0.2) rejects the first-of-type
        # write, the type never gets a memory, and every subsequent
        # write of that type is rejected against cross-type neighbors
        # forever. The check is against real storage state, so once one
        # memory of this type exists it stops firing (see below).
        # The static/tuned and baseline paths never reach this branch.
        forced = False
        if not admit and not has_type:
            admit = True
            forced = True
            logger.info(
                "novelty gate BOOTSTRAP FAIL-OPEN: task_type=%s "
                "bootstrapping (0 existing memories of this type for "
                "this user); admitting first write despite "
                "threshold=%.3f max_sim=%.3f",
                task_type,
                threshold,
                max_sim,
            )
        logger.info(
            "novelty gate: llm=%s task=%s threshold=%.3f "
            "max_sim=%.3f -> admit=%s",
            llm_core,
            task_type,
            threshold,
            max_sim,
            admit,
        )
        # decisive := admitted by the arm's threshold decision (NOT
        # forced by the bootstrap fail-open) AND max_sim inside the grid
        # bounds so a different arm could have changed the outcome.
        # Computed UNCONDITIONALLY (independent of gate_trace) so it can
        # be recorded on the policy_trials.jsonl select/reward events
        # (Subtask 14) as well as the opt-in WRITE_TRACE line below.
        _acts = self.policy.ACTION_SPACES["novelty_threshold"]
        decisive = (
            (not forced)
            and admit
            and _acts[0] <= max_sim < _acts[-1]
        )
        # Novelty select event (Subtask 14: now carries forced/decisive,
        # mirroring the WRITE_TRACE facts, so an analysis need not cross-
        # reference kernel.log). Moved below the probe (was above) so
        # those outcome facts are available; the RECORDED value is
        # unchanged from before, only the emit point and two added
        # fields differ.
        if getattr(self, "policy_logger", None):
            self.policy_logger.log_select(
                trial_id, "novelty_threshold", "novelty",
                threshold, arm_index, llm_core, task_type, context,
                forced=forced, decisive=decisive,
            )
        # Opt-in write-side TRACE (Subtask 12; separate line so the
        # existing "novelty gate:" line stays byte-identical when off).
        if getattr(self, "_gate_trace_enabled", False):
            logger.info(
                "WRITE_TRACE novelty_gate user_id=%s memory_type=%s "
                "arm=%d threshold=%.3f max_sim=%.4f admit=%s "
                "forced=%s decisive=%s",
                user_id, task_type, arm_index, threshold, max_sim,
                admit, forced, decisive,
            )
        # The decision tuple carries max_sim + threshold (elems 4-5) so
        # the reject-reward percentile-rank mapping can read them without
        # a second probe, and now (Subtask 14) forced + decisive (elems
        # 6-7) so the reward event can mirror those novelty facts.
        # report_reward consumes only decision[:3] and decision[3], so
        # all trailing elements are backward-compatible (slicing-safe).
        decision = (
            "novelty_threshold", arm_index, context, trial_id,
            max_sim, threshold, forced, decisive,
        )
        return admit, decision

    def _reward_novelty_reject(self, decision, task_type: str) -> None:
        """Apply the fixed reject reward INLINE for a rejected novelty
        decision (Subtask 3).

        Rationale for inline (not deferred via a synthetic report_reward
        key like the retrieve side's ``__empty__``/``__injector__``):
        a reject has no downstream trial outcome to wait for, and
        ``trial_id`` is ``None`` on the write path (writes do not carry
        the chat request-envelope trial_id — routing-project Subtask 6/8
        finding), so a deferred key would collapse every reject to a
        single ``None`` key that ``report_reward`` never references. The
        reject's reward is definitionally the fixed anchor, knowable now,
        so we update the bandit immediately and log a reward record
        (carrying ``task_type`` for the newly-closed provenance gap).

        Coexists with the admit-and-later-rewarded path: this ONLY fires
        on reject; admits still record under their memory_id and earn the
        trial reward if later retrieved. No shared state.

        REWARD VALUE (this project, reject-reward-variance): rather than a
        flat fixed value (which Subtask 5 of the prior project proved
        SWAMPS the admit signal by being zero-variance), the reject is
        rewarded by the percentile rank of its ``max_sim`` within THIS
        ARM's own reject history, mapped into a bounded band centered on
        the old fixed value. Percentile-rank (not raw max_sim, not
        ``max_sim - threshold``) is the ONLY mapping shown to decouple
        from the threshold arm (corr +0.10 vs +0.92 / -0.91) — see the
        reject-reward-variance design doc Subtasks 1-2. Cold-start:
        arms with < RANK_MIN_SAMPLES prior rejects fall back to the fixed
        value (a rank from < ~10 samples swings too much to trust — see
        the design doc's data-based cold-start check).

        ``decision`` is the tuple returned by ``_novelty_gate_admits``:
        ``(bandit_name, arm_index, context_vector, trial_id, max_sim,
        threshold, forced, decisive)`` (max_sim/threshold added earlier;
        forced/decisive added in Subtask 14).
        """
        if self.policy is None or decision is None:
            return
        bandit_name, arm_index, context_vector = decision[:3]
        trial_id = decision[3] if len(decision) > 3 else None
        max_sim = decision[4] if len(decision) > 4 else None
        threshold = decision[5] if len(decision) > 5 else None
        dec_forced = decision[6] if len(decision) > 6 else None
        dec_decisive = decision[7] if len(decision) > 7 else None
        try:
            # ORDERING (S4): ALWAYS record this reject in the per-arm
            # max_sim history (it is a real observation of "how redundant
            # was this", used to compute future percentile ranks), THEN
            # decide via subsampling whether it also produces a bandit
            # update. Subsampling controls UPDATE VOLUME, not distribution
            # characterization — subsampling history too would make arms
            # take ~1/p longer to reach the cold-start threshold, need-
            # lessly delaying when confidence-scaling activates.
            reward = self._confidence_scaled_reject_reward(
                arm_index, max_sim
            )  # appends max_sim to the arm's history as a side effect

            # Reject-update subsampling: only a random fraction p of
            # rejects produce a bandit update + reward record, to bring
            # the reject:admit update ratio down from ~11:1 toward <=~2:1
            # (see prior project S5 swamping). p=1.0 disables subsampling.
            #
            # The RNG draw is hoisted into ``_rolled`` so the opt-in
            # WRITE_TRACE can observe the SAME draw without re-rolling
            # (re-rolling would change the RNG sequence and break the
            # byte-identical-when-off guarantee). ``_rolled`` is drawn
            # ONLY when p < 1.0, exactly as before (short-circuit
            # preserved), so the draw count is unchanged.
            p = self._reject_reward_sample_rate
            _rolled = (
                self._reject_sample_rng.random() if p < 1.0 else None
            )
            _sampled_out = _rolled is not None and _rolled >= p
            if _sampled_out:
                logger.debug(
                    "novelty reject subsampled OUT (p=%.3f): arm=%d "
                    "max_sim=%s (history still updated, no bandit update)",
                    p,
                    arm_index,
                    (f"{max_sim:.3f}" if max_sim is not None else "?"),
                )
                if getattr(self, "_gate_trace_enabled", False):
                    logger.info(
                        "WRITE_TRACE reject arm=%d max_sim=%s "
                        "task_type=%s subsample_fired=OUT reward=None "
                        "kind=none",
                        arm_index,
                        (f"{max_sim:.4f}" if max_sim is not None
                         else "None"),
                        task_type,
                    )
                return

            # P2-C (Subtask 16): the novelty bandit learns only from
            # ARM-DECISIVE updates. A reject decision is never decisive
            # (``dec_decisive`` is False for a reject — it was not an
            # arm-decided admit), so under P2-C's uniform "zero iff
            # decisive is False" rule the reject reward applies 0 to the
            # bandit. This is intentional and is the core of P2-C: the
            # reject-reward stream was the quality-independent dominance
            # driver (DESIGN_S15 §1.2a), so removing it from the bandit
            # update is exactly the fix. Everything else on this path is
            # preserved byte-for-byte: the percentile-rank computation and
            # its max_sim-history append already ran above (so future
            # ranks are unaffected), the subsample RNG draw is unchanged,
            # and the reward is still LOGGED — but as the applied value
            # (0.0) so policy_trials.jsonl matches bandit state. Guarded
            # by ``dec_decisive is False`` (not a bare reject assumption)
            # so if a decisive reject ever arises it applies the real
            # value; today all rejects are non-decisive.
            applied_reward = (
                0.0 if dec_decisive is False else reward
            )
            self.policy.update(
                bandit_name,
                arm_index,
                context_vector,
                applied_reward,
            )
            if getattr(self, "policy_logger", None):
                # memory_id is a synthetic marker (no memory was written);
                # task_type closes the reward-record provenance gap so a
                # future per-source scheme needs no re-architecture. Log
                # the APPLIED reward (P2-C: 0.0 for the non-decisive
                # reject) so the record matches what the bandit learned.
                self.policy_logger.log_reward(
                    trial_id,
                    bandit_name,
                    arm_index,
                    applied_reward,
                    "__novelty_reject__",
                    task_type=task_type,
                    forced=dec_forced,
                    decisive=dec_decisive,
                )
            logger.info(
                "novelty reject reward applied: arm=%d max_sim=%s "
                "reward=%.3f applied=%.3f task_type=%s (inline; "
                "percentile-scaled, sampled-in p=%.2f)",
                arm_index,
                (f"{max_sim:.3f}" if max_sim is not None else "?"),
                reward,
                applied_reward,
                task_type,
                p,
            )
            if getattr(self, "_gate_trace_enabled", False):
                # kind: "fixed" when the cold-start fallback returned the
                # configured reject_reward, else "percentile". Classified
                # on the COMPUTED reward (the percentile logic), while
                # ``reward=`` reports the APPLIED value (P2-C zeroing) so
                # the trace matches bandit state.
                kind = (
                    "fixed"
                    if abs(reward - self._novelty_reject_reward) < 1e-9
                    else "percentile"
                )
                logger.info(
                    "WRITE_TRACE reject arm=%d max_sim=%s task_type=%s "
                    "subsample_fired=IN reward=%.4f kind=%s",
                    arm_index,
                    (f"{max_sim:.4f}" if max_sim is not None
                     else "None"),
                    task_type,
                    applied_reward,
                    kind,
                )
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "novelty reject reward failed (arm=%s): %s",
                arm_index,
                e,
            )

    def _confidence_scaled_reject_reward(
        self, arm_index: int, max_sim: Optional[float]
    ) -> float:
        """Confidence-scaled reject reward (reject-reward-variance
        project). Returns a reward on the judge 1--5 scale.

        The reject's ``max_sim`` is ranked (percentile) within this
        novelty arm's OWN rolling reject history, then mapped into a
        bounded band ``[REJECT_REWARD_LO, REJECT_REWARD_HI]`` centered on
        the old fixed value: a MARGINAL reject (low rank — barely
        redundant, weak call) → low end; a DECISIVE reject (high rank —
        very redundant among what this arm sees) → high end. The band
        stays below a good admit so a confident reject never out-scores a
        genuinely useful retrieved memory.

        Percentile-rank is computed WITHIN the arm's own history, which is
        why it decouples from the threshold (Subtask 2 data). Cold-start:
        below ``RANK_MIN_SAMPLES`` prior rejects the rank is too unstable
        to trust (design-doc check: rank std ~0.15 at n=10, >0.25 below
        n=5), so return the fixed fallback. The current max_sim is added
        to the arm's history AFTER computing the rank (so a reject is
        ranked against its predecessors, not itself).

        History is a bounded rolling window per arm (``deque(maxlen=
        REJECT_HISTORY_CAP)``) — a long-running kernel rejects ~most
        writes, so an unbounded per-arm list would grow without limit;
        the window also keeps the percentile adaptive to recent content
        drift.
        """
        fixed = self._novelty_reject_reward
        if max_sim is None:
            return fixed
        hist = self._reject_maxsim_history[arm_index]
        n = len(hist)
        if n < self.RANK_MIN_SAMPLES:
            # cold-start: not enough history for a trustworthy rank.
            hist.append(float(max_sim))
            return fixed
        # percentile rank of max_sim among prior rejects at this arm:
        # fraction of history <= max_sim, in [0, 1].
        rank = sum(1 for x in hist if x <= max_sim) / n
        hist.append(float(max_sim))
        lo, hi = self.REJECT_REWARD_LO, self.REJECT_REWARD_HI
        return lo + rank * (hi - lo)

    @staticmethod
    def _note_task_type(memory_note) -> str:
        """Derive ``task_type`` for a candidate note (add path).

        Shared by the adaptive and static novelty gates so both derive
        the context identically: the note's ``memory_type`` metadata,
        or ``""`` when absent.
        """
        return (memory_note.metadata or {}).get("memory_type") or ""

    @staticmethod
    def _novelty_admits(max_sim: float, threshold: float) -> bool:
        """The novelty admit comparison, shared by both paths.

        A candidate is admitted iff its max similarity to existing
        memories is strictly below the threshold (i.e. novel enough).
        The only difference between the adaptive and static paths is
        where ``threshold`` comes from (bandit vs. resolved static
        value); the comparison itself is identical.
        """
        return max_sim < threshold

    def _static_novelty_gate_admits(
        self, memory_note, user_id: Optional[str], query=None
    ) -> bool:
        """Static-path novelty gate: admit iff novel enough.

        Mirrors ``_novelty_gate_admits`` exactly (same
        ``_candidate_max_similarity`` probe, same ``_novelty_admits``
        comparison) but sources the threshold from
        ``resolve_threshold`` over the configured
        ``static_thresholds.novelty_threshold`` block instead of the
        bandit. Records **no** pending reward decision and touches no
        bandit state — the static path is entirely disjoint from the
        adaptive reward loop.

        Only called when ``self._static_thresholds_enabled`` is True
        (and, by precedence, ``self._adaptive_enabled`` is False).
        """
        from aios.memory.static_thresholds import resolve_threshold

        task_type = self._note_task_type(memory_note)
        # Resolve the run's model from the write request (Subtask 4);
        # query is None only on legacy/direct callers, in which case
        # _resolve_llm_core falls back to the synced model / unknown.
        llm_core = self._resolve_llm_core(query)
        threshold = resolve_threshold(
            self._static_thresholds_config["novelty_threshold"],
            llm_core,
            task_type,
        )
        max_sim = self._candidate_max_similarity(
            memory_note.content, user_id
        )
        admit = self._novelty_admits(max_sim, threshold)
        logger.info(
            "static novelty gate: llm=%s task=%s threshold=%.3f "
            "max_sim=%.3f -> admit=%s",
            llm_core,
            task_type,
            threshold,
            max_sim,
            admit,
        )
        return admit

    def _resolve_llm_core(self, query) -> str:
        """Resolve the run's model for gate context (Subtask 4).

        Resolution order:
          1. ``query.params["llm_core"]`` (or ``params["metadata"]
             ["llm_core"]``) — the run's model-under-test carried on the
             write/retrieve request. This is what lets profile/task
             writes (which never trigger ``sync_llm_from_query``) resolve
             the real model instead of ``"unknown"``.
          2. ``self._latest_llm_core`` — the last model synced from a
             chat ``LLMQuery`` (today's behavior; still authoritative for
             the assistant chat + conversation-extract path).
          3. ``"unknown"`` — with a WARNING logged AT MOST ONCE PER
             user_id, so a run missing the identifier is visible without
             log spam.

        Never raises. Pure lookup; does not mutate gate state (only the
        one-time warn set).
        """
        params = getattr(query, "params", {}) or {}
        meta = params.get("metadata", {}) or {}
        # 1. explicit request param (top-level or in metadata)
        req = params.get("llm_core") or meta.get("llm_core")
        if req:
            return str(req)
        # 2. synced chat model
        synced = getattr(self, "_latest_llm_core", "unknown")
        if synced and synced != "unknown":
            return str(synced)
        # 3. unknown — warn once per user
        uid = params.get("user_id") or meta.get("user_id") or "<none>"
        warned = getattr(self, "_llm_core_warned_users", None)
        if warned is not None and uid not in warned:
            warned.add(uid)
            logger.warning(
                "No llm_core resolvable for a gated memory op "
                "(user_id=%s); defaulting to 'unknown'. Per-model "
                "thresholds will NOT apply to this op. Pass llm_core in "
                "the request params to fix.",
                uid,
            )
        return "unknown"

    def _retrieval_context(self, query) -> "tuple[str, str]":
        """Return the ``(llm_core, task_type)`` context for a
        retrieval decision.

        ``llm_core`` is resolved via ``_resolve_llm_core`` (request
        param → synced chat model → ``"unknown"`` with a once-per-user
        WARNING). ``task_type`` is taken from ``query.params`` metadata's
        ``memory_type`` when present, else "".
        """
        llm_core = self._resolve_llm_core(query)
        params = getattr(query, "params", {}) or {}
        meta = params.get("metadata", {}) or {}
        task_type = (
            params.get("memory_type")
            or meta.get("memory_type")
            or ""
        )
        return llm_core, task_type

    @staticmethod
    def _pairwise_cosine(a: str, b: str) -> float:
        """Cosine similarity between two texts, in [0, 1]-ish.

        Uses the same SentenceTransformer family as the in-house
        retriever. The model is loaded lazily and cached on the class
        so the redundancy check adds no import/startup cost when the
        adaptive policy is disabled. Returns 0.0 on any failure (treat
        as non-redundant / keep both).
        """
        try:
            model = MemoryManager._get_redundancy_model()
            import numpy as _np
            embs = model.encode([a, b])
            v1, v2 = embs[0], embs[1]
            denom = (
                float(_np.linalg.norm(v1))
                * float(_np.linalg.norm(v2))
            )
            if denom == 0.0:
                return 0.0
            return float(_np.dot(v1, v2) / denom)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "redundancy pairwise sim failed (%s); "
                "treating as non-redundant",
                e,
            )
            return 0.0

    @classmethod
    def _get_redundancy_model(cls):
        """Lazily construct and cache the redundancy embedding model.

        Loaded only when the adaptive policy's redundancy filter runs,
        so the frozen baseline never pays for it.
        """
        model = getattr(cls, "_redundancy_model", None)
        if model is None:
            from sentence_transformers import SentenceTransformer
            model = SentenceTransformer("all-MiniLM-L6-v2")
            cls._redundancy_model = model
        return model

    @staticmethod
    def _trace_result_id(r):
        """memory_id/owner/type/similarity of a result dict, for trace."""
        if not isinstance(r, dict):
            return (None, None, None, None)
        meta = r.get("metadata") or {}
        mid = r.get("memory_id") or r.get("id")
        owner = r.get("owner_agent") or meta.get("owner_agent")
        mtype = r.get("memory_type") or meta.get("memory_type")
        sim = r.get("similarity")
        return (mid, owner, mtype, sim)

    def _trace_gate_call(
        self, query, decision_key_kind, trial_id, llm_core, task_type,
        sim_arm, sim_threshold, red_arm, red_threshold,
        search_results, kept, deduped,
    ):
        """Emit the opt-in gate-call trace (Subtask 12). Called ONLY when
        ``_gate_trace_enabled``; must have NO effect on returned results
        or bandit state. Recomputing pairwise cosine here is
        side-effect-free (reads the cached redundancy model).
        """
        caller_kind = (
            "injector" if decision_key_kind == "injector" else "syscall"
        )
        params = getattr(query, "params", {}) or {}
        agent = params.get("agent_name")
        user_id = params.get("user_id")
        # per-(user_id) gate-call counter (trace-only state)
        if not hasattr(self, "_gate_trace_counters"):
            self._gate_trace_counters = {}
        n = self._gate_trace_counters.get(user_id, 0) + 1
        self._gate_trace_counters[user_id] = n
        kept_ids = {id(r) for r in kept}
        deduped_ids = {id(r) for r in deduped}
        fail_open = bool(search_results) and (
            len(kept) == len(search_results)
        ) and (
            # heuristic: full pass-through where the sim gate would drop
            any(
                isinstance(r, dict)
                and r.get("similarity") is not None
                and float(r.get("similarity")) < sim_threshold
                for r in search_results
            )
        )
        wipeout = bool(search_results) and not kept
        logger.info(
            "GATE_TRACE call#%d caller=%s agent=%s user_id=%s "
            "trial_id=%s llm=%s task=%s sim_arm=%d sim_thr=%.3f "
            "red_arm=%d red_thr=%.3f candidates=%d after_sim=%d "
            "after_red=%d fail_open=%s wipeout=%s",
            n, caller_kind, agent, user_id, trial_id, llm_core,
            task_type, sim_arm, sim_threshold, red_arm, red_threshold,
            len(search_results), len(kept), len(deduped),
            fail_open, wipeout,
        )
        # per-candidate similarity keep/drop
        for r in search_results:
            mid, owner, mtype, sim = self._trace_result_id(r)
            logger.info(
                "GATE_TRACE call#%d sim_candidate id=%s owner=%s "
                "type=%s similarity=%s kept=%s",
                n, mid, owner, mtype,
                (f"{float(sim):.4f}" if sim is not None else "None"),
                id(r) in kept_ids,
            )
        # per-pair redundancy decisions (mirror _dedupe_by_redundancy)
        survivors = []
        for r in kept:
            mid, _, _, _ = self._trace_result_id(r)
            content = r.get("content", "") if isinstance(r, dict) else ""
            dropped = False
            for ex in survivors:
                ex_r, ex_content = ex
                ex_mid, _, _, _ = self._trace_result_id(ex_r)
                if content and ex_content:
                    cos = self._pairwise_cosine(content, ex_content)
                    if cos > red_threshold:
                        logger.info(
                            "GATE_TRACE call#%d red_pair id=%s vs "
                            "kept_id=%s cosine=%.4f drop=%s",
                            n, mid, ex_mid, cos, True,
                        )
                        dropped = True
                        break
                    else:
                        logger.info(
                            "GATE_TRACE call#%d red_pair id=%s vs "
                            "kept_id=%s cosine=%.4f drop=%s",
                            n, mid, ex_mid, cos, False,
                        )
            if not dropped:
                survivors.append((r, content))

    def _apply_retrieval_policy(
        self, search_results: list, query, record_decisions: bool = True,
        decision_key_kind: str = "syscall",
    ) -> list:
        """Filter retrieval results via the similarity + redundancy
        bandits, and (optionally) record per-memory decisions for reward.

        Two sequential gates (only called when adaptive is enabled):

        1. **similarity_threshold** — drop any result whose
           ``similarity`` to the query is *below* the bandit's chosen
           threshold (not relevant enough). Results with no similarity
           value are kept (fail-open, mirroring the ContextInjector's
           relevance handling).
        2. **redundancy_threshold** — walk the surviving results in
           their existing (relevance-ranked) order and drop any whose
           pairwise similarity to an already-kept result *exceeds* the
           bandit's chosen threshold (near-duplicate). The earlier
           (higher-ranked) result is kept.

        Ordering of survivors is preserved. Each surviving memory_id
        records both the similarity and redundancy decisions so
        report_reward can update both bandits.

        Args:
            search_results: The provider's result dicts (each may have
                ``content``, ``memory_id``/``id``, ``similarity``).
            query: The MemoryQuery (for context + user scope).
            record_decisions: When True, record the similarity/redundancy
                arm choices in ``_pending_reward_decisions`` so a later
                ``report_reward`` can attribute reward to them. When
                False, the gate still SELECTS thresholds and FILTERS
                results but records NOTHING. The syscall path
                (``address_request``) now passes False unconditionally —
                syscall-path retrievals are benchmark instrumentation and
                are NOT reward-eligible (blast-radius check, Subtask 7).
                The ContextInjector reward-eligible call passes True.
            decision_key_kind: Closed set ``{"syscall", "injector"}``.
                Selects the ``_pending_reward_decisions`` key namespace
                when ``record_decisions`` is True:
                - ``"syscall"`` (default): legacy keying — ``__empty__{tid}``
                  when a trial_id is present, else the first survivor's
                  memory_id. Keeps the syscall path byte-identical.
                - ``"injector"``: record under ``__injector__{tid}``
                  UNCONDITIONALLY when a trial_id is present (never the
                  first-survivor fallback), so an emptied injector set is
                  still penalized. The injector path uses this.
                Ignored when ``record_decisions`` is False.

        Returns:
            The filtered list of result dicts (subset, same order).
        """
        if decision_key_kind not in ("syscall", "injector"):
            raise ValueError(
                f"invalid decision_key_kind: {decision_key_kind!r} "
                "(must be 'syscall' or 'injector')"
            )
        trial_id = self._extract_trial_id(query)
        # Empty-input short-circuit. Normally there is nothing to gate,
        # so return immediately. EXCEPTION: the injector reward-eligible
        # path (record_decisions + "injector" + a trial_id) must STILL
        # record a decision on a zero-candidate trial, so the emptying/
        # empty case is penalized like any other — this is the fix for
        # the "empty retrieval records nothing" gap (Subtask 7). In that
        # one case we fall through: the similarity/redundancy filters are
        # no-ops on an empty list (empty stays empty), and the recording
        # block at the end keys the decision under __injector__{tid}.
        _injector_empty_record = (
            record_decisions
            and decision_key_kind == "injector"
            and trial_id is not None
        )
        if not search_results and not _injector_empty_record:
            return search_results

        llm_core, task_type = self._retrieval_context(query)

        # --- Gate 1: similarity threshold ---
        sim_threshold, sim_arm, sim_ctx = (
            self.policy.select_threshold(
                "similarity_threshold", llm_core, task_type
            )
        )
        # fail_open: read of existing state at SELECT time — whether the
        # selected arm is still inside its bootstrap window (arm_updates
        # < BOOTSTRAP_MIN_UPDATES), i.e. a total wipeout this trial would
        # be KEPT rather than honored (Subtask 14). No new logic; mirrors
        # the condition the fail-open below keys on. Computed here (pre-
        # filter) so its meaning is unchanged; the select event itself is
        # now EMITTED AFTER the fail-open branch (Subtask 18c) so it can
        # additionally carry the OUTCOME ``wipeout_kept`` fact.
        _sim_fail_open = (
            self.policy.arm_update_count(
                "similarity_threshold", sim_arm
            )
            < self.BOOTSTRAP_MIN_UPDATES
        )
        kept = self._filter_by_similarity(
            search_results, sim_threshold
        )
        # Bootstrap-only fail-open (adaptive path ONLY). If the
        # similarity gate would drop EVERY row of a non-empty set AND
        # the SELECTED arm has not yet received enough reward updates to
        # trust its rejection, keep the full set so ≥1 creditable id
        # still flows to report_reward. Without this, an over-aggressive
        # arm empties the retrieval -> the harness reports an empty
        # memory_ids_involved -> report_reward credits nothing -> that
        # arm never gets validated: a self-reinforcing trap that starves
        # its own learning.
        #
        # Gated PER ARM (``arm_update_count(sim_arm)``), NOT on the
        # whole-bandit total. The wipeout decision was made by the
        # specific arm ``sim_arm`` selected this trial, and reward
        # attribution is per-arm (see the decision recorded below), so
        # the arm that made the call is the one whose evidence must be
        # checked. A whole-bandit counter would wrongly turn the
        # fail-open OFF for a never-tested arm the moment any *sibling*
        # arm got its first reward — and because LinUCB's optimism keeps
        # selecting untested arms, that reopens the trap for every arm
        # past the first. Once THIS arm has been rewarded
        # (``>= BOOTSTRAP_MIN_UPDATES``), its strict rejection (e.g. a
        # converged 0.90) is trusted and may empty the set again,
        # restoring the gate's ceiling. The static (kernel_shared_tuned)
        # path never reaches this branch (it calls _filter_by_similarity
        # directly), so its deliberately-strict thresholds are honored
        # unchanged.
        # P1-A V3 (Subtask 18c): whether the fail-open ACTUALLY fired
        # this trial — i.e. the similarity gate would have dropped EVERY
        # row (a total wipeout) but the set was KEPT because the selected
        # arm is still bootstrapping. This is a real-outcome flag set
        # ONLY in the kept-wipeout branch below; it is NOT the select-time
        # bootstrap condition (an arm can be bootstrapping on a trial
        # that keeps rows normally, which is NOT a fail-open). The V3
        # guard keys credit-suppression on THIS flag, not on the arm's
        # update count (see the recording block below and DESIGN_S15
        # addendum). ``fail_open`` on the select event keeps its original
        # select-time meaning; this is a distinct, additive signal.
        sim_wipeout_kept = False
        if search_results and not kept:
            arm_updates = self.policy.arm_update_count(
                "similarity_threshold", sim_arm
            )
            if arm_updates < self.BOOTSTRAP_MIN_UPDATES:
                logger.info(
                    "retrieve gate: similarity_threshold=%.3f (arm %d) "
                    "would drop all %d result(s) but this arm is still "
                    "bootstrapping (arm_updates=%d < %d); failing open "
                    "to avoid starving the reward loop",
                    sim_threshold,
                    sim_arm,
                    len(search_results),
                    arm_updates,
                    self.BOOTSTRAP_MIN_UPDATES,
                )
                kept = list(search_results)
                sim_wipeout_kept = True
            else:
                logger.info(
                    "retrieve gate: similarity_threshold=%.3f (arm %d) "
                    "dropped all %d result(s); honoring converged arm "
                    "(arm_updates=%d >= %d)",
                    sim_threshold,
                    sim_arm,
                    len(search_results),
                    arm_updates,
                    self.BOOTSTRAP_MIN_UPDATES,
                )
        # Similarity select event, emitted AFTER the fail-open branch
        # (Subtask 18c) so it carries both the select-time ``fail_open``
        # (unchanged meaning) and the OUTCOME ``wipeout_kept`` fact. The
        # selected (value, arm, ctx) are unchanged from selection time.
        if getattr(self, "policy_logger", None):
            self.policy_logger.log_select(
                trial_id, "similarity_threshold", "similarity",
                sim_threshold, sim_arm, llm_core, task_type, sim_ctx,
                fail_open=_sim_fail_open,
                wipeout_kept=sim_wipeout_kept,
            )
        logger.info(
            "retrieve gate: similarity_threshold=%.3f kept %d/%d",
            sim_threshold,
            len(kept),
            len(search_results),
        )
        # --- Gate 2: redundancy threshold ---
        red_threshold, red_arm, red_ctx = (
            self.policy.select_threshold(
                "redundancy_threshold", llm_core, task_type
            )
        )
        if getattr(self, "policy_logger", None):
            # fail_open: same select-time state read as the similarity
            # gate — whether the selected redundancy arm is still inside
            # its bootstrap window (arm_updates < BOOTSTRAP_MIN_UPDATES)
            # (Subtask 14). Recorded for schema symmetry; the redundancy
            # gate itself has no wipeout fail-open branch, so this field
            # is informational (a read of arm state), not a driver of
            # behavior.
            _red_fail_open = (
                self.policy.arm_update_count(
                    "redundancy_threshold", red_arm
                )
                < self.BOOTSTRAP_MIN_UPDATES
            )
            self.policy_logger.log_select(
                trial_id, "redundancy_threshold", "redundancy",
                red_threshold, red_arm, llm_core, task_type, red_ctx,
                fail_open=_red_fail_open,
            )
        deduped = self._dedupe_by_redundancy(kept, red_threshold)
        logger.info(
            "retrieve gate: redundancy_threshold=%.3f kept %d/%d",
            red_threshold,
            len(deduped),
            len(kept),
        )
        # --- Opt-in gate-call TRACE (Subtask 12; purely additive) ---
        if getattr(self, "_gate_trace_enabled", False):
            self._trace_gate_call(
                query=query,
                decision_key_kind=decision_key_kind,
                trial_id=trial_id,
                llm_core=llm_core,
                task_type=task_type,
                sim_arm=sim_arm,
                sim_threshold=sim_threshold,
                red_arm=red_arm,
                red_threshold=red_threshold,
                search_results=search_results,
                kept=kept,
                deduped=deduped,
            )
        # --- Record ONE reward decision per arm per trial ---
        # Both retrieve gates (similarity, redundancy) fired exactly
        # once this trial, so each contributes exactly ONE decision —
        # regardless of how many memories survived. Recording once per
        # arm (rather than once per surviving memory, as the original
        # code did) removes an equal-split *dilution asymmetry*: with
        # per-memory recording, a trial that kept K memories logged 2*K
        # decisions and report_reward's equal split gave each arm only
        # reward/(2K), while an empty trial logged 1 decision and gave
        # its arm the full reward — so an arm that EMPTIED retrieval
        # earned MORE reward-per-update than an arm that kept memories,
        # inverting the intended signal (surfaced in verification).
        # One decision per arm makes reward-per-update independent of
        # the surviving-memory count, so emptying vs. keeping is
        # compared on equal footing.
        #
        # NOTE (paper limitations): the per-memory dilution this removes
        # was a PRE-EXISTING property of equal-split attribution, not
        # introduced by the empty-retrieval credit fix. Redesigning
        # equal-split itself (e.g. content-weighted credit) is out of
        # scope; this only de-duplicates decisions per arm.
        #
        # Choose ONE key for this trial's retrieve decisions:
        #   - the trial-scoped synthetic key when a ``trial_id`` exists
        #     (the harness always supplies one). This keys the empty and
        #     non-empty cases IDENTICALLY, so ``report_reward`` finds the
        #     decision via its trial_id replay regardless of whether any
        #     memory survived — the symmetry that makes emptying vs.
        #     keeping directly comparable.
        #   - otherwise fall back to the first surviving memory_id, so a
        #     caller that reports rewards purely via
        #     ``memory_ids_involved`` (no trial_id) still gets the arm
        #     credited (preserving the pre-revision reward path for
        #     non-harness callers). If there is neither a trial_id nor a
        #     survivor (empty retrieval with no trial_id) there is
        #     nothing to key on, so skip — no worse than the pre-adaptive
        #     baseline.
        # Either way, record AT MOST ONE decision per arm per trial (see
        # the dilution note above): the similarity and redundancy gates
        # each fired exactly once, independent of the surviving-memory
        # count. The add-path novelty decision is unaffected — it is
        # still keyed by its real memory_id and replayed via
        # ``memory_ids_involved``.
        # Filter-only callers select and filter but must NOT become
        # reward-eligible: skip all recording. Key namespace is chosen by
        # ``decision_key_kind``:
        #   - "syscall": legacy keying (__empty__{tid} or first-survivor).
        #   - "injector": __injector__{tid} UNCONDITIONALLY when trial_id
        #     is present, so an emptied injector set is still penalized
        #     (the injector-side analog of __empty__). No first-survivor
        #     fallback — a live chat turn with no trial_id records nothing.
        if record_decisions:
            reward_key = None
            if decision_key_kind == "injector":
                if trial_id is not None:
                    reward_key = self._injector_reward_key(trial_id)
            else:  # "syscall" (legacy keying, byte-identical)
                if trial_id is not None:
                    reward_key = self._empty_reward_key(trial_id)
                elif deduped:
                    first = deduped[0]
                    if isinstance(first, dict):
                        reward_key = (
                            first.get("memory_id") or first.get("id")
                        )
            if reward_key is not None:
                # P1-A V3 (Subtask 18c) — supersedes the S16 shipped
                # guard. The S16 guard SUPPRESSED the similarity decision
                # whenever the selected arm was still bootstrapping
                # (select-time ``arm_update_count < BOOTSTRAP_MIN_UPDATES``).
                # That was broader than intended (it fired on every
                # bootstrapping-arm trial, wipeout or not) and created a
                # total cold-start DEADLOCK: a cold similarity arm's
                # decision was suppressed on every trial, so it never
                # reached its first update and the bandit pinned to arm 0
                # (S18a/S18b: V1 histogram {0:400}, 0 updates).
                #
                # V3 instead ALWAYS records the similarity decision, but
                # marks the kept-wipeout case as a COUNTERFACTUAL. A
                # kept-wipeout (``sim_wipeout_kept`` — the fail-open
                # actually fired: this arm's own choice was to empty the
                # set, overridden only to avoid starving the loop) is
                # recorded with a 5th tuple element ``True``;
                # ``report_reward`` Pass 2 then applies reward 0.0 to it
                # (the arm earns nothing for a filter that never ran) —
                # the mis-attribution the guard exists to prevent, without
                # suppressing the record. A non-wipeout trial records with
                # the marker ``False`` and is replayed with the real split
                # reward. The credit is NEVER applied inline; it is always
                # deferred to ``report_reward`` (so no report_reward for a
                # trial ⇒ no bandit change; audit/record_decisions=False
                # ⇒ no record at all). The marker is the 5th element, so
                # ``report_reward``'s slicing invariant is preserved:
                # decisions are read via ``[:3]`` and ``[3]``; novelty
                # decisions carry max_sim/threshold/forced/decisive at
                # [4..7]; similarity/redundancy decisions carry the
                # counterfactual bool at [4] (redundancy always False).
                # The REDUNDANCY decision is unchanged (never a
                # counterfactual — redundancy has no fail-open branch,
                # DESIGN_S15 §1.1); it is recorded with marker False.
                self._record_decision(
                    reward_key,
                    (
                        "similarity_threshold",
                        sim_arm,
                        sim_ctx,
                        trial_id,
                        bool(sim_wipeout_kept),
                    ),
                )
                self._record_decision(
                    reward_key,
                    (
                        "redundancy_threshold",
                        red_arm,
                        red_ctx,
                        trial_id,
                        False,
                    ),
                )

        return deduped

    @staticmethod
    def _filter_by_similarity(
        search_results: list, threshold: float
    ) -> list:
        """Drop results whose query ``similarity`` is below *threshold*.

        Shared by the adaptive and static retrieve paths (Gate 1). A
        result with no ``similarity`` value is kept (fail-open,
        mirroring the ContextInjector's relevance handling). Ordering
        is preserved.

        This helper does NOT special-case a total wipeout: if the
        threshold drops every row, it returns ``[]``. That strict
        behavior is correct for a *converged* / *tuned* threshold that
        deliberately rejects everything, and it is what the static
        (``kernel_shared_tuned``) path expects. The adaptive path
        layers a *bootstrap-only* fail-open on top of this in
        ``_apply_retrieval_policy`` — gated on the bandit not yet having
        received reward updates — so an under-informed arm-0 threshold
        cannot permanently starve its own learning while a converged
        arm can still reject everything. Keeping the total-wipeout
        policy out of this shared helper is deliberate: it is the reason
        the static path is untouched.
        """
        kept = []
        for r in search_results:
            sim = r.get("similarity") if isinstance(r, dict) else None
            if sim is None or float(sim) >= threshold:
                kept.append(r)
        return kept

    def _dedupe_by_redundancy(
        self, results: list, threshold: float
    ) -> list:
        """Drop near-duplicate results above the redundancy *threshold*.

        Shared by the adaptive and static retrieve paths (Gate 2).
        Walks *results* in their existing (relevance-ranked) order and
        drops any whose pairwise cosine similarity to an already-kept
        result exceeds *threshold*; the earlier (higher-ranked) result
        is kept. Ordering of survivors is preserved.
        """
        deduped = []
        for r in results:
            content = (
                r.get("content", "") if isinstance(r, dict) else ""
            )
            is_redundant = False
            for existing in deduped:
                ex_content = (
                    existing.get("content", "")
                    if isinstance(existing, dict)
                    else ""
                )
                if (
                    content
                    and ex_content
                    and self._pairwise_cosine(content, ex_content)
                    > threshold
                ):
                    is_redundant = True
                    break
            if not is_redundant:
                deduped.append(r)
        return deduped

    def _apply_static_retrieval_policy(
        self, search_results: list, query
    ) -> list:
        """Static-path retrieve gates: similarity + redundancy filter.

        Mirrors ``_apply_retrieval_policy`` exactly (same
        ``_filter_by_similarity`` then ``_dedupe_by_redundancy``
        mechanics, same ordering guarantees) but sources both
        thresholds from ``resolve_threshold`` over the configured
        ``static_thresholds.*`` blocks instead of the bandits. Records
        **no** pending reward decisions and touches no bandit state.

        Only called when ``self._static_thresholds_enabled`` is True
        (and, by precedence, ``self._adaptive_enabled`` is False).
        """
        if not search_results:
            return search_results

        from aios.memory.static_thresholds import resolve_threshold

        llm_core, task_type = self._retrieval_context(query)

        # --- Gate 1: similarity threshold ---
        sim_threshold = resolve_threshold(
            self._static_thresholds_config["similarity_threshold"],
            llm_core,
            task_type,
        )
        kept = self._filter_by_similarity(
            search_results, sim_threshold
        )
        logger.info(
            "static retrieve gate: similarity_threshold=%.3f "
            "kept %d/%d",
            sim_threshold,
            len(kept),
            len(search_results),
        )

        # --- Gate 2: redundancy threshold ---
        red_threshold = resolve_threshold(
            self._static_thresholds_config["redundancy_threshold"],
            llm_core,
            task_type,
        )
        deduped = self._dedupe_by_redundancy(kept, red_threshold)
        logger.info(
            "static retrieve gate: redundancy_threshold=%.3f "
            "kept %d/%d",
            red_threshold,
            len(deduped),
            len(kept),
        )
        return deduped

    def address_request(self, memory_syscall) -> MemoryResponse:
        """
        Process an agent's memory request.
        
        Routes the memory syscall to the appropriate provider method based
        on the operation type specified in the syscall's query.
        
        Args:
            memory_syscall: Memory syscall object containing the operation
                           and parameters
        
        Returns:
            MemoryResponse containing the result of the operation
        
        Raises:
            TypeError: If memory_syscall is not a MemorySyscall
            ValueError: If the operation type is invalid
        """
        # Import here to avoid circular dependency
        from aios.syscall.memory import MemorySyscall
        
        if not isinstance(memory_syscall, MemorySyscall):
            raise TypeError(f"Expected MemorySyscall, got {type(memory_syscall)}")
        
        query = memory_syscall.query
        operation_type = query.operation_type
        
        if operation_type == "report_reward":
            # Reverse-direction syscall: a completed trial's judge
            # reward flowing back into the kernel. Delegates to the
            # stub handler (bandit routing arrives in a later
            # subtask). Fields come directly off the ReportRewardQuery
            # schema (not query.params, unlike MemoryQuery).
            from aios.memory.schemas import ReportRewardResponse
            try:
                self.report_reward(
                    query.memory_ids_involved,
                    query.reward_value,
                    query.trial_metadata,
                )
                return ReportRewardResponse(success=True)
            except Exception as e:  # pragma: no cover - defensive
                return ReportRewardResponse(
                    success=False, error=str(e)
                )
        
        if operation_type == "add_memory":
            memory_note = self._analyze_query_to_memory(query)
            # Ensure metadata has a user_id so the memory is
            # scoped properly in Mem0's ChromaDB.  When the SDK
            # caller didn't provide an explicit user_id, fall
            # back to the requesting agent's name — this keeps
            # add and retrieve consistent (both scope to
            # agent_name by default).
            if memory_note.metadata is None:
                memory_note.metadata = {}
            if not memory_note.metadata.get("user_id"):
                memory_note.metadata["user_id"] = (
                    memory_syscall.agent_name
                )
            # Track user_id for cross-agent discovery.
            uid = (memory_note.metadata or {}).get("user_id")
            logger.info(
                "add_memory: agent=%s, uid_from_metadata=%s, "
                "latest_user_id=%s, known=%s",
                memory_syscall.agent_name,
                uid,
                self.latest_user_id,
                self.known_user_ids,
            )
            if uid and uid != memory_syscall.agent_name:
                self._register_user_id(uid)
                logger.info(
                    "Registered user_id=%s (latest=%s, "
                    "known=%s)",
                    uid,
                    self.latest_user_id,
                    self.known_user_ids,
                )
            # Drain the per-user write barrier on commit (or
            # failure / exception) so any retrieval scoped to the
            # same ``user_id`` waiting on this write's ``seq_no``
            # is released. ``barrier_seq`` is stamped on the
            # syscall by ``SyscallExecutor`` (task 6); when absent
            # (e.g., a direct call from a test that bypasses the
            # executor), the sentinel ``0`` makes ``release`` a
            # no-op so the fast path stays free.
            barrier_seq = getattr(memory_syscall, "barrier_seq", 0)
            barrier_user_id = memory_note.metadata.get("user_id")

            # Adaptive novelty gate (opt-in). When enabled, the
            # novelty-threshold bandit decides how novel a candidate
            # must be to be admitted. When disabled, this block is
            # skipped entirely and the write proceeds unconditionally
            # exactly as before (frozen baseline).
            novelty_decision = None
            # ``_adaptive_gate_active`` combines the adaptive flag with
            # the native-mode bypass (native mode skips all gates
            # regardless of flags). ``getattr`` defaults inside the
            # helper keep managers constructed via ``__new__`` (tests
            # that bypass ``__init__``) on the frozen baseline.
            if self._adaptive_gate_active():
                admit, novelty_decision = self._novelty_gate_admits(
                    memory_note, barrier_user_id, query
                )
                if not admit:
                    # Rejected as not novel enough. Do NOT write, but
                    # release the barrier so any retrieval waiting on
                    # this write's seq_no is not stranded. Return a
                    # success response with no memory_id (nothing was
                    # persisted).
                    #
                    # Reward the reject decision INLINE with the fixed
                    # reject reward (Subtask 3): a reject has no future
                    # trial outcome and no memory_id to defer against, so
                    # the bandit learns from its most common outcome
                    # immediately. This is ADDITIVE to the admit path —
                    # admits still record under their memory_id and earn
                    # the trial reward if later retrieved.
                    self._reward_novelty_reject(
                        novelty_decision,
                        self._note_task_type(memory_note),
                    )
                    self.barrier.release(
                        barrier_user_id, barrier_seq, success=True
                    )
                    logger.info(
                        "add_memory: novelty gate REJECTED "
                        "candidate (user_id=%s); not written",
                        barrier_user_id,
                    )
                    return MemoryResponse(
                        success=True, memory_id=None
                    )
            # Static (fixed/tuned) novelty gate — the non-learning
            # variant. Checked only when adaptive is OFF (adaptive wins
            # if both flags are somehow true, per the documented
            # precedence). Same admit/reject mechanics as above but the
            # threshold comes from resolve_threshold, and NO reward
            # decision is recorded (static path is disjoint from the
            # bandit reward loop).
            elif self._static_gate_active():
                if not self._static_novelty_gate_admits(
                    memory_note, barrier_user_id, query
                ):
                    self.barrier.release(
                        barrier_user_id, barrier_seq, success=True
                    )
                    logger.info(
                        "add_memory: STATIC novelty gate REJECTED "
                        "candidate (user_id=%s); not written",
                        barrier_user_id,
                    )
                    return MemoryResponse(
                        success=True, memory_id=None
                    )

            resp = None
            try:
                with open("/tmp/per_user_proof.txt", "a") as _f:
                    _f.write(
                        f"provider type={type(self.provider).__name__} "
                        f"module={type(self.provider).__module__}\n"
                    )
                resp = self.provider.add_memory(memory_note)
                # Native-mode: surface the extraction-LLM token usage the
                # provider captured for THIS add on the syscall, so
                # _execute_syscall can forward it as
                # ``extraction_token_usage``. None in kernel mode.
                _extraction_usage = getattr(
                    self.provider, "_last_extraction_usage", None
                )
                if _extraction_usage is not None and hasattr(
                    memory_syscall, "set_extraction_token_usage"
                ):
                    memory_syscall.set_extraction_token_usage(
                        _extraction_usage
                    )
                    # Clear so the next add on this provider doesn't
                    # re-surface a stale value.
                    self.provider._last_extraction_usage = None
                logger.info(
                    "[MEM0_DEBUG] add_memory result: "
                    "user_id=%s, success=%s, memory_id=%s, "
                    "error=%s",
                    barrier_user_id,
                    getattr(resp, "success", "?"),
                    getattr(resp, "memory_id", "?"),
                    getattr(resp, "error", None),
                )
                # Record the adaptive decision against the written
                # memory_id so a future report_reward can attribute
                # the reward to the exact (bandit, arm, context).
                if (
                    novelty_decision is not None
                    and resp is not None
                    and getattr(resp, "success", False)
                ):
                    mem_id = getattr(resp, "memory_id", None)
                    if mem_id:
                        self._record_decision(
                            mem_id, novelty_decision
                        )
                        logger.debug(
                            "Recorded novelty decision for "
                            "memory_id=%s: %s",
                            mem_id,
                            novelty_decision,
                        )
                        # Opt-in write-side TRACE (Subtask 12).
                        # forced recomputed from the decision tuple:
                        # admitted despite max_sim >= threshold means the
                        # bootstrap fail-open forced it (the arm's
                        # threshold would have rejected).
                        if getattr(
                            self, "_gate_trace_enabled", False
                        ):
                            _ms = (
                                novelty_decision[4]
                                if len(novelty_decision) > 4
                                else None
                            )
                            _thr = (
                                novelty_decision[5]
                                if len(novelty_decision) > 5
                                else None
                            )
                            _forced = (
                                _ms is not None
                                and _thr is not None
                                and _ms >= _thr
                            )
                            logger.info(
                                "WRITE_TRACE recorded memory_id=%s "
                                "memory_type=%s arm=%d forced=%s",
                                mem_id,
                                self._note_task_type(memory_note),
                                novelty_decision[1],
                                _forced,
                            )
                return resp
            finally:
                # ``finally`` guarantees waiters are notified even
                # if the provider raised; failed writes still
                # release waiters so a provider error does not
                # strand retrievals.
                success = bool(
                    resp and getattr(resp, "success", False)
                )
                self.barrier.release(
                    barrier_user_id, barrier_seq, success=success
                )
        
        elif operation_type == "remove_memory":
            return self.provider.remove_memory(query.params["memory_id"])
        
        elif operation_type == "update_memory":
            memory_note = self._analyze_query_to_memory(query)
            return self.provider.update_memory(memory_note)
        
        elif operation_type == "get_memory":
            return self.provider.get_memory(query.params["memory_id"])
        
        elif operation_type == "retrieve_memory":
            query.params["agent_name"] = memory_syscall.agent_name
            if not query.params.get("user_id"):
                logger.warning(
                    "retrieve_memory called without request-scoped "
                    "user_id; skipping latest_user_id fallback to "
                    "avoid cross-user contamination (agent=%s)",
                    memory_syscall.agent_name,
                )
            # Wait for any accepted-but-uncommitted ``create_memory``
            # writes scoped to the same ``user_id`` and stamped at or
            # below ``barrier_snapshot`` to drain before serving this
            # retrieval. ``barrier_snapshot`` is stamped on the syscall
            # by ``SyscallExecutor`` (task 6); when absent (sentinel
            # ``0``) or when no ``user_id`` was supplied, skip the
            # wait entirely so the fast path stays free.
            # Provider-type guard (task 5.5): InHouseProvider and
            # ZepProvider commit synchronously and MUST NOT consult
            # the barrier (Clause 3.5).
            barrier_snapshot = getattr(
                memory_syscall, "barrier_snapshot", 0
            )
            barrier_user_id = query.params.get("user_id")
            if (
                barrier_snapshot
                and barrier_user_id
                and self._provider_supports_barrier()
            ):
                self.barrier.wait_until_drained(
                    barrier_user_id, barrier_snapshot
                )
            resp = self.provider.retrieve_memory(query)
            logger.info(
                "[MEM0_DEBUG] retrieve_memory result: "
                "user_id=%s, success=%s, result_count=%d",
                query.params.get("user_id"),
                getattr(resp, "success", "?"),
                len(getattr(resp, "search_results", None) or []),
            )
            # Adaptive retrieval gates (opt-in). When enabled, filter
            # results via the similarity + redundancy bandits before
            # returning. When disabled, this block is skipped and the
            # provider's results are returned unchanged (frozen
            # baseline). Only applied to successful responses that
            # carry search_results.
            if (
                self._adaptive_gate_active()
                and getattr(resp, "success", False)
                and getattr(resp, "search_results", None)
            ):
                # Syscall-path retrievals are benchmark instrumentation
                # (audit probe + SDK-agent search_memories) whose output
                # never reaches the assistant's judged content — so they
                # are NOT reward-eligible (blast-radius check, Subtask 7):
                # the sole reward-eligible retrieve gate is the
                # ContextInjector, which bypasses address_request. The
                # gate still FILTERS here; it just records nothing.
                resp.search_results = self._apply_retrieval_policy(
                    resp.search_results, query, record_decisions=False
                )
            # Static (fixed/tuned) retrieve gates — the non-learning
            # variant. Checked only when adaptive is OFF (adaptive wins
            # if both flags are somehow true, per the documented
            # precedence). Same similarity + redundancy filter
            # mechanics; thresholds from resolve_threshold; no bandit
            # state touched.
            elif (
                self._static_gate_active()
                and getattr(resp, "success", False)
                and getattr(resp, "search_results", None)
            ):
                resp.search_results = (
                    self._apply_static_retrieval_policy(
                        resp.search_results, query
                    )
                )
            return resp
        
        elif operation_type == "retrieve_memory_raw":
            query.params["agent_name"] = memory_syscall.agent_name
            if not query.params.get("user_id"):
                logger.warning(
                    "retrieve_memory_raw called without request-scoped "
                    "user_id; skipping latest_user_id fallback to "
                    "avoid cross-user contamination (agent=%s)",
                    memory_syscall.agent_name,
                )
            # See ``retrieve_memory`` above -- same barrier wait
            # contract for the raw-retrieval path, including the
            # provider-type guard from task 5.5.
            barrier_snapshot = getattr(
                memory_syscall, "barrier_snapshot", 0
            )
            barrier_user_id = query.params.get("user_id")
            if (
                barrier_snapshot
                and barrier_user_id
                and self._provider_supports_barrier()
            ):
                self.barrier.wait_until_drained(
                    barrier_user_id, barrier_snapshot
                )
            return self.provider.retrieve_memory_raw(query)
        
        else:
            raise ValueError(f"Invalid operation: {operation_type}")
    
    def close(self) -> None:
        """
        Clean up resources.
        
        Delegates to the provider's close method to release any held resources.
        """
        if self.provider:
            self.provider.close()

    def sync_llm_from_query(
        self,
        llms: "list[dict] | None",
    ) -> None:
        """Propagate the agent's runtime LLM selection to the
        memory provider.

        Delegates to the provider's ``sync_llm_from_query`` method
        so that providers with an internal LLM (e.g., Mem0) can use
        the same model as the assistant agent.

        Args:
            llms: The ``LLMQuery.llms`` field.
        """
        # Capture the primary model name as the gate context. Done
        # unconditionally whenever the query carries model info,
        # regardless of which gating mode is active (adaptive, static,
        # or neither). Both the adaptive bandit context and the static
        # threshold lookup key on _latest_llm_core; capturing it here
        # keeps them in sync with the agent's runtime model. When no
        # gate reads it (both flags off) this is an inert assignment.
        if llms:
            primary = llms[0] if isinstance(llms, list) else None
            name = (primary or {}).get("name") if primary else None
            if name:
                self._latest_llm_core = name
        if self.provider:
            self.provider.sync_llm_from_query(llms)

    def report_reward(
        self,
        memory_ids_involved: list,
        reward_value: float,
        trial_metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Handle a completed trial's judge reward.

        This is the kernel-side entry point for the ``report_reward``
        memory syscall — the reverse-direction flow that lets a
        finished trial's reward propagate back into the kernel so the
        learned policy bandits (novelty-threshold, similarity,
        redundancy-filter) can update.

        For each memory_id in ``memory_ids_involved`` it replays every
        recorded ``(bandit_name, arm_index, context_vector)`` decision
        (from ``_pending_reward_decisions``) into
        ``PolicyManager.update`` using **equal-split** attribution (v2):
        the trial's ``reward_value`` is divided evenly across the total
        number of decisions credited in this call, so each decision
        receives ``reward_value / N``. This conserves the trial's total
        reward signal (it sums to ``reward_value``) instead of the v1
        behavior, which applied the *full* ``reward_value`` to every
        decision and thus injected ``N * reward_value`` of signal for a
        single trial. Consumed entries are removed afterward (pop-on-
        reward is unchanged from v1) so the pending map does not grow
        unbounded.

        Attribution scheme choice (design Option A). Option B — weight
        each decision by a content-derived signal such as the retrieval
        ``similarity`` — was rejected: the decision tuples do not carry
        similarity (it exists only at retrieval time, and would require
        extending ``_pending_reward_decisions``), and more fundamentally
        there is no single coherent per-memory relevance scalar shared
        across the three bandits (the novelty gate's stored signal is a
        max-similarity-to-existing at add time, while the retrieve gates
        use query-similarity), so weighting by it would mix incomparable
        signals. Option A uses only data already present and treats each
        credited decision as an equal contributor to the trial outcome.

        No-ops safely when the adaptive policy is disabled or no
        decisions were recorded for the given memory_ids. Never raises
        on well-formed input.

        Args:
            memory_ids_involved: IDs of the memories that contributed
                to the trial (the arms whose reward is being reported).
            reward_value: Scalar judge reward for the trial.
            trial_metadata: Arbitrary per-trial context. Defaults to an
                empty dict when omitted.
        """
        trial_metadata = trial_metadata or {}
        logger.info(
            "report_reward: memory_ids_involved=%s, reward_value=%s, "
            "trial_metadata=%s",
            memory_ids_involved,
            reward_value,
            trial_metadata,
        )

        # Only route into the bandits when the adaptive policy is
        # active. When disabled there is nothing to update and
        # _pending_reward_decisions is empty (fast/no-op path).
        if not getattr(self, "_adaptive_enabled", False):
            return
        if self.policy is None:
            return

        updates = 0
        # Track which bandits / memory_ids were actually touched so the
        # summary INFO line below is a useful, auditable signal without
        # emitting one line per arm.
        touched_bandits: Set[str] = set()
        touched_memory_ids: list = []

        # --- Attribution: equal-SPLIT credit (v2) ---
        # Pass 1: pop and collect every decision credited in THIS trial
        # (across all memory_ids). Popping here preserves the existing
        # pop-on-reward / consume-once mechanics unchanged — we only
        # change how much reward each popped decision receives, not when
        # decisions are consumed.
        #
        # v1 applied the FULL reward_value to every decision, so a trial
        # touching N decisions injected N * reward_value of total signal
        # into the bandits — over-counting a single trial's outcome. v2
        # splits the trial reward evenly across the N decisions credited
        # in this call, so the total signal conserves to reward_value
        # (each decision gets reward_value / N). This is Option A from
        # the design: it uses only data already present in the decision
        # tuples and needs no per-memory relevance signal.
        # pending element: (key, bandit, arm, ctx, trial_id, forced,
        # decisive, counterfactual). forced/decisive are the novelty
        # decision facts (elems 6/7 of a novelty decision tuple; None for
        # similarity/redundancy and legacy short tuples), threaded so the
        # reward event can mirror them (Subtask 14). counterfactual
        # (Subtask 18c) is the similarity/redundancy V3 kept-wipeout
        # marker (elem 4 of a sim/red decision tuple; None for novelty
        # and legacy 4-tuples), threaded so Pass 2 can force the reward
        # to 0.0 and the reward event can mirror it.
        pending: list = []
        _trace = getattr(self, "_gate_trace_enabled", False)

        def _dec_counterfactual(decision, bandit_name):
            # The counterfactual marker lives at index 4 ONLY on
            # similarity/redundancy decisions (novelty's index 4 is
            # max_sim, a float). Guard by bandit name so a novelty
            # decision is never misread. Legacy 4-tuples → None.
            if bandit_name in (
                "similarity_threshold", "redundancy_threshold"
            ) and len(decision) > 4:
                return bool(decision[4])
            return None

        for memory_id in memory_ids_involved or []:
            decisions = self._pending_reward_decisions.pop(
                memory_id, None
            )
            if not decisions:
                if _trace:
                    logger.info(
                        "REWARD_TRACE unmatched id=%s (no stored "
                        "decision for this memory_id)",
                        memory_id,
                    )
                continue
            for decision in decisions:
                # Decisions are at least 4-tuples
                # (bandit_name, arm_index, context_vector, trial_id);
                # novelty decisions carry forced/decisive at elems 6/7;
                # sim/red decisions carry counterfactual at elem 4.
                bandit_name, arm_index, context_vector = decision[:3]
                decision_trial_id = (
                    decision[3] if len(decision) > 3 else None
                )
                dec_forced = (
                    decision[6] if len(decision) > 6 else None
                )
                dec_decisive = (
                    decision[7] if len(decision) > 7 else None
                )
                dec_counterfactual = _dec_counterfactual(
                    decision, bandit_name
                )
                pending.append(
                    (
                        memory_id,
                        bandit_name,
                        arm_index,
                        context_vector,
                        decision_trial_id,
                        dec_forced,
                        dec_decisive,
                        dec_counterfactual,
                    )
                )

        # Also replay any trial-scoped empty-retrieval decisions. When a
        # retrieve gate emptied a non-empty candidate set this trial
        # (see ``_apply_retrieval_policy``), the responsible arm's
        # decision was recorded against the synthetic
        # ``__empty__{trial_id}`` key instead of a memory_id (there was
        # no surviving memory). Pull it in here — keyed by the trial_id
        # the caller reports — so the emptying arm is credited/penalized
        # in the same equal-split pass as the real memory decisions.
        # Popped (consume-once) exactly like memory-keyed decisions.
        empty_trial_id = trial_metadata.get("trial_id")
        if empty_trial_id is not None:
            empty_key = self._empty_reward_key(empty_trial_id)
            for decision in (
                self._pending_reward_decisions.pop(empty_key, None) or []
            ):
                bandit_name, arm_index, context_vector = decision[:3]
                decision_trial_id = (
                    decision[3] if len(decision) > 3 else None
                )
                # empty-key decisions are similarity/redundancy only —
                # forced/decisive do not apply (None); counterfactual
                # (V3 kept-wipeout marker, elem 4) IS threaded (Subtask
                # 18c).
                pending.append(
                    (
                        empty_key,
                        bandit_name,
                        arm_index,
                        context_vector,
                        decision_trial_id,
                        None,
                        None,
                        _dec_counterfactual(decision, bandit_name),
                    )
                )

        # Also replay the ContextInjector's retrieve-gate decisions for
        # this trial. The injector — the SOLE reward-eligible retrieve
        # gate (Subtask 5/7) — records under ``__injector__{trial_id}``
        # (kept OR emptied). Keyed off the SAME ``trial_metadata["trial_id"]``
        # the harness already sends, so no report-side harness change is
        # needed. Parallel to the empty-key block: pop-once, feeds the
        # same equal-split.
        injector_trial_id = trial_metadata.get("trial_id")
        if injector_trial_id is not None:
            injector_key = self._injector_reward_key(injector_trial_id)
            for decision in (
                self._pending_reward_decisions.pop(injector_key, None)
                or []
            ):
                bandit_name, arm_index, context_vector = decision[:3]
                decision_trial_id = (
                    decision[3] if len(decision) > 3 else None
                )
                # injector-key decisions are similarity/redundancy only —
                # forced/decisive do not apply (None); counterfactual
                # (V3 kept-wipeout marker, elem 4) IS threaded (Subtask
                # 18c). This is the primary V3 path: a kept-wipeout
                # similarity decision arrives here marked True and is
                # replayed at reward 0.0 in Pass 2.
                pending.append(
                    (
                        injector_key,
                        bandit_name,
                        arm_index,
                        context_vector,
                        decision_trial_id,
                        None,
                        None,
                        _dec_counterfactual(decision, bandit_name),
                    )
                )

        n_decisions = len(pending)
        # Even split. Guard against div-by-zero (no decisions -> loop
        # below doesn't run anyway). The split reward stays on the
        # judge's 1--5 scale (just smaller), so PolicyManager.update's
        # r / JUDGE_MAX_SCORE normalization still applies unchanged and
        # needs no re-tuning: LinUCB compares arms by *relative* reward,
        # so a consistent per-trial divisor preserves which arm wins.
        split_reward = (
            float(reward_value) / n_decisions
            if n_decisions > 0
            else 0.0
        )

        # Pass 2: apply the split reward to each collected decision.
        for (
            memory_id,
            bandit_name,
            arm_index,
            context_vector,
            decision_trial_id,
            dec_forced,
            dec_decisive,
            dec_counterfactual,
        ) in pending:
            try:
                # P2-C (Subtask 16): the novelty bandit only learns from
                # ARM-DECISIVE updates. When a novelty decision is not
                # decisive (dec_decisive is False — a forced/bootstrap
                # admit, an empty-store admit, or an all-arm reject/admit
                # where max_sim is outside the action-space bounds so no
                # arm choice could change the outcome), the arm did not
                # actually decide, so a nonzero reward would teach the
                # bandit about a decision it did not make. Apply 0 in that
                # case. Zeroing (not down-weighting) is the deliberate
                # clean first implementation (DESIGN_S15 §3/§5). This is
                # novelty-only: similarity/redundancy decisions carry
                # dec_decisive is None (not False), so they are never
                # zeroed by the novelty rule.
                #
                # P1-A V3 (Subtask 18c): a SIMILARITY decision marked as a
                # kept-wipeout counterfactual (dec_counterfactual is True)
                # is replayed at reward 0.0 — the arm's own choice (empty
                # the set) never actually ran (the fail-open overrode it),
                # so it earns nothing, but it IS still updated (so a cold
                # arm leaves the bootstrap window and the deadlock is
                # broken; S18a/S18b). This is applied HERE at report_reward
                # time (deferred), never inline — so a trial with no
                # report_reward leaves the bandit untouched. redundancy
                # decisions carry dec_counterfactual False, novelty carries
                # None; neither is zeroed by this rule.
                applied_reward = split_reward
                if (
                    bandit_name == "novelty_threshold"
                    and dec_decisive is False
                ):
                    applied_reward = 0.0
                elif dec_counterfactual is True:
                    applied_reward = 0.0
                self.policy.update(
                    bandit_name,
                    arm_index,
                    context_vector,
                    applied_reward,
                )
                if _trace:
                    from aios.memory.policy import JUDGE_MAX_SCORE
                    logger.info(
                        "REWARD_TRACE bandit=%s arm=%d key=%s "
                        "split=%.4f normalized=%.4f",
                        bandit_name, arm_index, memory_id,
                        applied_reward,
                        applied_reward / JUDGE_MAX_SCORE,
                    )
                updates += 1
                touched_bandits.add(bandit_name)
                if memory_id not in touched_memory_ids:
                    touched_memory_ids.append(memory_id)
                if getattr(self, "policy_logger", None):
                    # Log the reward ACTUALLY applied to the bandit
                    # (P2-C: 0.0 on a non-decisive novelty decision), so
                    # policy_trials.jsonl and bandit state stay
                    # consistent — the record reflects what the bandit
                    # learned, not the pre-zeroing split value.
                    self.policy_logger.log_reward(
                        decision_trial_id
                        or (trial_metadata or {}).get("trial_id"),
                        bandit_name,
                        arm_index,
                        applied_reward,
                        memory_id,
                        forced=dec_forced,
                        decisive=dec_decisive,
                        counterfactual=(
                            dec_counterfactual
                            if dec_counterfactual
                            else None
                        ),
                    )
            except Exception as e:  # pragma: no cover
                logger.warning(
                    "report_reward: policy.update failed for "
                    "memory_id=%s bandit=%s arm=%s (%s)",
                    memory_id,
                    bandit_name,
                    arm_index,
                    e,
                )
        # Auditable server-side signal: emitted ONLY when a genuine
        # bandit update happened (updates > 0), so the no-pending /
        # no-op case stays silent and this line remains meaningful.
        # Carries the trial_id (join key to the benchmark), the update
        # count, and the bandits / memory_ids touched.
        if updates > 0:
            reward_trial_id = (trial_metadata or {}).get("trial_id")
            logger.info(
                "report_reward: reward applied to %d arm(s) for "
                "trial_id=%s reward=%s bandits=%s memory_ids=%s",
                updates,
                reward_trial_id,
                reward_value,
                sorted(touched_bandits),
                touched_memory_ids,
            )
        logger.info(
            "report_reward: applied %d bandit update(s); "
            "pending_decisions now tracks %d memory_id(s)",
            updates,
            len(self._pending_reward_decisions),
        )
