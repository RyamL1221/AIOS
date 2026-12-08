"""
Memory Manager for the AIOS system.

This module provides the MemoryManager class that serves as the high-level
interface to the memory management system. It uses pluggable memory providers
to enable different storage backends (in-house, Mem0, Graphiti).
"""
import logging
import os
from collections import OrderedDict
from typing import Optional, Dict, Any

from cerebrum.memory.apis import MemoryQuery, MemoryResponse
from cerebrum.utils.usage import tagged

from aios.config.config_manager import config as global_config
from .embedding import EmbeddingConfig
from .pipeline import (
    SHARED_FETCH_FACTOR,  # noqa: F401  (re-exported for callers)
    UPDATE_PROTECTED_METADATA,  # noqa: F401
    UnknownSession,  # noqa: F401  (re-exported for the kernel)
)
from .pipeline.host import (
    HostIdentity,
    MemoryHost,
    failure_reply,
    host_ablation,
)
from .pipeline.tombstones import TombstoneStore
from .providers import ProviderFactory, MemoryProvider  # noqa: F401
from .providers.factory import provider_config

logger = logging.getLogger(__name__)


# The kernel's names for the host's helpers (Subtask 22: the rules moved
# into the library, aios/memory/pipeline/host.py).
kernel_ablation = host_ablation
_KernelIdentity = HostIdentity


# Subtask 20b, G17: the kernel's tombstones persist by default, in a
# directory of the user's own outside any synced folder.
STATE_DIR_ENV = "AIOS_STATE_DIR"
DEFAULT_STATE_DIR = "~/.aios_state"
IN_MEMORY = "memory"


def default_tombstones_path() -> str:
    """The kernel's tombstone file when ``memory.tombstones_path`` is
    absent: ``tombstones.sqlite`` in ``$AIOS_STATE_DIR``, else in
    ``~/.aios_state``."""
    root = os.environ.get(STATE_DIR_ENV) or DEFAULT_STATE_DIR
    return os.path.abspath(
        os.path.join(os.path.expanduser(root), "tombstones.sqlite")
    )


def kernel_tombstones_path(
    memory_config: Dict[str, Any], provider_type: Optional[str],
) -> Optional[str]:
    """Where the kernel keeps its tombstones; None keeps them in memory.
    The key ``tombstones_path``: absent, the default file (the in-memory
    test provider, whose rows do not survive a restart either, keeps
    them in memory); ``memory``, in memory; a path, that file (``~``
    expanded, relative paths against the working directory)."""
    path = memory_config.get("tombstones_path")
    if path == IN_MEMORY:
        return None
    if not path:
        if provider_type == "in-memory":
            return None
        return default_tombstones_path()
    return os.path.abspath(os.path.expanduser(str(path)))


def in_icloud_folder(path: str) -> bool:
    """Whether ``path`` is in a folder iCloud syncs (macOS)."""
    return ("/Mobile Documents/" in path
            or "/Library/CloudStorage/" in path)


