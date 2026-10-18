"""
Memory Manager for the AIOS system.

This module provides the MemoryManager class that serves as the high-level
interface to the memory management system. It uses pluggable memory providers
to enable different storage backends (in-house, Mem0, Zep).
"""
import logging
import threading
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

        # Opt-in gate/decision/injection TRACE logging (Subtask 12).
        # Purely additive diagnostic logging: when False (the default)
        # NO trace line is emitted and every existing log line, return
        # value, bandit update, and policy_trials record is byte-for-byte
        # unchanged. Read once here from memory.gate_trace.enabled.
        self._gate_trace_enabled: bool = bool(
            (memory_config.get("gate_trace", {}) or {}).get(
                "enabled", False
            )
        )
        # The LLM model the agent is currently running. Populated by
        # sync_llm_from_query on chat flows; used as the gate context
        # (bandit context / static override key). Defaults to "unknown".
        self._latest_llm_core: str = "unknown"
        # Users for which the "no llm_core resolvable, defaulting to
        # unknown" WARNING has already been logged, so it fires at most
        # once per user_id (Subtask 4). Set of user_id strings.
        self._llm_core_warned_users: Set[str] = set()
        # Records pending gate decisions awaiting a reward, keyed by
        # ledger key (memory_id OR a synthetic __empty__/__injector__
        # key). Each value is a LIST of ``GateDecision`` objects (a
        # single key can be touched by multiple gates). In-memory only;
        # entries are removed once a reward consumes them (report_reward).
        self._pending_reward_decisions: Dict[str, list] = {}

        # --- Pluggable gate policy (Subtask 6) ---
        # The single point of gating control. ``build_gate_policy``
        # selects none | static | linucb from ``memory.gate_policy.mode``
        # (or derives it from the legacy adaptive/static flags for
        # backward compatibility; both-flags-on without a mode fails
        # loudly). Native mode is forced to NonePolicy below.
        from aios.memory.gating import build_gate_policy
        self.gate_policy, self._gate_policy_mode = build_gate_policy(
            memory_config
        )

        # --- Episode logger (Subtask 8) ---
        # Run-scoped JSONL episode log. Built from ``memory.episode_log``.
        # Only present on a fully-constructed manager: managers built via
        # ``__new__`` (golden-test harnesses) never set this attribute, so
        # every emit site reads ``getattr(self, "_episode_logger", None)``
        # and is a no-op there — keeping gate-path log output byte-for-
        # byte unchanged for the golden equivalence tests.
        from aios.memory.learner.episodes import get_episode_logger
        self._episode_logger = get_episode_logger(memory_config)

        # --- Write tiers (Subtask 12) ---
        # Validated here so an invalid memory.write_tiers block fails at
        # startup. Like the episode logger, these attributes exist only
        # on a fully-constructed manager: every use reads them with
        # ``getattr(..., None)``, so ``__new__``-built golden managers
        # no-op. ``_shadow_store_wired`` is set by
        # ``register_write_tiers`` at kernel startup; until then rejects
        # carry no shadow_id.
        self._init_write_tiers(memory_config)
        # Fast loop (Subtask 14): validate memory.gate_learner.fast_loop /
        # miss_weights / labeler_noise at startup. The subscriber itself
        # is registered by runtime/launch.py (off the request path).
        from aios.memory.learner.fast_loop import FastLoopConfig
        self._fast_loop_config = FastLoopConfig.from_config(memory_config)
        # Batch loop (Subtask 16): validate memory.gate_learner.batch_loop
        # at startup (registered by runtime/launch.py in learner mode).
        from aios.memory.learner.batch_loop import BatchLoopConfig
        self._batch_loop_config = BatchLoopConfig.from_config(
            memory_config)
        # Thread the opt-in trace flag into the policy (used by the
        # LinUCB write-side TRACE lines).
        if hasattr(self.gate_policy, "_gate_trace_enabled"):
            self.gate_policy._gate_trace_enabled = (
                self._gate_trace_enabled
            )

        # Native Mem0 mode: reproduce off-the-shelf Mem0 exactly by
        # bypassing ALL kernel gates regardless of configuration — force
        # NonePolicy. Keep the Subtask-3 startup WARNING when a gating
        # mode was configured but is being overridden.
        self._mem0_native_mode: bool = (
            getattr(self.provider, "mode", "kernel") == "native"
        )
        if self._mem0_native_mode:
            if self._gate_policy_mode != "none":
                logger.warning(
                    "mem0 provider is in NATIVE mode but gate_policy "
                    "mode=%s was configured. ALL kernel gates are "
                    "BYPASSED in native mode; forcing NonePolicy. Set "
                    "memory.gate_policy.mode=none to silence this "
                    "warning.",
                    self._gate_policy_mode,
                )
            from aios.memory.gating import NonePolicy
            self.gate_policy = NonePolicy()
            self._gate_policy_mode = "none"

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

    def _gates_active(self) -> bool:
        """Whether ANY gate runs (Subtask 6).

        True iff the selected gate policy enables gating AND the
        provider is NOT in native Mem0 mode. ``NonePolicy`` (the frozen
        baseline) reports ``gates_enabled=False`` so this returns False
        and the add/retrieve paths skip the gate entirely — byte-for-byte
        the pre-gate baseline. ``getattr`` defaults keep managers built
        via ``__new__`` (tests) safe.
        """
        policy = getattr(self, "gate_policy", None)
        if policy is None:
            return False
        return getattr(policy, "gates_enabled", False) and not getattr(
            self, "_mem0_native_mode", False
        )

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

        # A provider whose retrieve_memory is not similarity-ranked
        # (Mem0 kernel mode) names the k that covers its whole store.
        probe_k = getattr(self.provider, "novelty_probe_k", None)
        if not isinstance(probe_k, int) or isinstance(probe_k, bool):
            probe_k = 5
        probe = MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": content, "k": probe_k},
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

        # Write tiers (Subtask 12): keep the probe's nearest candidate
        # for fact typing / the shadow row — from THIS result set, no
        # extra provider call. Absent on __new__-built managers.
        _tls = getattr(self, "_write_tier_tls", None)
        if _tls is not None:
            _tls.probe = self._nearest_from_probe(results, memory_type)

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

    @staticmethod
    def _nearest_from_probe(results, memory_type) -> Dict[str, Any]:
        """From one novelty-probe result set: the id of the most similar
        memory, and the text of the most similar memory of the SAME
        ``memory_type`` (what fact typing compares against)."""
        nearest_id, nearest_sim = None, None
        same_text, same_sim = None, None
        for r in results:
            if not isinstance(r, dict) or r.get("similarity") is None:
                continue
            sim = r["similarity"]
            if nearest_sim is None or sim > nearest_sim:
                nearest_id, nearest_sim = r.get("memory_id"), sim
            if memory_type and (r.get("metadata") or {}).get(
                    "memory_type") == memory_type:
                if same_sim is None or sim > same_sim:
                    same_text, same_sim = r.get("content"), sim
        return {"nearest_memory_id": nearest_id,
                "same_type_text": same_text}

    # Bound on the per-(user, memory_type) last-admitted-text cache.
    _LAST_ADMITTED_CAP: int = 2048

    def _write_tier_info(
        self, memory_note, user_id, novelty_decision, *,
        gate_rejected: bool = False, probation: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Build the write event's tier fields (Subtask 12): fact type,
        changed fields, nearest memory id, shadow id, tier.

        Observation only — nothing here feeds back into the decision.
        Returns ``None`` on a manager without write tiers (golden
        harness), and never raises.
        """
        cfg = getattr(self, "_write_tiers", None)
        if cfg is None:
            return None
        try:
            probe = getattr(
                getattr(self, "_write_tier_tls", None), "probe", None
            ) if novelty_decision is not None else None
            memory_type = self._note_task_type(memory_note)
            info: Dict[str, Any] = {
                "nearest_memory_id": (probe or {}).get("nearest_memory_id"),
                "tier": None if gate_rejected else (
                    "probation" if probation else "active"),
            }
            if cfg.fact_typing:
                from aios.memory.learner.fact_types import type_write
                nearest_text = (probe or {}).get("same_type_text")
                if nearest_text is None:
                    # No probe ran (none/native), or it returned no
                    # memory of this type: fall back to the last
                    # admitted write of this type for this user.
                    nearest_text = self._last_admitted_text.get(
                        (user_id, memory_type))
                info["fact_type"], info["fields_changed"] = type_write(
                    memory_type, getattr(memory_note, "content", ""),
                    nearest_text)
            if gate_rejected and cfg.shadow and getattr(
                    self, "_shadow_store_wired", False):
                from aios.memory.learner.write_tiers import new_shadow_id
                info["shadow_id"] = new_shadow_id()
            return info
        except Exception:  # pragma: no cover - defensive
            return None

    def _note_admitted_text(self, memory_note, user_id) -> None:
        """Remember an admitted write's text as the fact-typing nearest
        for the next write of the same type by the same user."""
        cache = getattr(self, "_last_admitted_text", None)
        if cache is None:
            return
        key = (user_id, self._note_task_type(memory_note))
        cache[key] = getattr(memory_note, "content", "") or ""
        cache.move_to_end(key)
        while len(cache) > self._LAST_ADMITTED_CAP:
            cache.popitem(last=False)

    def _init_write_tiers(self, memory_config) -> None:
        """Validate ``memory.write_tiers`` and set the write-tier state.

        Logs ONE startup WARNING when a probation band is configured
        under ``linucb``, where it is ignored (``_probation_admits``).
        """
        from aios.memory.learner.write_tiers import (
            WriteTiersConfig, probation_policy_warning,
        )
        self._write_tiers = WriteTiersConfig.from_config(memory_config)
        self._write_tier_tls = threading.local()
        # (user_id, memory_type) -> text of the most recent ADMITTED
        # write: the fact-typing nearest when no novelty probe ran.
        self._last_admitted_text: OrderedDict = OrderedDict()
        self._shadow_store_wired = False
        warning = probation_policy_warning(
            self._write_tiers, getattr(self, "_gate_policy_mode", None))
        if warning:
            logger.warning(warning)

    def _probation_admits(self, novelty_decision) -> bool:
        """Whether a write the novelty gate REJECTED is admitted on
        probation instead (Subtask 12). False unless
        ``memory.write_tiers.probation_band`` > 0 AND the gate policy is
        one probation is consistent with (static / learner — never
        linucb, whose reject must stay a reject for reward crediting).
        """
        cfg = getattr(self, "_write_tiers", None)
        if cfg is None or novelty_decision is None:
            return False
        from aios.memory.learner.write_tiers import probation_allowed
        if not probation_allowed(
                cfg, getattr(self, "_gate_policy_mode", None)):
            return False
        return cfg.in_probation_band(
            getattr(novelty_decision, "_probe_max_sim", None),
            getattr(novelty_decision, "threshold", None),
        )

    # --- Write-tier lifecycle operations (called by the write-tier
    # subscriber, off the request path) ---
    def set_memory_tier(self, memory_id, user_id, tier) -> bool:
        """Set a stored memory's ``tier`` metadata. False when the
        provider cannot update metadata in place."""
        op = getattr(self.provider, "set_user_memory_metadata", None)
        if op is None:
            return False
        return bool(op(memory_id, user_id, {"tier": tier}))

    def delete_memory(self, memory_id, user_id) -> bool:
        """Delete a stored memory from its owner's scope."""
        op = getattr(self.provider, "delete_user_memory", None)
        if op is not None:
            return bool(op(memory_id, user_id))
        resp = self.provider.remove_memory(memory_id)
        return bool(getattr(resp, "success", False))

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

    @staticmethod
    def _extract_run_id(query) -> Optional[str]:
        """Read the benchmark run id from a query's params/metadata.

        Mirrors ``_extract_trial_id``: looks in ``params["run_id"]`` then
        ``params["metadata"]["run_id"]``. Returns ``None`` when absent
        (the episode logger then falls back to the kernel per-process
        run id). Used only to scope episode-log events (Subtask 8); does
        NOT affect any gate decision or reward attribution.
        """
        params = getattr(query, "params", {}) or {}
        if params.get("run_id"):
            return str(params["run_id"])
        meta = params.get("metadata", {}) or {}
        if meta.get("run_id"):
            return str(meta["run_id"])
        return None

    @staticmethod
    def _build_extraction_tokens(memory_note, extraction_usage):
        """Build the episode ``write`` event's ``extraction_tokens``
        payload (Subtask 8), or ``None`` in kernel mode.

        ``extraction_usage`` is the provider's ``_last_extraction_usage``
        dict (native mode only). It carries the PRIMARY fixed-tokenizer
        ``prompt_logical_tokens`` and the SECONDARY provider-reported
        ``prompt_tokens`` / ``completion_tokens`` / ``total_tokens``.
        Returns None when there is no native extraction usage.
        """
        if not extraction_usage:
            return None
        return {
            # PRIMARY (fixed tokenizer, full extraction prompt).
            "prompt_logical_tokens": extraction_usage.get(
                "prompt_logical_tokens", 0
            ),
            # SECONDARY (provider-reported).
            "provider_prompt_tokens": extraction_usage.get(
                "prompt_tokens"
            ),
            "provider_completion_tokens": extraction_usage.get(
                "completion_tokens"
            ),
            "provider_total_tokens": extraction_usage.get(
                "total_tokens"
            ),
            "call_count": extraction_usage.get("call_count"),
            "estimated": extraction_usage.get("estimated"),
        }

    def _log_reward_episode(
        self, trial_metadata: Dict[str, Any], reward_value
    ) -> None:
        """Emit the episode ``reward`` event (Subtask 8) from
        ``report_reward``.

        Reads run_id / trial_id / user_id / llm_core / judge_scores /
        missing_facts from ``trial_metadata`` (all optional). No-op on a
        manager without a wired episode logger.
        """
        el = getattr(self, "_episode_logger", None)
        if el is None or not getattr(el, "enabled", False):
            return
        try:
            el.log_reward(
                run_id=trial_metadata.get("run_id"),
                trial_id=trial_metadata.get("trial_id"),
                user_id=trial_metadata.get("user_id"),
                llm_core=trial_metadata.get("llm_core"),
                reward_value=reward_value,
                judge_scores=trial_metadata.get("judge_scores"),
                missing_facts=trial_metadata.get("missing_facts"),
            )
        except Exception:  # pragma: no cover - defensive
            pass

    def _log_store_count_episode(
        self, trial_metadata: Dict[str, Any]
    ) -> None:
        """Emit the episode ``store_count`` event (Subtask 8).

        Counts the user's stored memories via the provider's UNGATED
        ``count_user_memories`` (never gated retrieval), so a retrieve
        gate that drops everything still reports the true stored count.
        No-op without a wired episode logger or a user_id.
        """
        el = getattr(self, "_episode_logger", None)
        if el is None or not getattr(el, "enabled", False):
            return
        user_id = trial_metadata.get("user_id")
        if not user_id:
            return
        try:
            stored = self.provider.count_user_memories(user_id)
            el.log_store_count(
                run_id=trial_metadata.get("run_id"),
                trial_id=trial_metadata.get("trial_id"),
                user_id=user_id,
                llm_core=trial_metadata.get("llm_core"),
                stored_count=stored,
            )
        except Exception:  # pragma: no cover - defensive
            pass

    def _log_write_episode(
        self, *, query, memory_note, novelty_decision,
        decision: str, memory_id, user_id,
        extraction_tokens=None, tier_info=None,
    ) -> None:
        """Emit the episode ``write`` event (Subtask 8).

        Best-effort and gated on a wired episode logger: managers built
        via ``__new__`` (golden harness) have no ``_episode_logger``, so
        this is a pure no-op there. Reads the novelty gate's threshold /
        max_sim off the decision handle when present.
        """
        el = getattr(self, "_episode_logger", None)
        if el is None or not getattr(el, "enabled", False):
            return
        try:
            from aios.memory.learner.episodes import count_tokens

            # Source max_sim + threshold from the DECISION, not the
            # policy-private handle (Subtask 8 follow-up): both static and
            # LinUCB set ``decision.threshold``, and ``_novelty_gate_admits``
            # stashes the probe's max_sim as ``decision._probe_max_sim``.
            # This makes the write event carry both under either policy.
            # ``novelty_decision`` is None on the none/native path (no
            # probe ran), so both stay null there.
            max_sim = getattr(novelty_decision, "_probe_max_sim", None)
            threshold = getattr(novelty_decision, "threshold", None)
            el.log_write(
                run_id=self._extract_run_id(query),
                trial_id=self._extract_trial_id(query),
                user_id=user_id,
                llm_core=self._resolve_llm_core(query),
                memory_type=self._note_task_type(memory_note),
                gate="novelty",
                threshold=threshold,
                max_sim=max_sim,
                decision=decision,
                memory_id=memory_id,
                content_tokens=count_tokens(
                    getattr(memory_note, "content", "") or ""
                ),
                extraction_tokens=extraction_tokens,
                # Subtask 11: raw candidate text on every write, including
                # rejects — the only record of rejected content until the
                # shadow store (Subtask 12). Used by miss-attribution to
                # match a missing fact to a write_gate loss.
                memory_text=getattr(memory_note, "content", "") or "",
                # Subtask 12: fact type, nearest memory, shadow id, tier.
                **(tier_info or {}),
            )
        except Exception:  # pragma: no cover - defensive
            pass

    def _update_memory(self, memory_syscall) -> MemoryResponse:
        """The ``update_memory`` branch of ``address_request``
        (Subtask 13).

        An update that carries content and the owning ``user_id`` is
        compared with the stored content (``fact_types.same_content``):

        - unchanged: the provider is not called; the existing
          ``memory_id`` is returned and a write event with
          ``decision="noop"`` is logged;
        - changed: ``provider.update_memory`` is applied and a write
          event with ``decision="update"`` is logged, with
          ``fact_type`` / ``fields_changed`` against the OLD content.

        Updates are not gated. A metadata-only update, an update with no
        ``user_id``, or a provider without ``get_user_memory`` takes the
        plain provider path as before. In native Mem0 mode an update is
        written as a new memory instead, so Mem0's own extraction
        handles it exactly as it handles every other write.
        """
        query = memory_syscall.query
        params = query.params
        metadata = params.get("metadata") or {}
        memory_id = params.get("memory_id")
        new_text = params.get("content")
        user_id = metadata.get("user_id") or params.get("user_id")
        getter = getattr(self.provider, "get_user_memory", None)

        if (
            getattr(self, "_mem0_native_mode", False)
            and new_text is not None and user_id
        ):
            query.operation_type = "add_memory"
            params.pop("memory_id", None)
            return self.address_request(memory_syscall)

        memory_note = self._analyze_query_to_memory(query)
        if (
            new_text is None or not memory_id or not user_id
            or not callable(getter)
        ):
            return self.provider.update_memory(memory_note)

        existing = getter(memory_id, user_id)
        if not isinstance(existing, dict):
            # Not in this user's collection: let the provider report it.
            return self.provider.update_memory(memory_note)

        from aios.memory.learner.fact_types import (
            same_content, type_write,
        )
        old_text = existing.get("content") or ""
        old_meta = existing.get("metadata") or {}
        memory_type = (
            metadata.get("memory_type") or old_meta.get("memory_type")
        )
        fact_type, fields = type_write(memory_type, new_text, old_text)

        if same_content(new_text, old_text):
            decision = "noop"
            resp = MemoryResponse(success=True, memory_id=memory_id)
        else:
            decision = "update"
            resp = self.provider.update_memory(memory_note)
            if not getattr(resp, "success", False):
                return resp
        self._log_update_episode(
            query=query, decision=decision, memory_id=memory_id,
            user_id=user_id, memory_type=memory_type, text=new_text,
            fact_type=fact_type, fields_changed=fields,
            tier=old_meta.get("tier") or "active",
        )
        return resp

    def _log_update_episode(
        self, *, query, decision: str, memory_id, user_id,
        memory_type, text, fact_type, fields_changed, tier,
    ) -> None:
        """Emit the ``write`` event of an update (``decision`` is
        ``"update"`` or ``"noop"``). No gate ran, so ``gate`` /
        ``threshold`` / ``max_sim`` are null; ``nearest_memory_id`` is
        the memory itself (the comparison was against its old content).
        Best-effort; a no-op without an episode logger."""
        el = getattr(self, "_episode_logger", None)
        if el is None or not getattr(el, "enabled", False):
            return
        try:
            from aios.memory.learner.episodes import count_tokens
            el.log_write(
                run_id=self._extract_run_id(query),
                trial_id=self._extract_trial_id(query),
                user_id=user_id,
                llm_core=self._resolve_llm_core(query),
                memory_type=memory_type,
                gate=None,
                threshold=None,
                max_sim=None,
                decision=decision,
                memory_id=memory_id,
                content_tokens=count_tokens(text or ""),
                memory_text=text or "",
                fact_type=fact_type,
                fields_changed=fields_changed,
                nearest_memory_id=memory_id,
                tier=tier,
            )
        except Exception:  # pragma: no cover - defensive
            pass

    def _novelty_gate_admits(
        self, memory_note, user_id: Optional[str], query=None
    ) -> "tuple[bool, Any]":
        """Decide whether to admit *memory_note* via the gate policy.

        The manager owns the provider probe (max_sim + type presence)
        and the shared ``_novelty_admits`` comparison; the policy owns
        the threshold selection, bootstrap fail-open, forced/decisive
        computation, and select-event logging. Delegates to
        ``self.gate_policy.decide`` with a novelty ``GateContext``
        carrying the probe signals.

        Only called when ``self._gates_active()`` is True.

        Returns:
            Tuple ``(admit, decision)`` where ``decision`` is a
            ``GateDecision`` recorded against the written memory_id for
            later reward attribution (its ``handle`` carries the
            policy-private payload).
        """
        from aios.memory.gating.types import GateContext, GATE_NOVELTY

        task_type = self._note_task_type(memory_note)
        # Resolve the run's model from the write request (Subtask 4):
        # request param → synced chat model → unknown. This is what lets
        # profile/task writes (which never trigger sync_llm_from_query)
        # key on the real model instead of "unknown".
        llm_core = self._resolve_llm_core(query)
        trial_id = self._extract_trial_id(query)
        max_sim, has_type = self._candidate_novelty_probe(
            memory_note.content, user_id, task_type
        )
        ctx = GateContext(
            gate=GATE_NOVELTY,
            llm_core=llm_core,
            task_type=task_type,
            memory_type=task_type,
            user_id=user_id,
            trial_id=trial_id,
            max_sim=max_sim,
            has_type=has_type,
            run_id=self._extract_run_id(query),
        )
        decision = self.gate_policy.decide(ctx)
        # Stash the task_type on the decision so the policy's inline
        # reject-reward path can log it (provenance) without re-deriving.
        decision._task_type = task_type
        # Stash the probe's max_sim on the decision so the episode
        # ``write`` event can report it under BOTH static and LinUCB
        # (Subtask 8 follow-up). This is the probe value from the
        # GateContext — NOT the policy-private handle (which only the
        # LinUCB path populates). ``decision.threshold`` is already set
        # by both policies. none/native never reach here (no probe runs),
        # so the write event's max_sim/threshold stay null there.
        decision._probe_max_sim = max_sim
        # admit is recomputed here (shared comparison) rather than
        # returned by decide, keeping the comparison helper in the
        # manager: admit iff novel enough OR forced by the policy's
        # bootstrap fail-open.
        admit = self._novelty_admits(max_sim, decision.threshold) or bool(
            decision.forced
        )
        return admit, decision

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
        decision_key_kind: str = "syscall", detail_out: dict = None,
    ) -> list:
        """Filter retrieval results via the similarity + redundancy
        gates (Subtask 6: through the pluggable gate policy).

        The manager owns the shared ``_filter_by_similarity`` /
        ``_dedupe_by_redundancy`` mechanics and the total-wipeout
        fail-open orchestration; the policy owns threshold selection,
        the select-event logging, the per-arm bootstrap readiness, the
        counterfactual marker, and (via the recorded decisions) reward
        attribution.

        Two sequential gates:

        1. **similarity** — drop any result whose ``similarity`` to the
           query is *below* the policy's chosen threshold. Results with
           no similarity value are kept (fail-open).
        2. **redundancy** — walk survivors in relevance order and drop
           near-duplicates above the policy's redundancy threshold.

        Args / behavior of ``record_decisions`` and ``decision_key_kind``
        are unchanged from before the refactor (the syscall path passes
        ``record_decisions=False``; the injector passes True +
        ``"injector"``). Recording only happens for a reward-recording
        policy (LinUCB); static/none never record.

        Returns:
            The filtered list of result dicts (subset, same order).
        """
        if decision_key_kind not in ("syscall", "injector"):
            raise ValueError(
                f"invalid decision_key_kind: {decision_key_kind!r} "
                "(must be 'syscall' or 'injector')"
            )
        # Only a reward-recording policy participates in the reward
        # ledger; for static/none, recording is a no-op regardless of
        # the caller's request.
        records = record_decisions and getattr(
            self.gate_policy, "records_rewards", False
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
            records
            and decision_key_kind == "injector"
            and trial_id is not None
        )
        if not search_results and not _injector_empty_record:
            return search_results

        from aios.memory.gating.types import (
            GateContext, GATE_SIMILARITY, GATE_REDUNDANCY,
        )
        llm_core, task_type = self._retrieval_context(query)

        # --- Gate 1: similarity threshold (via policy) ---
        _run_id = self._extract_run_id(query)
        _user_id = (getattr(query, "params", {}) or {}).get("user_id")
        sim_ctx_obj = GateContext(
            gate=GATE_SIMILARITY, llm_core=llm_core, task_type=task_type,
            trial_id=trial_id, decision_key_kind=decision_key_kind,
            candidate_memory_types=self._candidate_memory_types(
                search_results),
            run_id=_run_id, user_id=_user_id,
        )
        sim_decision = self.gate_policy.decide(sim_ctx_obj)
        sim_threshold = sim_decision.threshold
        sim_by_type = getattr(sim_decision, "thresholds_by_type", None)
        if detail_out is not None:
            # The applied threshold, for the episode retrieval event
            # (Subtask 15; it was always logged as null), and the
            # per-memory-type thresholds when any type differs from it
            # (Subtask 16; null otherwise).
            detail_out["similarity_threshold"] = sim_threshold
            detail_out["similarity_thresholds_by_type"] = (
                dict(sim_by_type) if sim_by_type else None)
            # The learner settings version (learner mode; else None).
            detail_out["settings_version"] = getattr(
                sim_decision, "settings_version", None)
        # fail_open: whether the selected arm is still inside its
        # bootstrap window at SELECT time (Subtask 14). Only meaningful
        # for a reward-recording (bandit) policy; static/none report
        # ready=True so this is False.
        _sim_fail_open = not self.gate_policy.bootstrap_ready(sim_decision)
        kept = self._filter_by_similarity(
            search_results, sim_threshold, sim_by_type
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
        # Total-wipeout bootstrap fail-open — ONLY for a policy that has
        # one (linucb). Static/none skip this block entirely so no
        # "dropped all ... honoring converged arm" / "failing open" line
        # is emitted (matching the pre-refactor
        # ``_apply_static_retrieval_policy``, which had no wipeout branch
        # and simply reported ``kept 0/N``).
        sim_wipeout_kept = False
        if (
            getattr(self.gate_policy, "has_wipeout_failopen", True)
            and search_results
            and not kept
        ):
            if not self.gate_policy.bootstrap_ready(sim_decision):
                logger.info(
                    "retrieve gate: similarity_threshold=%.3f would drop "
                    "all %d result(s) but the selected arm is still "
                    "bootstrapping; failing open to avoid starving the "
                    "reward loop",
                    sim_threshold, len(search_results),
                )
                kept = list(search_results)
                sim_wipeout_kept = True
                # Mark the similarity decision as a kept-wipeout
                # counterfactual so report_reward credits it 0.0 (the
                # arm's own choice — empty the set — never actually ran).
                if records and hasattr(
                    self.gate_policy, "mark_counterfactual"
                ):
                    self.gate_policy.mark_counterfactual(sim_decision)
            else:
                logger.info(
                    "retrieve gate: similarity_threshold=%.3f dropped "
                    "all %d result(s); honoring converged arm",
                    sim_threshold, len(search_results),
                )
        # Similarity select event, emitted AFTER the fail-open branch
        # (Subtask 18c) so it carries both the select-time ``fail_open``
        # and the OUTCOME ``wipeout_kept`` fact. The policy owns the
        # logger; a non-logging policy (static/none) is a no-op.
        if hasattr(self.gate_policy, "log_retrieve_select"):
            self.gate_policy.log_retrieve_select(
                GATE_SIMILARITY, sim_ctx_obj, sim_decision,
                fail_open=_sim_fail_open, wipeout_kept=sim_wipeout_kept,
            )
        # The ``log_prefix`` ("" for none/linucb, "static " for static)
        # restores the pre-refactor "static retrieve gate: ..." wording.
        logger.info(
            "%sretrieve gate: similarity_threshold=%.3f kept %d/%d",
            getattr(self.gate_policy, "log_prefix", ""),
            sim_threshold,
            len(kept),
            len(search_results),
        )
        # --- Gate 2: redundancy threshold (via policy) ---
        red_ctx_obj = GateContext(
            gate=GATE_REDUNDANCY, llm_core=llm_core, task_type=task_type,
            trial_id=trial_id, decision_key_kind=decision_key_kind,
            run_id=_run_id, user_id=_user_id,
        )
        red_decision = self.gate_policy.decide(red_ctx_obj)
        red_threshold = red_decision.threshold
        if hasattr(self.gate_policy, "log_retrieve_select"):
            _red_fail_open = not self.gate_policy.bootstrap_ready(
                red_decision
            )
            self.gate_policy.log_retrieve_select(
                GATE_REDUNDANCY, red_ctx_obj, red_decision,
                fail_open=_red_fail_open,
            )
        # When the caller wants redundancy detail (the injector, for the
        # episode ``injection`` event), use the detailed variant — same
        # keep logic, plus per-drop {dropped_id, kept_id, similarity} and
        # the full pairwise cosine over survivors. Otherwise use the thin
        # wrapper (byte-identical to before; golden/syscall paths).
        if detail_out is not None:
            deduped, _red_drops, _red_pairwise = (
                self._dedupe_by_redundancy_detailed(kept, red_threshold)
            )
            detail_out["redundancy_drops"] = _red_drops
            detail_out["redundancy_pairwise"] = _red_pairwise
            detail_out["redundancy_threshold"] = red_threshold
        else:
            deduped = self._dedupe_by_redundancy(kept, red_threshold)
        logger.info(
            "%sretrieve gate: redundancy_threshold=%.3f kept %d/%d",
            getattr(self.gate_policy, "log_prefix", ""),
            red_threshold,
            len(deduped),
            len(kept),
        )
        # --- Opt-in gate-call TRACE (Subtask 12; purely additive) ---
        if getattr(self, "_gate_trace_enabled", False):
            _sim_arm = (
                sim_decision.handle[1]
                if sim_decision.handle else -1
            )
            _red_arm = (
                red_decision.handle[1]
                if red_decision.handle else -1
            )
            self._trace_gate_call(
                query=query,
                decision_key_kind=decision_key_kind,
                trial_id=trial_id,
                llm_core=llm_core,
                task_type=task_type,
                sim_arm=_sim_arm,
                sim_threshold=sim_threshold,
                red_arm=_red_arm,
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
        if records:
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
                # Record the similarity + redundancy GateDecision objects
                # under the trial reward key. The policy already stamped
                # each decision's ``handle`` (5-tuple carrying the
                # counterfactual marker; similarity's was set True by
                # ``mark_counterfactual`` on a kept-wipeout). Set the
                # ledger key on each so ``update`` logs the right
                # memory_id in the reward event (byte-identical records).
                sim_decision.decision_id = reward_key
                red_decision.decision_id = reward_key
                self._record_decision(reward_key, sim_decision)
                self._record_decision(reward_key, red_decision)

        return deduped

    @staticmethod
    def _candidate_memory_types(search_results: list) -> list:
        """Distinct ``metadata.memory_type`` values among *search_results*
        in first-seen order (``""`` for a candidate without one)."""
        seen: list = []
        for r in search_results or []:
            if not isinstance(r, dict):
                continue
            mt = (r.get("metadata") or {}).get("memory_type") or ""
            if mt not in seen:
                seen.append(mt)
        return seen

    @staticmethod
    def _filter_by_similarity(
        search_results: list, threshold: float,
        thresholds_by_type: Optional[dict] = None,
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

        With *thresholds_by_type* (Subtask 16) each candidate is compared
        with the threshold for its ``metadata.memory_type``; a type that
        is not a key uses *threshold*.
        """
        kept = []
        for r in search_results:
            sim = r.get("similarity") if isinstance(r, dict) else None
            thr = threshold
            if thresholds_by_type and isinstance(r, dict):
                mt = (r.get("metadata") or {}).get("memory_type") or ""
                thr = thresholds_by_type.get(mt, threshold)
            if sim is None or float(sim) >= thr:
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

        Thin wrapper over ``_dedupe_by_redundancy_detailed`` returning
        ONLY the kept list — byte-identical to the pre-follow-up
        behavior, so all existing callers (and the golden) are
        unchanged.
        """
        deduped, _drops, _pairwise = self._dedupe_by_redundancy_detailed(
            results, threshold
        )
        return deduped

    def _dedupe_by_redundancy_detailed(
        self, results: list, threshold: float
    ) -> "tuple[list, list, list]":
        """Redundancy dedupe + the drop/pairwise detail for the episode
        log (Subtask 8 follow-up).

        Identical keep logic to ``_dedupe_by_redundancy`` (walk in order,
        drop a candidate whose pairwise cosine to an already-kept result
        exceeds *threshold*, keep the earlier one) — which memories are
        kept is UNCHANGED. Additionally returns:

          * ``drops``: one ``{dropped_id, kept_id, similarity}`` per
            dropped candidate, using the KEPT result that actually
            triggered the drop (the first already-kept result exceeding
            the threshold) and that pair's cosine.
          * ``pairwise``: ``{a_id, b_id, similarity}`` for EVERY pair of
            the KEPT (injected) memories — the full pairwise MiniLM
            cosine matrix over survivors.

        Returns ``(deduped, drops, pairwise)``.
        """
        def _id(m):
            if not isinstance(m, dict):
                return None
            return m.get("memory_id") or m.get("id")

        deduped: list = []
        drops: list = []
        for r in results:
            content = (
                r.get("content", "") if isinstance(r, dict) else ""
            )
            trigger = None  # (kept_result, cosine) that caused the drop
            for existing in deduped:
                ex_content = (
                    existing.get("content", "")
                    if isinstance(existing, dict)
                    else ""
                )
                if content and ex_content:
                    cos = self._pairwise_cosine(content, ex_content)
                    if cos > threshold:
                        trigger = (existing, cos)
                        break
            if trigger is None:
                deduped.append(r)
            else:
                kept_result, cos = trigger
                drops.append({
                    "dropped_id": _id(r),
                    "kept_id": _id(kept_result),
                    "similarity": cos,
                })

        # Full pairwise cosine over the KEPT (injected) survivors.
        pairwise: list = []
        for i in range(len(deduped)):
            a = deduped[i]
            a_content = a.get("content", "") if isinstance(a, dict) else ""
            for j in range(i + 1, len(deduped)):
                b = deduped[j]
                b_content = (
                    b.get("content", "") if isinstance(b, dict) else ""
                )
                cos = (
                    self._pairwise_cosine(a_content, b_content)
                    if a_content and b_content else 0.0
                )
                pairwise.append({
                    "a_id": _id(a),
                    "b_id": _id(b),
                    "similarity": cos,
                })
        return deduped, drops, pairwise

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

            # Novelty gate (Subtask 6: via the pluggable gate policy).
            # When gating is active the policy decides how novel a
            # candidate must be to be admitted. When the policy is
            # NonePolicy (or native mode), ``_gates_active`` is False and
            # this block is skipped entirely so the write proceeds
            # unconditionally exactly as before (frozen baseline).
            # ``novelty_decision`` is a ``GateDecision`` (or None); only
            # a reward-recording policy (LinUCB) later records it.
            novelty_decision = None
            _probation = False
            _tls = getattr(self, "_write_tier_tls", None)
            if _tls is not None:
                _tls.probe = None
            if self._gates_active():
                admit, novelty_decision = self._novelty_gate_admits(
                    memory_note, barrier_user_id, query
                )
                # Probation tier (Subtask 12; off unless
                # memory.write_tiers.probation_band > 0): a near-miss
                # reject is admitted with tier="probation" instead and
                # then follows the ordinary admit path.
                if not admit and self._probation_admits(novelty_decision):
                    admit = _probation = True
                    memory_note.metadata["tier"] = "probation"
                    logger.info(
                        "add_memory: novelty gate sent candidate to "
                        "PROBATION (user_id=%s)", barrier_user_id,
                    )
                if not admit:
                    # Rejected as not novel enough. Do NOT write, but
                    # release the barrier so any retrieval waiting on
                    # this write's seq_no is not stranded. Return a
                    # success response with no memory_id (nothing was
                    # persisted).
                    #
                    # Let the policy apply any inline write-time reward
                    # (Subtask 6). Only the LinUCB policy does anything
                    # here — the confidence-scaled reject reward — because
                    # a reject has no future trial outcome and no
                    # memory_id to defer against, so it learns from its
                    # most common outcome immediately. None/static are
                    # no-ops (disjoint from the reward loop). ADDITIVE to
                    # the admit path — admits still record under their
                    # memory_id and earn the trial reward if retrieved.
                    self.gate_policy.on_write_outcome(
                        novelty_decision, admitted=False,
                        max_sim=getattr(novelty_decision, "max_sim", None),
                    )
                    self.barrier.release(
                        barrier_user_id, barrier_seq, success=True
                    )
                    # ``reject_label`` ("" for none/linucb, "STATIC " for
                    # static) restores the pre-refactor
                    # "add_memory: STATIC novelty gate REJECTED ..."
                    # wording on the static path.
                    logger.info(
                        "add_memory: %snovelty gate REJECTED "
                        "candidate (user_id=%s); not written",
                        getattr(self.gate_policy, "reject_label", ""),
                        barrier_user_id,
                    )
                    self._log_write_episode(
                        query=query, memory_note=memory_note,
                        novelty_decision=novelty_decision,
                        decision="reject", memory_id=None,
                        user_id=barrier_user_id,
                        tier_info=self._write_tier_info(
                            memory_note, barrier_user_id,
                            novelty_decision, gate_rejected=True,
                        ),
                    )
                    return MemoryResponse(
                        success=True, memory_id=None
                    )

            resp = None
            try:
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
                    # Only a reward-recording policy (LinUCB) records the
                    # decision against the written memory_id for later
                    # reward attribution. None/static do not learn, so
                    # they never record (records_rewards is False).
                    if mem_id and getattr(
                        self.gate_policy, "records_rewards", False
                    ):
                        novelty_decision.decision_id = mem_id
                        self._record_decision(
                            mem_id, novelty_decision
                        )
                        logger.debug(
                            "Recorded novelty decision for "
                            "memory_id=%s: %s",
                            mem_id,
                            novelty_decision.handle,
                        )
                        # Opt-in write-side TRACE (Subtask 12). ``forced``
                        # is read off the decision (the policy computed
                        # it): admitted despite max_sim >= threshold means
                        # the bootstrap fail-open forced it.
                        if getattr(
                            self, "_gate_trace_enabled", False
                        ):
                            _handle = novelty_decision.handle
                            _arm = (
                                _handle[1]
                                if _handle and len(_handle) > 1
                                else -1
                            )
                            _ms = (
                                _handle[4]
                                if _handle and len(_handle) > 4
                                else None
                            )
                            _thr = (
                                _handle[5]
                                if _handle and len(_handle) > 5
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
                                _arm,
                                _forced,
                            )
                # Episode ``write`` event (Subtask 8). ``admit`` when the
                # provider stored it (memory_id present); build the
                # extraction-token payload (native mode) combining the
                # fixed-tokenizer prompt count (primary) with the
                # provider-reported usage (secondary). Best-effort no-op
                # on __new__-built managers.
                _stored_id = (
                    getattr(resp, "memory_id", None)
                    if resp is not None else None
                )
                _extraction_payload = self._build_extraction_tokens(
                    memory_note, _extraction_usage
                )
                self._log_write_episode(
                    query=query, memory_note=memory_note,
                    novelty_decision=novelty_decision,
                    decision="admit" if _stored_id else "reject",
                    memory_id=_stored_id,
                    user_id=barrier_user_id,
                    extraction_tokens=_extraction_payload,
                    tier_info=self._write_tier_info(
                        memory_note, barrier_user_id, novelty_decision,
                        probation=_probation,
                    ) if _stored_id else None,
                )
                if _stored_id:
                    self._note_admitted_text(memory_note, barrier_user_id)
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
            return self._update_memory(memory_syscall)
        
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
            # Retrieve gates (Subtask 6: via the pluggable gate policy).
            # When gating is active, filter results via the similarity +
            # redundancy gates before returning. When the policy is
            # NonePolicy (or native mode) this block is skipped and the
            # provider's results are returned unchanged (frozen
            # baseline). Only applied to successful responses that carry
            # search_results.
            #
            # Syscall-path retrievals are benchmark instrumentation
            # (audit probe + SDK-agent search_memories) whose output
            # never reaches the assistant's judged content — so they are
            # NOT reward-eligible (blast-radius check, Subtask 7): the
            # sole reward-eligible retrieve gate is the ContextInjector,
            # which bypasses address_request. The gate still FILTERS
            # here; it just records nothing (record_decisions=False).
            if (
                self._gates_active()
                and getattr(resp, "success", False)
                and getattr(resp, "search_results", None)
            ):
                resp.search_results = self._apply_retrieval_policy(
                    resp.search_results, query, record_decisions=False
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
        # Episode ``reward`` + ``store_count`` events (Subtask 8). Both
        # fire for every policy mode. store_count is the ungated
        # memories-written metric (counted directly from the store).
        # No-op on __new__-built managers (no _episode_logger).
        self._log_reward_episode(trial_metadata, reward_value)
        self._log_store_count_episode(trial_metadata)
        logger.info(
            "report_reward: memory_ids_involved=%s, reward_value=%s, "
            "trial_metadata=%s",
            memory_ids_involved,
            reward_value,
            trial_metadata,
        )

        # Only route into the policy when it records rewards (LinUCB).
        # For none/static there is nothing to update and
        # _pending_reward_decisions is empty (fast/no-op path).
        # ``getattr`` default keeps managers built via ``__new__`` /
        # bypassed ``__init__`` (tests) on the safe no-op path.
        _policy = getattr(self, "gate_policy", None)
        if _policy is None or not getattr(
            _policy, "records_rewards", False
        ):
            return

        _trace = getattr(self, "_gate_trace_enabled", False)

        # --- Collect (pop) every GateDecision credited in THIS trial ---
        # Pop-on-reward / consume-once semantics are unchanged; only the
        # credit math now lives inside the policy's ``update`` (equal
        # split, P2-C, P1-A V3, reward normalization). We collect the
        # decisions from three sources — memory-keyed, __empty__{tid},
        # and __injector__{tid} — exactly as before.
        collected: list = []
        touched_ids: list = []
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
                collected.append(decision)
                if memory_id not in touched_ids:
                    touched_ids.append(memory_id)

        # Also replay the trial-scoped ``__empty__{trial_id}`` and
        # ``__injector__{trial_id}`` decisions (the retrieve-gate
        # decisions the syscall-empty and injector paths recorded).
        # Popped (consume-once) exactly like memory-keyed decisions.
        trial_id_meta = trial_metadata.get("trial_id")
        if trial_id_meta is not None:
            for key in (
                self._empty_reward_key(trial_id_meta),
                self._injector_reward_key(trial_id_meta),
            ):
                for decision in (
                    self._pending_reward_decisions.pop(key, None) or []
                ):
                    collected.append(decision)
                    if key not in touched_ids:
                        touched_ids.append(key)

        # --- Delegate the credit math to the policy ---
        # The policy owns equal-split, P2-C novelty zeroing, P1-A V3
        # counterfactual zeroing, reward normalization, and reward-event
        # logging (using each decision's ``decision_id`` as the logged
        # memory_id). Returns the number of bandit updates applied.
        updates = _policy.update(
            collected, reward_value, trial_metadata
        )
        if updates > 0:
            reward_trial_id = trial_metadata.get("trial_id")
            # ``bandits=`` field restored (Subtask 6 follow-up): the
            # sorted set of bandit names credited this trial, matching
            # the pre-refactor summary line. Derived from the collected
            # decisions' handles ([0] = bandit_name).
            touched_bandits = sorted({
                d.handle[0]
                for d in collected
                if getattr(d, "handle", None)
            })
            logger.info(
                "report_reward: reward applied to %d arm(s) for "
                "trial_id=%s reward=%s bandits=%s memory_ids=%s",
                updates,
                reward_trial_id,
                reward_value,
                touched_bandits,
                touched_ids,
            )
        logger.info(
            "report_reward: applied %d bandit update(s); "
            "pending_decisions now tracks %d memory_id(s)",
            updates,
            len(self._pending_reward_decisions),
        )
        return
