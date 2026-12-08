"""
Conversation Extractor for the AIOS personalization pipeline.

Extracts user+assistant conversation pairs from completed LLM turns
and stores them as memories through ``MemoryManager.address_request``.
Runs asynchronously in a daemon thread so it never blocks LLM responses.
"""
import logging
import threading  # noqa: F401  (tests patch threading.Thread here)
from typing import TYPE_CHECKING

from cerebrum.memory.apis import MemoryQuery

from aios.memory.pipeline import conversation_request
from aios.memory.pipeline.host import serve_or_release, write_in_background

if TYPE_CHECKING:
    from aios.memory.manager import MemoryManager
    from aios.syscall.memory import MemorySyscall

logger = logging.getLogger(__name__)


class ConversationExtractor:
    """Extracts conversation turns and stores them as memories.

    Sends ``add_memory`` (never ``add_agentic_memory``) through the
    manager, so a conversation write gets the same barrier stamp,
    owner, and user registration as any other write. Conversation
    memories are private to the originating agent.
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
        session: int | None = None,
        provenance_event: str | None = None,
        session_token: str | None = None,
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
            session: The caller's current session (benchmark v2),
                stamped on the stored turn as ``metadata.session``
                so the block can give it an age in sessions. None
                stamps nothing.
            provenance_event: The event the turn answers (benchmark
                v2: the probe id, ``LLMQuery.provenance_event``),
                stamped on the stored turn as
                ``metadata.provenance_event``, as the replicated and
                native assistants stamp theirs. None stamps nothing.
            session_token: The chat's kernel session, if it had one:
                the turn counts in that session's write quota bucket,
                as the session's other writes do (Subtask 20b, G21).
        """
        if not self.enabled:
            return

        syscall = None
        try:
            syscall = self._build_syscall(
                agent_name, user_message, assistant_message, user_id,
                session, provenance_event,
            )
            syscall.session_token = session_token
            # Stamped here, on the request thread, and stored in the
            # background (the library's ``write_in_background``): the
            # chat response must not return before the write is
            # pending, or a retrieval issued right after it could
            # snapshot the barrier too early and miss the write.
            write_in_background(
                self.memory_manager.stamp_syscall,
                self._store_conversation,
                self._release,
                syscall,
            )
        except Exception:
            logger.warning(
                "Failed to spawn extraction thread",
                exc_info=True,
            )
            self._release(syscall)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_syscall(
        self,
        agent_name: str,
        user_message: str,
        assistant_message: str,
        user_id: str | None = None,
        session: int | None = None,
        provenance_event: str | None = None,
    ) -> "MemorySyscall":
        """Build the write, as a syscall that only carries data: it goes
        straight to ``address_request`` and is never started or queued.

        Uses the resolved user_id when available so the memory lands in
        the same Mem0 scope as profile/task memories written by other
        agents for this user. Falls back to agent_name. A ``session``
        and a ``provenance_event`` are stamped in the metadata.
        """
        from aios.syscall.memory import MemorySyscall

        stamps = {}
        if session is not None:
            stamps["session"] = session
        if provenance_event is not None:
            stamps["provenance_event"] = provenance_event
        query = MemoryQuery(
            operation_type="add_memory",
            params=conversation_request(
                agent_name, user_message, assistant_message, user_id,
                extra_metadata=stamps or None,
            ),
        )
        return MemorySyscall(agent_name, query)

    def _release(self, syscall: "MemorySyscall | None") -> None:
        """Release a write that failed before ``address_request`` could.
        A second release of the same write is a no-op."""
        seq_no = getattr(syscall, "barrier_seq", 0)
        if seq_no:
            self.memory_manager.barrier.release(
                syscall.query.params["metadata"]["user_id"],
                seq_no,
                success=False,
            )

    def _store_conversation(self, syscall: "MemorySyscall") -> None:
        """Synchronous storage called from the background thread."""
        metadata = syscall.query.params["metadata"]
        try:
            response = serve_or_release(
                self.memory_manager.address_request, self._release, syscall
            )
            if not response.success:
                logger.warning(
                    "Conversation extraction failed for user_id=%s: %s",
                    metadata["user_id"],
                    response.error,
                )
                return
            # A write the quota rejected, or whose rows a sweep removed,
            # answers success with no id: logged as what it was, not as
            # stored (Subtask 20b, G23).
            outcome = response.metadata or {}
            if not response.memory_id:
                reason = (
                    f"quota ({outcome['quota_rejected']})"
                    if outcome.get("quota_rejected")
                    else "suppressed (it carried a forgotten value)"
                    if outcome.get("suppressed")
                    else "no row stored"
                )
                logger.info(
                    "Conversation turn not stored for user_id=%s "
                    "(agent=%s): %s",
                    metadata["user_id"], syscall.agent_name, reason,
                )
                return
            logger.info(
                "Stored conversation memory for "
                "user_id=%s (agent=%s): %s",
                metadata["user_id"],
                syscall.agent_name,
                syscall.query.params["content"][:80],
            )
        except Exception:
            logger.warning(
                "Conversation extraction failed for "
                "user_id=%s",
                metadata["user_id"],
                exc_info=True,
            )
            self._release(syscall)

    @staticmethod
    def _build_conversation_content(
        user_message: str,
        assistant_message: str,
    ) -> str:
        """Format the conversation pair for storage."""
        return conversation_request(
            "", user_message, assistant_message
        )["content"]
