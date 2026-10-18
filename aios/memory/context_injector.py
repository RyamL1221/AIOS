"""
Context Injector for the AIOS personalization pipeline.

Retrieves relevant memories from the configured memory provider and
prepends them as a system message to the LLM query's message list,
enabling personalized agent responses based on prior interactions.
"""
import logging
from typing import TYPE_CHECKING, Optional

from cerebrum.llm.apis import LLMQuery
from cerebrum.memory.apis import MemoryQuery

from aios.memory.memory_formatter import format_memory
from aios.memory.write_barrier import WaitOutcome

if TYPE_CHECKING:
    from aios.memory.manager import MemoryManager

logger = logging.getLogger(__name__)


class ContextInjector:
    """Retrieves relevant memories and injects them into LLM
    query messages.

    Uses the memory provider's ``retrieve_memory`` operation to
    find memories scoped to the requesting agent, filters by
    relevance score, formats them into a delimited system message,
    and prepends it at index 0 of the query's message list.
    """

    def __init__(
        self,
        memory_manager: "MemoryManager",
        config: dict,
    ) -> None:
        """
        Args:
            memory_manager: Initialized MemoryManager instance.
            config: Memory config section from config.yaml.
        """
        self.memory_manager = memory_manager
        self.enabled = config.get("auto_inject", False)
        self.max_memories = config.get(
            "max_injected_memories", 5
        )
        self.relevance_threshold = config.get(
            "relevance_threshold", 0.5
        )
        self.max_tokens = config.get("max_memory_tokens", 1500)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def inject(
        self,
        agent_name: str,
        query: LLMQuery,
        user_id: Optional[str] = None,
        trial_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> "tuple[LLMQuery, dict]":
        """Retrieve relevant memories and prepend as a system
        message, returning diagnostics alongside the query.

        Args:
            agent_name: The agent making the LLM request.
            query: The LLM query to inject memories into.
            user_id: Optional per-request end-user identity.
                When provided, memory retrieval is scoped to
                this user_id directly. Cross-agent shared memory
                retrieval is ONLY triggered when this parameter
                is a non-empty string different from agent_name.
                When absent or None, only the agent's own
                memories are retrieved (no shared injection).

        Retrieval behavior:

        - **Own memories**: Always retrieved, scoped by
          ``agent_name`` as owner_agent. Uses ``user_id`` as
          the query filter when available, falls back to
          ``agent_name`` for backward compatibility.
        - **Shared memories**: Only retrieved when an explicit
          ``user_id`` is provided. Uses ``user_id`` as the
          filter with ``sharing_policy="shared"``. The
          ``agent_name`` is NEVER used as a user_id for
          shared retrieval.

        Returns ``(query, diagnostics)`` in all code paths:

        - **disabled**: ``auto_inject_enabled=False``, counts
          at 0, empty lists, tokens unchanged.
        - **happy path**: fully populated diagnostics.
        - **exception**: ``injected_count`` forced to 0,
          partially-filled diagnostics.
        """
        if not self.enabled:
            tokens = self._estimate_tokens(
                self._serialize_messages(query.messages)
            )
            return (query, {
                "auto_inject_enabled": False,
                "candidate_count": 0,
                "injected_count": 0,
                "source_agents": [],
                "memory_types": [],
                "prompt_tokens_before": tokens,
                "prompt_tokens_after": tokens,
                "resolved_user_id": None,
                "barrier_waits": [],
            })

        diagnostics: dict = {
            "auto_inject_enabled": True,
            "candidate_count": 0,
            "injected_count": 0,
            "source_agents": [],
            "memory_types": [],
            "prompt_tokens_before": 0,
            "prompt_tokens_after": 0,
            "resolved_user_id": None,
            "barrier_waits": [],
        }

        try:
            diagnostics["prompt_tokens_before"] = (
                self._estimate_tokens(
                    self._serialize_messages(
                        query.messages
                    )
                )
            )

            user_text = self._extract_latest_user_message(
                query.messages
            )
            if user_text is None:
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
                return (query, diagnostics)

            # === Resolve user_id BEFORE own-memory query ===
            # Use the explicit per-request user_id when
            # available. This ensures memory retrieval is
            # scoped to the correct end-user. Without it,
            # only own-agent memories are retrieved (no
            # cross-agent shared retrieval).
            resolved_user_id = self._resolve_user_id(
                agent_name, request_user_id=user_id,
            )

            # Use resolved_user_id for own-memory query when
            # available; fall back to agent_name for backward
            # compatibility (single-user deployments with no
            # per-request identity). NOTE: agent_name is ONLY
            # used for the own-memory path (scoped by
            # owner_agent); it is NEVER used for cross-agent
            # shared-memory retrieval.
            own_query_user_id = (
                resolved_user_id or agent_name
            )

            # Retrieve memories scoped to the resolved
            # end-user (or agent_name as fallback).
            mem_query_params = {
                "content": user_text,
                "k": self.max_memories,
                "agent_name": agent_name,
                "user_id": own_query_user_id,
            }
            # Thread the per-request trial_id (benchmark harness only)
            # onto the retrieve query so MemoryManager._extract_trial_id
            # can read it. Used by the retrieve gate to key reward
            # decisions to the trial (Subtask 7 flips the gate call to
            # record under __injector__{trial_id}). None in live chat,
            # in which case the key is simply absent. Subtask 6 = plumbing
            # only; the gate call below is still record_decisions=False.
            if trial_id is not None:
                mem_query_params["trial_id"] = trial_id
            # Thread run_id (Subtask 8) so the retrieve-gate episode
            # event scopes to the harness run (mirrors trial_id).
            if run_id is not None:
                mem_query_params["run_id"] = run_id
            mem_query = MemoryQuery(
                operation_type="retrieve_memory",
                params=mem_query_params,
            )
            # Wait for any pending writes scoped to
            # own_query_user_id to drain before retrieval.
            # Kernel-internal retrievals bypass the syscall
            # path, so the executor's acceptance-time
            # stamping never runs for them; this inline
            # wait restores write-before-read ordering.
            # The outcome is recorded in
            # ``diagnostics["barrier_waits"]`` when the
            # wait actually ran (i.e., not BYPASSED) so
            # callers can correlate retrieval latency with
            # barrier activity.
            own_wait_outcome = self._await_pending_writes(
                own_query_user_id
            )
            if own_wait_outcome is not WaitOutcome.BYPASSED:
                diagnostics["barrier_waits"].append({
                    "user_id": own_query_user_id,
                    "outcome": own_wait_outcome.name,
                })
            response = (
                self.memory_manager.provider.retrieve_memory(
                    mem_query
                )
            )

            own_results = []
            if response.success and response.search_results:
                own_results = response.search_results
                logger.info(
                    "Retrieved %d own memories for agent=%s"
                    " (user_id=%s)",
                    len(own_results),
                    agent_name,
                    own_query_user_id,
                )

            # --- Cross-agent shared memory retrieval ---
            # The pre-resolved user_id is authoritative for
            # the shared-memory path. Shared retrieval is
            # ONLY attempted when an explicit user_id was
            # provided in the request. When resolved_user_id
            # is None (no per-request identity), shared
            # retrieval is skipped entirely — agent_name is
            # NEVER substituted as a user_id here.
            derived_user_id = resolved_user_id

            # Record resolved_user_id in diagnostics when
            # it differs from agent_name.
            if resolved_user_id and resolved_user_id != agent_name:
                diagnostics["resolved_user_id"] = (
                    resolved_user_id
                )

            results = list(own_results)

            if (
                derived_user_id
                and derived_user_id != agent_name
            ):
                # Wait for any pending writes scoped to the
                # cross-agent ``user_id`` to drain before the
                # shared retrieval. Mirrors the agent-scoped
                # wait above (task 7.2) and closes the
                # auto-inject race documented in
                # test_write_barrier_exploration.py case 2:
                # without this wait, ``ProfileAgent`` /
                # ``TaskAgent`` shared writes parked at the
                # provider would be missed by the injector
                # because kernel-internal retrievals bypass
                # the syscall path's acceptance-time stamping.
                # Outcome is recorded in
                # ``diagnostics["barrier_waits"]`` when the wait
                # actually ran (i.e., not BYPASSED).
                shared_wait_outcome = (
                    self._await_pending_writes(
                        derived_user_id
                    )
                )
                if shared_wait_outcome is not WaitOutcome.BYPASSED:
                    diagnostics["barrier_waits"].append({
                        "user_id": derived_user_id,
                        "outcome": shared_wait_outcome.name,
                    })
                shared = self._retrieve_shared_memories(
                    user_text, derived_user_id, agent_name,
                    trial_id=trial_id
                )
                if shared:
                    results = self._merge_and_deduplicate(
                        own_results, shared
                    )
                    shared_agents = list({
                        (m.get("metadata") or {}).get(
                            "owner_agent", ""
                        )
                        for m in shared
                        if (m.get("metadata") or {}).get(
                            "owner_agent", ""
                        )
                    })
                    logger.info(
                        "Retrieved %d shared memories for "
                        "user_id=%s from agents: %s",
                        len(shared),
                        derived_user_id,
                        shared_agents,
                    )

            if not results:
                logger.info(
                    "No memories retrieved for agent=%s "
                    "(resolved_user_id=%s)",
                    agent_name,
                    derived_user_id,
                )
                # EMPTY-RETRIEVAL REWARD FIX (Subtask 7): even with zero
                # candidates, the adaptive injector gate must still record
                # a decision under __injector__{tid} so the emptying/empty
                # case is penalized (this was the historical "empty
                # retrieval records nothing" gap). The gate call is a
                # no-op filter on an empty list but records the arm.
                # Static path records nothing by design, so skip it here.
                mm = self.memory_manager
                if (
                    mm._gates_active()
                    and getattr(mm.gate_policy, "records_rewards", False)
                    and trial_id is not None
                ):
                    mm._apply_retrieval_policy(
                        [], mem_query,
                        record_decisions=True,
                        decision_key_kind="injector",
                    )
                    logger.info(
                        "Injector gate (empty retrieval): recorded "
                        "decision under trial_id=%s for agent=%s",
                        trial_id, agent_name,
                    )
                # Episode ``injection`` event (Subtask 8 follow-up): the
                # injector RAN retrieval (it just found zero candidates),
                # so an injection event must still be emitted — empty
                # list, zero block tokens. Redundancy detail is null (the
                # redundancy gate never ran on a zero-candidate set).
                self._log_injection_episode(
                    agent_name=agent_name,
                    user_id=derived_user_id,
                    trial_id=trial_id,
                    run_id=run_id,
                    query=query,
                    injected=[],
                    block_text="",
                    redundancy_detail=None,
                )
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
                return (query, diagnostics)

            # candidate_count = merged set before filtering
            diagnostics["candidate_count"] = len(results)
            # Opt-in injector TRACE stage-count capture (Subtask 12).
            # Trace-only dict; never affects behavior or return values.
            _gt_stages = {"candidates": len(results)}

            logger.info(
                "Injection pipeline for agent=%s: "
                "resolved_user_id=%s, own=%d, "
                "candidates=%d",
                agent_name,
                derived_user_id,
                len(own_results),
                len(results),
            )

            # === Retrieve-time gate (adaptive / static) ===
            # Run the similarity + redundancy gate on the MERGED
            # own+shared set BEFORE the injector's fixed filters, so the
            # gate causally affects what the assistant is injected with
            # (Subtasks 1-2 design; this closes the gate-bypass on the
            # injection path). Guarded with the SAME flag pattern the
            # syscall path uses (address_request), so when both flags are
            # off this block is skipped and injection is byte-for-byte
            # unchanged. ``_apply_retrieval_policy`` does NOT check the
            # flags itself — the caller must, exactly as address_request
            # does.
            #
            # The injector is the SOLE reward-eligible retrieve gate
            # (Subtask 5/7): the adaptive call passes record_decisions=True
            # + decision_key_kind="injector", so its similarity/redundancy
            # arm choices are recorded under __injector__{trial_id} and
            # later credited via report_reward. (No trial_id -> the gate
            # records nothing; live chat has no reward loop.) The syscall
            # path (address_request) is now record_decisions=False, so the
            # injector does not double-count with the audit/SDK-agent
            # retrievals. The static path records nothing by design.
            logger.info(
                "Injector gate call site: agent=%s trial_id=%s "
                "(on mem_query.params=%s)",
                agent_name,
                trial_id,
                mem_query.params.get("trial_id"),
            )
            mm = self.memory_manager
            # Snapshot the merged candidate set BEFORE the gate so the
            # episode ``retrieval`` + ``injection`` events can report the
            # candidates and the ids the gate removed (Subtask 8). Copy
            # is shallow (dicts are read-only here).
            _pre_gate_results = list(results)
            # Redundancy detail for the episode ``injection`` event
            # (Subtask 8 follow-up). Stays None when the redundancy gate
            # does NOT run (none / native / gate inactive) so the event
            # can distinguish "not computed" (null) from "no pairs" ([]).
            _redundancy_detail = None
            # Retrieve gate via the pluggable gate policy (Subtask 6).
            # ``_gates_active()`` folds in the native-mode bypass and the
            # NonePolicy baseline, so when neither applies the injection
            # is byte-for-byte unchanged. The unified
            # ``_apply_retrieval_policy`` runs the policy's similarity +
            # redundancy gates; the injector is the SOLE reward-eligible
            # retrieve gate (record_decisions=True, injector key).
            if mm._gates_active() and results:
                _redundancy_detail = {}
                results = mm._apply_retrieval_policy(
                    results, mem_query,
                    record_decisions=True,
                    decision_key_kind="injector",
                    detail_out=_redundancy_detail,
                )
                logger.info(
                    "Injection gate for agent=%s: after_gate=%d "
                    "(from %d candidates)",
                    agent_name,
                    len(results),
                    diagnostics["candidate_count"],
                )

            # Episode ``retrieval`` event (Subtask 8): the merged
            # candidates and the ids the retrieve gate kept. Best-effort
            # no-op on golden-harness managers (no _episode_logger).
            self._log_retrieval_episode(
                user_id=derived_user_id,
                trial_id=trial_id,
                run_id=run_id,
                query=query,
                user_text=user_text,
                candidates=_pre_gate_results,
                kept=results,
                gate_detail=_redundancy_detail,
            )

            # Single-emission helper for the episode ``injection`` event
            # (Subtask 8 follow-up). The injector RAN retrieval on every
            # path from here on (including the empty early returns), so
            # exactly ONE injection event must be emitted regardless of
            # which return path is taken — an empty injection is recorded
            # as injected=[] with memory_block_tokens=0. ``_emitted`` is a
            # one-element list so the closure can flip it (no nonlocal).
            _emitted = [False]

            def _finish(injected_list, block_str):
                # Expose the injected memories' ids+texts on diagnostics
                # so the post-response usage labeler (Subtask 9) can score
                # them without re-fetching. Additive key; the injector
                # golden harness reads only injected_count/source_agents/
                # memory_types, so this does not affect it.
                diagnostics["injected_texts"] = [
                    {
                        "memory_id": (
                            m.get("memory_id") or m.get("id")
                        ),
                        "text": m.get("content", ""),
                        "memory_type": (
                            m.get("metadata") or {}
                        ).get("memory_type", ""),
                    }
                    for m in (injected_list or [])
                    if isinstance(m, dict)
                ]
                # Usage labeler v2 (Subtask 15): the trial's candidates
                # (formatted like injected memories) and the query, so
                # it can score what is specific to each memory.
                diagnostics["context_texts"] = self._context_texts(
                    _pre_gate_results)
                diagnostics["query_text"] = user_text
                if not _emitted[0]:
                    _emitted[0] = True
                    self._log_injection_episode(
                        agent_name=agent_name,
                        user_id=derived_user_id,
                        trial_id=trial_id,
                        run_id=run_id,
                        query=query,
                        injected=injected_list,
                        block_text=block_str,
                        redundancy_detail=_redundancy_detail,
                    )
                return (query, diagnostics)

            # ``after_gate`` trace stage (Subtask 2): the memory set that
            # SURVIVED the reward-eligible retrieve gate, recorded BEFORE
            # any fixed injector filter runs. This makes gate removals
            # (candidates -> after_gate) distinguishable from
            # fixed-filter removals (after_gate -> after_relevance/...),
            # which the old trace conflated. When neither gate flag is
            # on, the block above is skipped and ``after_gate`` equals
            # ``candidates`` (no gate ran) — the honest value.
            _gt_stages["after_gate"] = len(results)
            # Snapshot the post-gate memory ids so the fixed filters
            # below can WARN if they ever drop something the gate KEPT.
            # These filters are expected to be inert on the current
            # provider (relevance compares ``score`` which is None;
            # token budget rarely trips); the WARNING is a tripwire that
            # fires immediately if a provider change makes them active
            # and lets a fixed filter override a gate decision.
            _post_gate_ids = self._memory_id_set(results)

            # Filter by relevance threshold.
            #
            # NATIVE MODE: skip this filter entirely. Mem0's score is
            # real in native mode, and off-the-shelf Mem0 does NOT apply
            # a kernel-side relevance cutoff — applying one here would
            # make the filter start acting (native Mem0 doesn't). Keep
            # every result; the injector's formatting, max_memories, and
            # token budget still run below so the injection format and
            # budget match across conditions.
            _native = getattr(
                self.memory_manager, "_mem0_native_mode", False
            )
            filtered = []
            for mem in results:
                score = mem.get("score")
                if _native:
                    filtered.append(mem)
                    continue
                if score is None:
                    filtered.append(mem)
                elif score >= self.relevance_threshold:
                    filtered.append(mem)
                else:
                    # A post-gate memory being dropped by the relevance
                    # filter means a FIXED filter is overriding a gate
                    # decision — surface it loudly (tripwire). Inert
                    # today (score is None on the Mem0 get_all path), so
                    # this never fires in the current configuration.
                    if self._is_post_gate(mem, _post_gate_ids):
                        logger.warning(
                            "FIXED FILTER OVERRODE GATE: relevance "
                            "filter dropped a gate-passed memory "
                            "(id=%s, score=%.3f < threshold=%.3f, "
                            "stage=after_relevance, agent=%s)",
                            self._memory_id_of(mem),
                            score,
                            self.relevance_threshold,
                            agent_name,
                        )
                    logger.debug(
                        "Excluded memory (score=%.3f < "
                        "threshold=%.3f): %s",
                        score,
                        self.relevance_threshold,
                        (mem.get("content", ""))[:60],
                    )

            logger.info(
                "Injection filtering for agent=%s: "
                "after_relevance=%d (threshold=%.2f), "
                "max_memories=%d",
                agent_name,
                len(filtered),
                self.relevance_threshold,
                self.max_memories,
            )
            _gt_stages["after_relevance"] = len(filtered)

            if not filtered:
                logger.info(
                    "All memories excluded by relevance "
                    "threshold for agent=%s "
                    "(resolved_user_id=%s)",
                    agent_name,
                    derived_user_id,
                )
                # Opt-in injector TRACE (Subtask 12/13); preceding
                # statement — the return below is UNCHANGED.
                if getattr(
                    self.memory_manager, "_gate_trace_enabled", False
                ):
                    self._trace_injector(
                        agent_name, resolved_user_id, _gt_stages, [],
                    )
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
                # Injector ran → emit an empty injection event once.
                return _finish([], "")

            # --- User-partition filter (defense in depth) ---
            # Exclude any memory whose metadata user_id does
            # not match the resolved request identity. This
            # prevents cross-user leakage even if the upstream
            # provider returns incorrectly scoped results
            # (e.g., misconfigured collection routing, weakened
            # Mem0 filter, or a future provider that combines
            # user collections).
            #
            # Fail-closed: memories with missing or empty
            # user_id are excluded when a resolved identity
            # exists. This avoids silently treating unscoped
            # memories as belonging to the current user.
            user_partition_id = own_query_user_id
            pre_user_filter_count = len(filtered)
            filtered = [
                mem for mem in filtered
                if (mem.get("metadata") or {}).get(
                    "user_id", ""
                ) == user_partition_id
            ]

            if len(filtered) < pre_user_filter_count:
                logger.info(
                    "User-partition filter for agent=%s: "
                    "retained %d/%d (partition_id=%s)",
                    agent_name,
                    len(filtered),
                    pre_user_filter_count,
                    user_partition_id,
                )

            _gt_stages["after_user_filter"] = len(filtered)

            if not filtered:
                logger.info(
                    "All memories excluded by user-partition "
                    "filter for agent=%s "
                    "(resolved_user_id=%s)",
                    agent_name,
                    derived_user_id,
                )
                # Opt-in injector TRACE (Subtask 12/13); preceding
                # statement — the return below is UNCHANGED.
                if getattr(
                    self.memory_manager, "_gate_trace_enabled", False
                ):
                    self._trace_injector(
                        agent_name, resolved_user_id, _gt_stages, [],
                    )
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
                # Injector ran → emit an empty injection event once.
                return _finish([], "")

            # Enforce sharing_policy: exclude cross-agent
            # private memories. Per-user collections contain
            # ALL memories for a user_id; this filter ensures
            # only the agent's own memories and explicitly
            # shared memories are visible.
            filtered = [
                mem for mem in filtered
                if (
                    (mem.get("metadata") or {}).get(
                        "owner_agent", ""
                    ) == agent_name
                    or (mem.get("metadata") or {}).get(
                        "sharing_policy", "private"
                    ) == "shared"
                )
            ]

            _gt_stages["after_sharing"] = len(filtered)

            if not filtered:
                logger.info(
                    "All memories excluded by sharing "
                    "policy for agent=%s "
                    "(resolved_user_id=%s)",
                    agent_name,
                    derived_user_id,
                )
                # Opt-in injector TRACE (Subtask 12/13); preceding
                # statement — the return below is UNCHANGED.
                if getattr(
                    self.memory_manager, "_gate_trace_enabled", False
                ):
                    self._trace_injector(
                        agent_name, resolved_user_id, _gt_stages, [],
                    )
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
                # Injector ran → emit an empty injection event once.
                return _finish([], "")

            # Sort by score descending (most relevant first)
            filtered.sort(
                key=lambda m: m.get("score") or 0,
                reverse=True,
            )

            # Format memory content to natural language
            formatted_memories = []
            for mem in filtered:
                formatted = dict(mem)  # shallow copy
                try:
                    formatted["content"] = format_memory(
                        mem.get("content", ""),
                        mem.get("metadata", {}),
                    )
                except Exception:
                    logger.warning(
                        "Memory formatting failed, "
                        "using raw content",
                        exc_info=True,
                    )
                formatted_memories.append(formatted)
            filtered = formatted_memories

            _gt_stages["after_max_memories"] = len(filtered)

            # Truncate by token budget. Snapshot ids before/after so we
            # can WARN when the token trim drops a memory that PASSED the
            # gate (a fixed filter overriding a gate decision). The trim
            # itself is unchanged — it still drops lowest-ranked first.
            _pre_trim = list(filtered)
            filtered = self._truncate_by_token_budget(
                filtered
            )
            self._warn_token_budget_dropped_gate_memories(
                _pre_trim, filtered, _post_gate_ids, agent_name
            )
            _gt_stages["after_token_budget"] = len(filtered)

            if not filtered:
                if getattr(
                    self.memory_manager, "_gate_trace_enabled", False
                ):
                    self._trace_injector(
                        agent_name, resolved_user_id, _gt_stages, [],
                    )
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
                # Injector ran → emit an empty injection event once.
                return _finish([], "")

            # Record injected_count after all filtering
            diagnostics["injected_count"] = len(filtered)

            # Extract unique source_agents and memory_types
            agents: set = set()
            types: set = set()
            for mem in filtered:
                meta = mem.get("metadata") or {}
                oa = meta.get("owner_agent", "")
                if oa:
                    agents.add(oa)
                mt = meta.get("memory_type", "")
                if mt:
                    types.add(mt)
            diagnostics["source_agents"] = list(agents)
            diagnostics["memory_types"] = list(types)

            # Build and prepend the system message
            block = self._format_memory_block(filtered)
            system_msg = {
                "role": "system",
                "content": block,
            }
            query.messages = [system_msg] + query.messages

            diagnostics["prompt_tokens_after"] = (
                self._estimate_tokens(
                    self._serialize_messages(
                        query.messages
                    )
                )
            )

            logger.info(
                "Injected %d memories (%d own + %d shared) "
                "for agent=%s, resolved_user_id=%s",
                len(filtered),
                sum(
                    1 for m in filtered
                    if (m.get("metadata") or {}).get(
                        "owner_agent", ""
                    ) == agent_name
                ),
                sum(
                    1 for m in filtered
                    if (m.get("metadata") or {}).get(
                        "owner_agent", ""
                    ) != agent_name
                ),
                agent_name,
                derived_user_id,
            )
            # Opt-in injector TRACE (Subtask 12; purely additive).
            if getattr(
                self.memory_manager, "_gate_trace_enabled", False
            ):
                injected_list = self._trace_injector(
                    agent_name, resolved_user_id, _gt_stages, filtered,
                )
                diagnostics["injected_memories"] = injected_list

            # Episode ``injection`` event (Subtask 8). Emitted via the
            # single-emission ``_finish`` helper so exactly one injection
            # event is written per injector run (this happy path plus all
            # the empty early-returns above). Records injected ids+texts,
            # the memory-block text + fixed-tokenizer count, and the
            # redundancy detail (drops + full pairwise) captured from the
            # gate. Best-effort no-op on golden-harness managers.
            return _finish(filtered, block)

        except Exception:
            logger.warning(
                "Context injection failed for agent=%s "
                "(resolved_user_id=%s)",
                agent_name,
                diagnostics.get("resolved_user_id"),
                exc_info=True,
            )
            diagnostics["injected_count"] = 0
            # If prompt_tokens_after was never set, match
            # prompt_tokens_before (query was not modified).
            if diagnostics["prompt_tokens_after"] == 0:
                diagnostics["prompt_tokens_after"] = (
                    diagnostics["prompt_tokens_before"]
                )
            return (query, diagnostics)

    # ------------------------------------------------------------------
    # Episode-log emission (Subtask 8) — best-effort, never raises
    # ------------------------------------------------------------------
    def _episode_logger(self):
        """Return the manager's wired episode logger, or None.

        None on managers built via ``__new__`` (golden harness), so the
        emitters below are pure no-ops there and injection stays
        byte-for-byte unchanged for the golden equivalence tests.
        """
        el = getattr(self.memory_manager, "_episode_logger", None)
        if el is None or not getattr(el, "enabled", False):
            return None
        return el

    def _episode_llm_core(self):
        return getattr(self.memory_manager, "_latest_llm_core", None)

    def _log_retrieval_episode(
        self, *, user_id, trial_id, run_id, query, user_text,
        candidates, kept, gate_detail=None,
    ) -> None:
        el = self._episode_logger()
        if el is None:
            return
        try:
            from aios.memory.learner.episodes import count_tokens

            cand = []
            for m in candidates:
                if not isinstance(m, dict):
                    continue
                cand.append({
                    "id": m.get("memory_id") or m.get("id"),
                    # The value the gate compared against (gate scale).
                    "score": m.get("similarity"),
                    # Raw cosine where the provider exposes it.
                    "raw_cosine": m.get("raw_cosine"),
                    # Subtask 11: candidate text, so miss-attribution can
                    # match a missing fact to a retrieved-but-dropped
                    # candidate (retrieval_gate / injection_gate / the
                    # retrieval_miss distinction).
                    "text": m.get("content", "") or m.get("text", ""),
                    # Subtask 16: per-type thresholds apply by this.
                    "memory_type": (m.get("metadata") or {}).get(
                        "memory_type") or "",
                })
            kept_ids = [
                (m.get("memory_id") or m.get("id"))
                for m in kept if isinstance(m, dict)
            ]
            el.log_retrieval(
                run_id=run_id, trial_id=trial_id, user_id=user_id,
                llm_core=self._episode_llm_core(),
                query_tokens=count_tokens(user_text),
                candidates=cand, kept_ids=kept_ids,
                # The thresholds the retrieve gates applied (Subtask 15);
                # null when no gate ran (none / native / no candidates).
                threshold=(gate_detail or {}).get("similarity_threshold"),
                redundancy_threshold=(gate_detail or {}).get(
                    "redundancy_threshold"),
                thresholds_by_type=(gate_detail or {}).get(
                    "similarity_thresholds_by_type"),
                settings_version=(gate_detail or {}).get(
                    "settings_version"),
            )
        except Exception:  # pragma: no cover - defensive
            pass

    def _log_injection_episode(
        self, *, agent_name, user_id, trial_id, run_id, query,
        injected, block_text, redundancy_detail=None,
    ) -> None:
        el = self._episode_logger()
        if el is None:
            return
        try:
            from aios.memory.learner.episodes import count_tokens

            injected_payload = []
            for m in injected:
                if not isinstance(m, dict):
                    continue
                injected_payload.append({
                    "id": m.get("memory_id") or m.get("id"),
                    "text": m.get("content", ""),
                })
            # Redundancy detail (Subtask 8 follow-up). ``redundancy_detail``
            # is the dict populated by ``_apply_retrieval_policy`` when the
            # redundancy gate ran; None when it did NOT (none / native /
            # gate inactive). Record null (not []) in the "not computed"
            # case so a consumer can distinguish it from "gate ran, no
            # drops / no pairs".
            if redundancy_detail is None:
                red_drops = None
                red_pairwise = None
            else:
                red_drops = redundancy_detail.get("redundancy_drops", [])
                red_pairwise = redundancy_detail.get(
                    "redundancy_pairwise", []
                )
            el.log_injection(
                run_id=run_id, trial_id=trial_id, user_id=user_id,
                llm_core=self._episode_llm_core(),
                injected=injected_payload,
                redundancy_drops=red_drops,
                redundancy_pairwise=red_pairwise,
                memory_block_text=block_text,
                memory_block_tokens=count_tokens(block_text),
            )
        except Exception:  # pragma: no cover - defensive
            pass

    def _trace_injector(self, agent_name, resolved_user_id, stages,
                        injected):
        """Emit the opt-in injector trace (Subtask 12) and return the
        structured injected-memory list. Called ONLY when
        ``memory_manager._gate_trace_enabled``; has no effect on
        behavior or return values (the caller decides whether to attach
        the returned list to diagnostics).
        """
        # ``after_gate`` (Subtask 2) is emitted between ``candidates``
        # and ``after_relevance`` — the count that survived the
        # reward-eligible retrieve gate, before any fixed filter. This
        # separates gate removals from fixed-filter removals. It defaults
        # to ``candidates`` when no gate ran (both flags off). The field
        # is a KEY=VALUE token like the others, so a tolerant key/value
        # parser is unaffected; a strict positional parser must be
        # updated (Cerebrum's parser is key-based — see the routing
        # verification report).
        logger.info(
            "INJECTOR_TRACE agent=%s resolved_user_id=%s candidates=%d "
            "after_gate=%d "
            "after_relevance=%d after_user_filter=%d after_sharing=%d "
            "after_max_memories=%d after_token_budget=%d",
            agent_name, resolved_user_id,
            stages.get("candidates", 0),
            stages.get("after_gate", stages.get("candidates", 0)),
            stages.get("after_relevance", 0),
            stages.get("after_user_filter", 0),
            stages.get("after_sharing", 0),
            stages.get("after_max_memories", 0),
            stages.get("after_token_budget", 0),
        )
        injected_list = []
        for m in injected:
            meta = m.get("metadata") or {}
            mid = m.get("memory_id") or m.get("id")
            owner = meta.get("owner_agent", "")
            own_or_shared = "own" if owner == agent_name else "shared"
            mtype = meta.get("memory_type", "")
            sim = m.get("score")
            logger.info(
                "INJECTOR_TRACE injected id=%s %s type=%s source=%s "
                "similarity=%s",
                mid, own_or_shared, mtype, owner,
                (f"{float(sim):.4f}" if sim is not None else "None"),
            )
            injected_list.append({
                "memory_id": mid,
                "own_or_shared": own_or_shared,
                "memory_type": mtype,
                "source_agent": owner,
                "similarity": (float(sim) if sim is not None else None),
            })
        return injected_list

    # ------------------------------------------------------------------
    # Cross-agent helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_user_id_from_results(
        results: list,
    ) -> Optional[str]:
        """Return the first non-empty ``user_id`` found in the
        metadata of *results*, or ``None`` if none exists."""
        for mem in results:
            meta = mem.get("metadata") or {}
            uid = meta.get("user_id")
            if uid:
                return uid
        return None

    def _resolve_user_id(
        self,
        agent_name: str,
        request_user_id: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the active end-user's user_id for memory
        retrieval scoping.

        Resolution:
        1. Explicit ``request_user_id`` from the current request
           (per-request identity from ``QueryRequest.user_id``).
        2. ``None`` — signals the caller to skip shared-memory
           retrieval and use ``agent_name`` only for own-memory
           queries (safe: scoped by owner_agent).

        **Invariant**: This method NEVER returns ``agent_name``.
        The agent name is not a valid user_id for cross-agent
        shared-memory retrieval. Returning it would cause the
        shared-memory path to query for memories belonging to
        a non-existent end-user named "assistant_agent", which
        is semantically wrong and would never match real user
        memories.

        When no ``request_user_id`` is provided, this method
        returns ``None`` rather than guessing from global state.
        The caller (``inject()``) uses ``agent_name`` as the
        own-memory query scope, which is safe because it only
        returns that agent's own memories — no cross-user
        contamination is possible.

        .. note:: Previous versions fell back to
           ``MemoryManager.latest_user_id`` or iterated
           ``known_user_ids``. Those fallbacks caused cross-user
           memory contamination in multi-user scenarios and have
           been removed.
        """
        # 1. Prefer explicit per-request user_id.
        if request_user_id and request_user_id != agent_name:
            logger.info(
                "user_id resolved from REQUEST: %s "
                "(agent=%s)",
                request_user_id,
                agent_name,
            )
            return request_user_id

        # No request-scoped identity available. Return None so
        # the caller falls back to agent_name (safe default).
        if not request_user_id:
            logger.debug(
                "No request-scoped user_id for context "
                "injection; skipping user-scoped retrieval "
                "(agent=%s)",
                agent_name,
            )

        return None

    def _retrieve_shared_memories(
        self,
        user_text: str,
        user_id: str,
        agent_name: str | None = None,
        trial_id: str | None = None,
    ) -> list:
        """Issue a second retrieval for shared memories from
        other agents that belong to *user_id*.

        Requests extra candidates from the provider because
        the native search ``top_k`` is applied *before* the
        ``_apply_sharing_filter`` post-filter.  Without the
        over-fetch, private conversation memories can fill
        the top-k slots and push shared profile/task memories
        out of the result set entirely.

        Returns an empty list on any failure so the caller can
        fall back to using only the agent's own memories.
        """
        # Over-fetch factor: request 4× the desired count so
        # that post-filtering by sharing_policy still yields
        # enough shared memories even when private conversation
        # memories dominate the relevance ranking.
        fetch_k = self.max_memories * 4
        try:
            params: dict = {
                "content": user_text,
                "k": fetch_k,
                "user_id": user_id,
                "sharing_policy": "shared",
            }
            if agent_name is not None:
                params["agent_name"] = agent_name
            # Thread trial_id onto the shared query too, for symmetry
            # with the own-path query (Subtask 6 plumbing). None in live
            # chat → key absent.
            if trial_id is not None:
                params["trial_id"] = trial_id
            shared_query = MemoryQuery(
                operation_type="retrieve_memory",
                params=params,
            )
            resp = (
                self.memory_manager.provider
                .retrieve_memory(shared_query)
            )
            if resp.success and resp.search_results:
                return resp.search_results
        except Exception:
            logger.debug(
                "Shared memory retrieval failed for "
                "user_id=%s",
                user_id,
                exc_info=True,
            )
        return []

    @staticmethod
    def _merge_and_deduplicate(
        own: list,
        shared: list,
    ) -> list:
        """Merge *own* and *shared* result lists, removing
        duplicates by memory content.

        Own memories always come first so they are never
        dropped in favour of a shared duplicate.
        """
        seen_content: set = set()
        merged: list = []

        for mem in own:
            content = mem.get("content", "")
            seen_content.add(content)
            merged.append(mem)

        for mem in shared:
            content = mem.get("content", "")
            if content not in seen_content:
                seen_content.add(content)
                merged.append(mem)

        return merged

    # ------------------------------------------------------------------
    # Write-barrier helpers
    # ------------------------------------------------------------------

    def _await_pending_writes(self, user_id):
        """Snapshot + wait against the per-user write barrier.

        Kernel-internal retrievals issued by ``inject`` bypass the
        ``MemorySyscall`` path, so the executor's acceptance-time
        stamping never runs for them. This helper performs the
        equivalent ``snapshot`` / ``wait_until_drained`` pair inline,
        immediately before each ``provider.retrieve_memory`` call,
        so a retrieval scoped to ``user_id = U`` cannot be served
        while ``create_memory`` operations for the same ``user_id``
        accepted before it remain uncommitted.

        Short-circuits to ``WaitOutcome.BYPASSED`` (without
        acquiring any lock) when:

        - ``user_id`` is empty/``None`` -- legacy agent-scoped
          retrievals never wait (Clause 3.3).
        - ``self.memory_manager`` has no ``barrier`` attribute --
          defense-in-depth for test doubles or older managers.
        - The barrier is disabled via
          ``memory.write_barrier.enabled: false`` -- the kill-switch
          path takes the existing fast path byte-for-byte.

        The empty-user_id and missing-barrier short-circuits keep
        this helper cheap on the fast path so it can be called
        unconditionally before each retrieval.

        Returns the ``WaitOutcome`` so the caller can record
        non-BYPASSED waits in ``diagnostics["barrier_waits"]``.
        """
        if not user_id:
            return WaitOutcome.BYPASSED
        barrier = getattr(self.memory_manager, "barrier", None)
        if barrier is None:
            return WaitOutcome.BYPASSED
        seq = barrier.snapshot(user_id)
        return barrier.wait_until_drained(user_id, seq)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Fixed-filter tripwire helpers (Subtask 2)
    # ------------------------------------------------------------------

    @staticmethod
    def _memory_id_of(mem: dict) -> Optional[str]:
        """Return a memory's id (``memory_id`` or ``id``), or None."""
        if not isinstance(mem, dict):
            return None
        return mem.get("memory_id") or mem.get("id")

    @classmethod
    def _memory_id_set(cls, memories: list) -> set:
        """Set of non-None memory ids in *memories* (post-gate snapshot)."""
        ids = set()
        for m in memories or []:
            mid = cls._memory_id_of(m)
            if mid is not None:
                ids.add(mid)
        return ids

    @classmethod
    def _is_post_gate(cls, mem: dict, post_gate_ids: set) -> bool:
        """Whether *mem* was in the set that survived the retrieve gate.

        A memory with no id cannot be matched against the snapshot, so it
        is treated as NOT-post-gate (the WARNING is a tripwire; a
        false-negative on an id-less memory is preferable to a spurious
        warning). Today all provider results carry a ``memory_id``.
        """
        mid = cls._memory_id_of(mem)
        return mid is not None and mid in post_gate_ids

    @classmethod
    def _warn_token_budget_dropped_gate_memories(
        cls,
        pre_trim: list,
        post_trim: list,
        post_gate_ids: set,
        agent_name: str,
    ) -> None:
        """WARN for each gate-passed memory dropped by the token budget.

        Compares the pre- and post-trim lists; any dropped memory whose
        id was in the post-gate snapshot means a FIXED filter (the token
        budget) overrode a gate decision. Purely diagnostic — it does not
        change what the trim dropped (lowest-ranked first, unchanged).
        """
        kept_ids = cls._memory_id_set(post_trim)
        for mem in pre_trim:
            mid = cls._memory_id_of(mem)
            if (
                mid is not None
                and mid not in kept_ids
                and mid in post_gate_ids
            ):
                logger.warning(
                    "FIXED FILTER OVERRODE GATE: token budget dropped "
                    "a gate-passed memory (id=%s, "
                    "stage=after_token_budget, agent=%s)",
                    mid,
                    agent_name,
                )

    @staticmethod
    def _extract_latest_user_message(
        messages: list,
    ) -> Optional[str]:
        """Return the content of the last user-role message,
        or ``None`` if none exists."""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                return msg.get("content")
        return None

    @staticmethod
    def _context_texts(candidates) -> list:
        """``[{memory_id, text, memory_type}]`` of the retrieval
        candidates, formatted as they would be injected. Never raises."""
        out = []
        for m in candidates or []:
            try:
                if not isinstance(m, dict):
                    continue
                meta = m.get("metadata") or {}
                out.append({
                    "memory_id": m.get("memory_id") or m.get("id"),
                    "text": format_memory(m.get("content", "") or "",
                                          meta),
                    "memory_type": meta.get("memory_type", ""),
                })
            except Exception:  # pragma: no cover - defensive
                continue
        return out

    @staticmethod
    def _format_memory_block(
        memories: list,
    ) -> str:
        """Format memories into a delimited system message
        string."""
        lines = [
            "===== MEMORY CONTEXT =====",
            "The following are relevant memories from prior "
            "interactions with this user. Use them to "
            "personalize your response:",
            "",
        ]
        for mem in memories:
            ts = mem.get("timestamp", "unknown")
            content = mem.get("content", "")
            lines.append(f"- [{ts}] {content}")

        lines.append("")
        lines.append("===== END MEMORY CONTEXT =====")
        return "\n".join(lines)

    @staticmethod
    def _serialize_messages(messages: list) -> str:
        """Join all message content strings for token
        estimation."""
        return " ".join(
            m.get("content", "") for m in messages
        )

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        """Rough token estimate: words * 1.3."""
        return int(len(text.split()) * 1.3)

    def _truncate_by_token_budget(
        self,
        memories: list,
    ) -> list:
        """Remove least-relevant memories until the formatted
        block fits within ``max_tokens``.

        Memories are assumed to be sorted by score descending.
        We remove from the tail (lowest score) first.
        """
        while memories:
            block = self._format_memory_block(memories)
            if self._estimate_tokens(block) <= self.max_tokens:
                return memories
            # Drop the least relevant (last item)
            memories = memories[:-1]
        return memories
