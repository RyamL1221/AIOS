"""
Conversation Extractor for the AIOS personalization pipeline.

Extracts user+assistant conversation pairs from completed LLM turns
and stores them as memories via the configured memory provider.
Runs asynchronously in a daemon thread so it never blocks LLM responses.
"""
import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aios.memory.manager import MemoryManager

logger = logging.getLogger(__name__)


class ConversationExtractor:
    """Extracts conversation turns and stores them as memories.

    Uses the memory provider's ``add_memory`` operation (never
    ``add_agentic_memory``) to persist conversation pairs scoped
    to the originating agent name.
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
        self.enabled = config.get("auto_extract", False)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def extract_async(
        self,
        agent_name: str,
        user_message: str,
        assistant_message: str,
        user_id: str | None = None,
        trial_id: str | None = None,
        llm_core: str | None = None,
        run_id: str | None = None,
    ) -> None:
        """Store a conversation pair in a background daemon thread.

        No-op when ``auto_extract`` is disabled.  Errors are logged
        at WARNING level and never raised.

        Args:
            agent_name: The requesting agent's name.
            user_message: The user's message content.
            assistant_message: The assistant's response.
            user_id: Optional real user identifier resolved
                by the ContextInjector.  When provided, the
                conversation memory is stored under this
                user_id instead of the agent name, keeping
                it in the same Mem0 scope as profile/task
                memories written by other agents.
            trial_id: Originating chat request's trial_id (benchmark
                harness only; None in live chat). Passed EXPLICITLY —
                ContextVars do not cross into this daemon thread — so the
                write carries the trial for per-model threshold context
                and native extraction-token attribution (Subtask 4).
            llm_core: The run's model-under-test (primary model of the
                originating chat query). Also passed explicitly for the
                same reason; lets the conversation write's novelty gate
                resolve the real model instead of "unknown".
        """
        if not self.enabled:
            return

        try:
            thread = threading.Thread(
                target=self._store_conversation,
                args=(
                    agent_name,
                    user_message,
                    assistant_message,
                    user_id,
                    trial_id,
                    llm_core,
                    run_id,
                ),
                daemon=True,
            )
            thread.start()
        except Exception:
            logger.warning(
                "Failed to spawn extraction thread",
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _store_conversation(
        self,
        agent_name: str,
        user_message: str,
        assistant_message: str,
        user_id: str | None = None,
        trial_id: str | None = None,
        llm_core: str | None = None,
        run_id: str | None = None,
    ) -> None:
        """Synchronous storage called from the background thread.

        Routes the write through ``MemoryManager.address_request``'s
        ``add_memory`` branch (Route B, Subtask 8) rather than calling
        ``provider.add_memory`` directly, so the novelty gate evaluates
        real conversational writes for the first time. Route B reuses
        the add branch's full behavior (user_id fallback,
        ``_register_user_id``, barrier release, and — on admit — the
        ``_record_decision`` reward bookkeeping keyed by the written
        memory_id).

        Context available on this daemon thread: ``agent_name`` and
        ``user_id`` (passed in); ``memory_type="conversation"`` set in
        metadata (flows to ``_note_task_type`` → the novelty gate's
        task_type). There is NO trial_id here — the extractor is a
        fire-and-forget follow-up outside the chat request envelope, and
        the novelty (add) gate keys its decision by the written
        memory_id, not by trial_id (trial_id is only the RETRIEVE gate's
        key), so none is needed.

        Rejection handling (Subtask 3 approved design = log-and-drop):
        ``address_request`` returns ``MemoryResponse(success=True,
        memory_id=None)`` when the novelty gate rejects. We log that
        distinctly from the stored-success line so gated-out writes are
        inspectable, and do nothing else (no retry — the rejection is a
        deterministic gate decision, not a transient failure).
        """
        try:
            from aios.syscall.memory import MemorySyscall
            from cerebrum.memory.apis import MemoryQuery

            content = self._build_conversation_content(
                user_message, assistant_message,
            )

            # Use the resolved user_id when available so the
            # conversation memory lands in the same Mem0 scope as
            # profile/task memories written by other agents for this
            # user. Fall back to agent_name for backward compatibility.
            effective_user_id = user_id or agent_name

            # Build an add_memory MemoryQuery whose params carry the
            # content + metadata. ``address_request`` builds the
            # MemoryNote itself via ``_analyze_query_to_memory`` (which
            # reads ``content``, ``context``, ``category``, and the
            # ``metadata`` dict), so the memory_type="conversation"
            # signal reaches the gate through metadata.
            metadata = {
                "user_id": effective_user_id,
                "owner_agent": agent_name,
                "memory_type": "conversation",
                "sharing_policy": "private",
            }
            # Carry the originating trial_id + run model on the write
            # (Subtask 4) so the novelty gate resolves the real model
            # (not "unknown") and native extraction tokens attribute to
            # the trial. Put on metadata (read by _resolve_llm_core /
            # _extract_trial_id, which check params["metadata"] too).
            if trial_id is not None:
                metadata["trial_id"] = trial_id
            if llm_core:
                metadata["llm_core"] = llm_core
            # Carry run_id (Subtask 8) so the conversational write's
            # episode event lands in the same run file. Read by
            # _extract_run_id on the write path (params["metadata"]).
            if run_id is not None:
                metadata["run_id"] = run_id
            # Native mode: Mem0 is normally fed a role-tagged message
            # LIST (user + assistant turns), not a single joined string,
            # so its extraction LLM sees the conversation structure. Pass
            # the turns as ``mem0_messages`` in metadata; the native
            # add path in Mem0Provider uses it directly. In kernel mode
            # this key is ignored (raw ``content`` string is stored).
            if getattr(
                self.memory_manager, "_mem0_native_mode", False
            ):
                metadata["mem0_messages"] = [
                    {"role": "user", "content": user_message},
                    {"role": "assistant", "content": assistant_message},
                ]
            add_query = MemoryQuery(
                operation_type="add_memory",
                params={
                    "content": content,
                    "context": "conversation",
                    "category": "conversation",
                    "metadata": metadata,
                },
            )
            # MemorySyscall subclasses Thread but is used here purely as
            # a data carrier — NOT started. ``address_request`` reads
            # ``.query`` / ``.agent_name`` and ``getattr(.., barrier_seq,
            # 0)`` (sentinel 0 → barrier release is a no-op, so the
            # conversational write is NOT barrier-tracked, matching the
            # prior direct-provider behavior; Subtask 3 Q7). This mirrors
            # how create_memory syscalls carry data into address_request.
            syscall = MemorySyscall(agent_name, add_query)
            result = self.memory_manager.address_request(syscall)

            # address_request's add branch has THREE non-exception
            # outcomes (Subtask 9 audit of its return contract) —
            # distinguish all three so a provider error is not
            # mislabeled as a gate rejection:
            #   1. gate rejected  -> success=True,  memory_id=None
            #   2. provider error -> success=False (memory_id None/absent)
            #   3. stored         -> success=True,  memory_id="<id>"
            # (A raised exception is a 4th case, handled by the outer
            # except below as "Conversation extraction failed".)
            success = getattr(result, "success", False)
            mem_id = getattr(result, "memory_id", None)
            if not success:
                logger.warning(
                    "Conversation memory write FAILED (provider error, "
                    "not a gate rejection) for user_id=%s (agent=%s): "
                    "error=%s",
                    effective_user_id,
                    agent_name,
                    getattr(result, "error", None),
                )
            elif mem_id is None:
                logger.info(
                    "Conversation memory gated out by novelty gate for "
                    "user_id=%s (agent=%s): %s",
                    effective_user_id,
                    agent_name,
                    content[:80],
                )
            else:
                logger.info(
                    "Stored conversation memory for "
                    "user_id=%s (agent=%s): %s",
                    effective_user_id,
                    agent_name,
                    content[:80],
                )
        except Exception as e:
            logger.warning(
                "Conversation extraction failed for "
                "user_id=%s",
                agent_name,
                exc_info=True,
            )

    @staticmethod
    def _build_conversation_content(
        user_message: str,
        assistant_message: str,
    ) -> str:
        """Format the conversation pair for storage."""
        return f"User: {user_message}\nAssistant: {assistant_message}"