class MemoryManager(MemoryHost):
    """
    Memory manager using pluggable providers.
    
    This class serves as a high-level interface to the memory management system,
    delegating operations to a configured memory provider. It supports multiple
    backend providers (in-house, Mem0, Graphiti) through the provider abstraction layer.
    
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

    The acceptance rules are the library's (``MemoryHost``,
    aios/memory/pipeline/host.py; NeurIPS Subtask 22): the manager adds
    the kernel's configuration file, its tombstone file, the SDK's
    ``MemoryResponse`` and the syscall check, and logs under its own
    logger, so the kernel's log lines keep their logger.
    """

    logger = logger
    usage_tag = staticmethod(tagged)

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
                     Valid values: "in-house", "in-memory", "mem0",
                     "graphiti"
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
        # The one embedding model every backend uses.
        self.embedding = EmbeddingConfig.from_memory_config(memory_config)
        self.provider_type = (
            provider or memory_config.get("provider", "in-house")
        )
        
        # Determine provider type: explicit parameter > config > default
        provider_type = provider or memory_config.get("provider", "in-house")
        
        # Get provider-specific configuration
        provider_config = self._get_provider_config(
            provider_type, memory_config, storage_config
        )
        
        # Create the provider using the factory
        self.provider = ProviderFactory.create(provider_type, provider_config)

        # The shared parts and the selection settings (the library's
        # MemoryHost.configure: identity rules, ablation switches,
        # sessions, write quota, barrier, selection and block settings),
        # validated here, at startup.
        self.configure(memory_config)
        # The kernel's tombstones (memory.tombstones_path): one sidecar
        # file whichever provider the kernel runs, read on every call,
        # so every per-request pipeline sees every forget. Not a
        # pipeline setting: a replicated store keeps its own. Without a
        # path they live in memory and a restart loses them; the v2
        # pre-flight refuses that.
        self.tombstones_path = kernel_tombstones_path(
            memory_config, self.provider_type
        )
        self.tombstones = TombstoneStore(self.tombstones_path)
        if self.tombstones_path is None:
            logger.info(
                "memory tombstones: kept in memory (tombstones_path: "
                "memory, or the in-memory test provider); a restart "
                "loses them"
            )
        else:
            logger.info("memory tombstones: %s", self.tombstones_path)
            if in_icloud_folder(self.tombstones_path):
                logger.warning(
                    "memory tombstones: %s is in an iCloud-synced "
                    "folder, which can copy or roll back the file; "
                    "use a path outside it (default %s)",
                    self.tombstones_path, default_tombstones_path(),
                )
        # Whether the kernel injects and extracts memories: off for the
        # agent-managed (native) conditions (docs/NATIVE_USAGE.md).
        self.auto_inject = bool(memory_config.get("auto_inject", False))
        self.auto_extract = bool(memory_config.get("auto_extract", False))
        # add_agentic_memory is served only when the deployment turns it
        # on (Subtask 20b, G9): it stamps its write after two model
        # calls, retrieves without waiting, sends its sub-requests
        # without the session token, and no guarantee covers it.
        self.agentic_memory = bool(
            memory_config.get("agentic_memory", False)
        )
        # The internal LLM pinned for agent-managed backends (Mem0's
        # extraction in native_mem0); reported, not used by the kernel.
        self.backend_llm = dict(memory_config.get("backend_llm") or {})

    def _get_provider_config(
        self,
        provider_type: str,
        memory_config: Dict[str, Any],
        storage_config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """The provider's configuration (``providers.factory
        .provider_config``, shared with the replicated agents)."""
        return provider_config(provider_type, memory_config)

    # -- The kernel's names and the SDK's responses ---------------------

    @staticmethod
    def _respond(reply):
        """A host reply as the kernel answers it: notes as they are, a
        dict as a ``MemoryResponse`` of exactly its fields."""
        if isinstance(reply, list):
            return reply
        return MemoryResponse(**reply)

    def stamp_syscall(self, memory_syscall) -> None:
        """Stamp a memory syscall against the write barrier
        (``MemoryHost.stamp_request``)."""
        self.stamp_request(memory_syscall)

    def address_request(self, memory_syscall) -> MemoryResponse:
        """
        Process an agent's memory request (``MemoryHost.serve_request``).

        Args:
            memory_syscall: Memory syscall object containing the operation
                           and parameters

        Returns:
            MemoryResponse containing the result of the operation
            (``retrieve_memory_raw``: a list of ``MemoryNote`` when it
            succeeds). A failed provider or store call inside a branch,
            a request a branch cannot serve, and an operation no branch
            serves are answered with ``success`` false, not raised: the
            scheduler answers a syscall only when this returns. A
            request whose ``params.metadata`` is not a dict can still
            raise ``AttributeError`` (the usage tag, and the add
            branch's log line, read it as a dict); over ``/query`` one
            that would fails with HTTP 500 before it is queued.

        Raises:
            TypeError: If memory_syscall is not a MemorySyscall
        """
        # Import here to avoid circular dependency
        from aios.syscall.memory import MemorySyscall

        if not isinstance(memory_syscall, MemorySyscall):
            raise TypeError(f"Expected MemorySyscall, got {type(memory_syscall)}")

        return self._respond(self.serve_request(memory_syscall))

    def _address_request(self, memory_syscall) -> MemoryResponse:
        return self._respond(self._serve(memory_syscall))

    def _update_memory(self, memory_syscall) -> MemoryResponse:
        return self._respond(self._serve_update(memory_syscall))

    def _remove_memory(self, memory_syscall) -> MemoryResponse:
        return self._respond(self._serve_remove(memory_syscall))

    def _list_memory(self, memory_syscall) -> MemoryResponse:
        return self._respond(self._serve_list(memory_syscall))

    def _forget_memory(self, memory_syscall) -> MemoryResponse:
        return self._respond(self._serve_forget(memory_syscall))

    @staticmethod
    def _failure(
        operation: str, memory_syscall, error: Exception
    ) -> MemoryResponse:
        """A failed operation as a response, logged with its cause."""
        return MemoryResponse(
            **failure_reply(logger, operation, memory_syscall, error)
        )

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
        if self.provider:
            self.provider.sync_llm_from_query(llms)
