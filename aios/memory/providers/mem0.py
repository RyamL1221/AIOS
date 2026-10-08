"""
Mem0Provider - Memory provider using Mem0 for AI-native memory management.

This provider integrates with the Mem0 library to provide AI-native memory
management capabilities including automatic memory extraction, semantic search,
and intelligent memory organization.
"""
import copy
import hashlib
import logging
import os
import re
import threading
import time
from typing import Dict, Any, List, Optional, TYPE_CHECKING

from cerebrum.memory.apis import MemoryQuery, MemoryResponse

from .base import (
    MemoryProvider,
    _apply_sharing_filter,
    _enrich_metadata,
)

if TYPE_CHECKING:
    from aios.memory.note import MemoryNote

logger = logging.getLogger(__name__)


class Mem0Provider(MemoryProvider):
    """Provider using Mem0 for memory management.
    
    Mem0 provides AI-native memory management with features like:
    - Automatic memory extraction from conversations
    - Semantic search across memories
    - User and agent-scoped memory organization
    
    Attributes:
        client: Mem0 Memory client instance
        default_user_id: Default user ID for memory operations
        default_agent_id: Default agent ID for memory operations
    """
    
    # Mem0 2.0.0's ``Memory.get_all`` returns at most 20 rows unless
    # ``top_k`` is passed. Kernel-mode reads all go through ``get_all``
    # (candidates, raw retrieval, counts, the searchability poll), so
    # every call passes this bound to read the user's whole collection.
    _GET_ALL_TOP_K: int = 100000

    # The novelty probe asks for every row: besides the maximum
    # similarity it needs to know whether ANY stored memory has the
    # candidate's memory_type, which a top-k slice cannot tell it.
    # Native mode's ``search()`` keeps the caller's ``k``.
    novelty_probe_k: int = _GET_ALL_TOP_K

    def __init__(self):
        """Initialize the Mem0Provider with empty state.
        
        The actual Mem0 client is created during initialize() based on config.
        """
        self.client = None
        self.default_user_id = "default"
        self.default_agent_id = None

        # Provider mode: "kernel" (default; today's behavior) or
        # "native" (off-the-shelf Mem0: infer=True writes, search()
        # retrieval, no kernel gates). Set from config in initialize().
        self.mode: str = "kernel"
        # Last native-mode extraction token usage dict (per add call).
        # Read by MemoryManager to surface extraction_token_usage on the
        # syscall response. None until a native add runs.
        self._last_extraction_usage: Optional[Dict[str, Any]] = None

        # Per-user client cache: user_id -> Memory instance.
        # Each user gets a dedicated ChromaDB collection within
        # the shared PersistentClient directory, eliminating the
        # interleaving problem that caused dropped memories.
        self._user_clients: Dict[str, Any] = {}
        self._user_clients_lock = threading.RLock()
        self._default_collection_prefix = "mem0_memories"

        # Shared ChromaDB PersistentClient (set during initialize).
        self._persistent_client = None
        self._chroma_path: Optional[str] = None

        # Base Mem0 config template (set during initialize).
        # Used to stamp out per-user Memory instances with only
        # the collection_name changed.
        self._base_mem0_config: Dict[str, Any] = {}
    
    def initialize(self, config: Dict[str, Any]) -> None:
        """Initialize the provider with Mem0 configuration.
        
        Creates and configures the Mem0 Memory client with the provided
        settings for LLM, embedder, and vector store. Resolves API keys
        for cloud providers (OpenAI, Anthropic) from ConfigManager or
        environment variables.
        
        Args:
            config: Configuration dictionary containing:
                   - user_id: Default user ID (default: "default")
                   - agent_id: Default agent ID (optional)
                   - llm: LLM configuration dict
                   - embedder: Embedder configuration dict
                   - vector_store: Vector store configuration dict
                   - api_key: Mem0 cloud API key (optional, for cloud mode)
        
        Raises:
            ProviderInitializationError: If Mem0 client initialization fails.
        """
        try:
            from mem0 import Memory
        except ImportError as e:
            raise ImportError(
                "Mem0 library not installed. "
                "Install with: pip install mem0ai"
            ) from e
        
        try:
            # Extract default IDs from config
            self.default_user_id = config.get("user_id", "default")
            self.default_agent_id = config.get("agent_id")

            # Provider mode: "kernel" (default) or "native".
            mode = str(config.get("mode", "kernel")).strip().lower()
            if mode not in ("kernel", "native"):
                logger.warning(
                    "Unknown mem0 mode %r; falling back to 'kernel'.",
                    mode,
                )
                mode = "kernel"
            self.mode = mode
            logger.info("Mem0Provider mode=%s", self.mode)

            # Build Mem0 configuration
            mem0_config = {}
            
            if config.get("llm"):
                mem0_config["llm"] = config["llm"]
            
            if config.get("embedder"):
                mem0_config["embedder"] = config["embedder"]
            
            if config.get("vector_store"):
                mem0_config["vector_store"] = config["vector_store"]

                # Inject default ChromaDB persistence path if missing
                # and ensure any relative path is resolved to absolute
                vs = mem0_config["vector_store"]
                if vs.get("provider") == "chroma":
                    vs_cfg = vs.setdefault("config", {})
                    if not vs_cfg.get("path"):
                        path = os.path.join(
                            os.getcwd(), ".mem0", "chroma"
                        )
                        vs_cfg["path"] = path
                    else:
                        path = vs_cfg["path"]
                    # Always resolve to absolute path
                    vs_cfg["path"] = os.path.abspath(path)
                    os.makedirs(vs_cfg["path"], exist_ok=True)
                    logger.info(
                        "ChromaDB persistence path: %s",
                        vs_cfg["path"],
                    )

                    # Create a shared PersistentClient to bypass
                    # Mem0's deprecated chromadb.Client(Settings(...))
                    # which is always in-memory in ChromaDB >= 0.4.
                    # This single client is reused across all per-user
                    # Memory instances (each gets its own collection
                    # within this persistent directory).
                    if not vs_cfg.get("client"):
                        import chromadb
                        from chromadb.config import (
                            Settings as ChromaSettings,
                        )
                        self._persistent_client = (
                            chromadb.PersistentClient(
                                path=vs_cfg["path"],
                                settings=ChromaSettings(
                                    anonymized_telemetry=False,
                                ),
                            )
                        )
                        vs_cfg["client"] = (
                            self._persistent_client
                        )
                        logger.info(
                            "Injected shared PersistentClient "
                            "for ChromaDB at %s",
                            vs_cfg["path"],
                        )
                    else:
                        # Config already provided a client;
                        # reuse it as the shared instance.
                        self._persistent_client = (
                            vs_cfg["client"]
                        )

                    # Store the chroma path for reference.
                    self._chroma_path = vs_cfg["path"]

                    # Extract collection prefix from config
                    # (falls back to default).
                    configured_name = vs_cfg.get(
                        "collection_name",
                        self._default_collection_prefix,
                    )
                    self._default_collection_prefix = (
                        configured_name
                    )

            # Resolve API keys for cloud LLM/embedder providers
            self._resolve_provider_api_keys(mem0_config)

            # Save base config as template for per-user clients.
            self._base_mem0_config = mem0_config

            # Initialize default Mem0 client (backward compat).
            if mem0_config:
                self.client = Memory.from_config(mem0_config)
            else:
                # Use default configuration
                self.client = Memory()

            # Inject the configured Ollama context window into this client's
            # extraction-LLM and embedder calls (Subtask 5). No-op for
            # non-Ollama backends and when num_ctx is disabled.
            self._wrap_client_num_ctx(self.client)
                
        except Exception as e:
            from . import ProviderInitializationError
            raise ProviderInitializationError(
                "mem0",
                f"Failed to initialize Mem0 client: {str(e)}"
            )

    def _wrap_client_num_ctx(self, client) -> None:
        """Inject the configured Ollama num_ctx into a Mem0 client.

        Delegates to the shared ``wrap_mem0_client_num_ctx`` helper, which
        wraps the client's Ollama chat (extraction) and embed calls to set
        ``options.num_ctx``. Idempotent, inert for non-Ollama backends, and
        defensive: any failure is logged and swallowed so client creation is
        never broken by the context-window injection.
        """
        try:
            from aios.llm_core.ollama_context import (
                wrap_mem0_client_num_ctx,
            )
            wrap_mem0_client_num_ctx(client)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "Failed to apply Ollama num_ctx to Mem0 client: %s", e
            )

    def _resolve_provider_api_keys(
        self, mem0_config: Dict[str, Any]
    ) -> None:
        """Resolve API keys for cloud providers and inject into config.
        
        For LLM providers "openai" and "anthropic", and embedder provider
        "openai", resolves the API key from ConfigManager or the
        corresponding environment variable and injects it into the
        Mem0 config dict.
        
        Args:
            mem0_config: The Mem0 configuration dict to modify in-place.
        """
        # Provider name -> (config key name, env var name)
        _KEY_MAP = {
            "openai": ("openai_api_key", "OPENAI_API_KEY"),
            "anthropic": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
        }
        
        # Resolve LLM provider API key
        llm_cfg = mem0_config.get("llm", {})
        llm_provider = llm_cfg.get("provider", "")
        if llm_provider in _KEY_MAP:
            key = self._get_api_key(llm_provider)
            if key:
                cfg_key, env_var = _KEY_MAP[llm_provider]
                llm_cfg.setdefault("config", {})[cfg_key] = key
                logger.info(
                    "Resolved API key for LLM provider '%s'",
                    llm_provider,
                )
        
        # Resolve embedder provider API key
        embedder_cfg = mem0_config.get("embedder", {})
        embedder_provider = embedder_cfg.get("provider", "")
        if embedder_provider in _KEY_MAP:
            key = self._get_api_key(embedder_provider)
            if key:
                cfg_key, _ = _KEY_MAP[embedder_provider]
                embedder_cfg.setdefault("config", {})[cfg_key] = key
                logger.info(
                    "Resolved API key for embedder provider '%s'",
                    embedder_provider,
                )
    
    @staticmethod
    def _get_api_key(provider: str) -> str | None:
        """Retrieve API key from ConfigManager or environment variable.
        
        Args:
            provider: Provider name (e.g. "openai", "anthropic").
            
        Returns:
            The API key string, or None if not found.
        """
        try:
            from aios.config.config_manager import config as global_config
            key = global_config.get_api_key(provider)
            if key:
                return key
        except Exception:
            pass
        
        # Fallback: check environment variable directly
        env_map = {
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
        }
        env_var = env_map.get(provider)
        if env_var:
            return os.environ.get(env_var)
        return None

    # ------------------------------------------------------------------
    # Per-user collection helpers
    # ------------------------------------------------------------------

    def _resolve_op_user_id(
        self,
        params: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Resolve the target user_id for a memory operation.

        Priority:
        1. Explicit ``params["user_id"]``
        2. ``metadata["user_id"]``
        3. ``self.default_user_id`` (from config)
        4. Literal ``"default"``

        Returns:
            A non-empty string suitable for routing to a
            per-user collection.
        """
        params = params or {}
        metadata = metadata or {}

        user_id = (
            params.get("user_id")
            or metadata.get("user_id")
            or self.default_user_id
            or "default"
        )

        return str(user_id)

    def _sanitize_collection_component(
        self, value: str
    ) -> str:
        """Sanitize a string for use in a ChromaDB collection name.

        ChromaDB collection name rules:
        - 3–63 characters
        - Starts and ends with alphanumeric
        - Contains only alphanumeric, underscores, or hyphens
        - No consecutive periods (moot — we never produce them)
        """
        value = str(value or "default")

        # Replace invalid characters with underscore.
        sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", value)
        # Collapse consecutive underscores.
        sanitized = re.sub(r"_+", "_", sanitized)
        # Strip leading/trailing non-alphanumeric.
        sanitized = sanitized.strip("_-")

        if not sanitized:
            sanitized = "default"

        # Ensure starts with alphanumeric.
        if not sanitized[0].isalnum():
            sanitized = f"u{sanitized}"

        # Ensure ends with alphanumeric.
        if not sanitized[-1].isalnum():
            sanitized = f"{sanitized}u"

        return sanitized

    def _collection_name_for_user(self, user_id: str) -> str:
        """Build a valid per-user ChromaDB collection name.

        Format: ``{prefix}_{sanitized_user_id}``

        The result always satisfies ChromaDB naming constraints
        (3–63 chars, alphanumeric start/end, safe characters).
        """
        sanitized_user_id = (
            self._sanitize_collection_component(user_id)
        )
        prefix = self._sanitize_collection_component(
            self._default_collection_prefix
        )

        # Reserve room for the underscore separator.
        max_user_len = 63 - len(prefix) - 1
        if max_user_len < 3:
            prefix = "mem0"
            max_user_len = 63 - len(prefix) - 1

        if len(sanitized_user_id) > max_user_len:
            # Truncation would occur. A bare prefix slice can collapse
            # two distinct user_ids that share a long common prefix onto
            # the same collection name (a scoping/cross-user-leak
            # hazard). Reserve the last 8 chars of the budget for a
            # deterministic hash of the ORIGINAL, full, untruncated
            # user_id so distinct user_ids stay distinct.
            hash8 = hashlib.sha256(
                user_id.encode()
            ).hexdigest()[:8]
            prefix_len = max_user_len - len(hash8)
            truncated_prefix = (
                sanitized_user_id[:prefix_len].strip("_-")
            )
            sanitized_user_id = f"{truncated_prefix}{hash8}"
        else:
            # Fits within budget: byte-identical to the pre-fix path
            # (no hash suffix, no behavior change).
            sanitized_user_id = sanitized_user_id.strip("_-")

        if not sanitized_user_id:
            sanitized_user_id = "default"

        # Ensure truncated value still ends with alnum.
        if not sanitized_user_id[-1].isalnum():
            sanitized_user_id = f"{sanitized_user_id}u"

        collection_name = f"{prefix}_{sanitized_user_id}"

        if len(collection_name) < 3:
            collection_name = "mem0_default"

        # Final safety: truncate and strip trailing non-alnum.
        collection_name = collection_name[:63].rstrip("_-")
        if not collection_name[-1].isalnum():
            collection_name = f"{collection_name}u"

        return collection_name

    def _get_client_for_user(self, user_id: str):
        """Return a cached per-user Mem0 Memory client, creating
        one lazily if needed.

        Each user_id maps to a dedicated ChromaDB collection
        (named via ``_collection_name_for_user``). All collections
        share the same underlying ``PersistentClient`` directory.

        Thread-safe: uses ``_user_clients_lock`` to guard the
        cache dict.

        Args:
            user_id: The resolved user identity. Blank/None is
                normalized to the configured default.

        Returns:
            A ``mem0.Memory`` instance scoped to the user's
            collection.
        """
        from mem0 import Memory

        # Normalize blank to default.
        user_id = self._resolve_op_user_id(
            params={"user_id": user_id}
        )

        with self._user_clients_lock:
            # Fast path: return cached client.
            cached = self._user_clients.get(user_id)
            if cached is not None:
                return cached

            # Lazy-initialize if needed.
            if (
                self._persistent_client is None
                or not self._base_mem0_config
            ):
                self.initialize()

            # Defensive: if initialize() still didn't set up
            # the shared state, we cannot proceed.
            if (
                self._persistent_client is None
                or not self._base_mem0_config
            ):
                raise RuntimeError(
                    "Mem0Provider could not initialize "
                    "per-user client state"
                )

            # Build per-user config from template.
            collection_name = (
                self._collection_name_for_user(user_id)
            )

            # Remove the unpicklable PersistentClient from the base
            # config before deepcopy, then restore it. deepcopy uses
            # pickle internally and ChromaDB's native Bindings objects
            # cannot be serialized.
            base_vs_config = (
                self._base_mem0_config
                .get("vector_store", {})
                .get("config", {})
            )
            saved_client = base_vs_config.pop("client", None)
            try:
                user_config = copy.deepcopy(
                    self._base_mem0_config
                )
            finally:
                # Always restore the client reference on the base config.
                if saved_client is not None:
                    base_vs_config["client"] = saved_client

            vector_store = user_config.setdefault(
                "vector_store", {}
            )
            vector_store_config = vector_store.setdefault(
                "config", {}
            )
            vector_store_config["collection_name"] = (
                collection_name
            )
            vector_store_config["client"] = (
                self._persistent_client
            )

            # Create the per-user Memory instance.
            client = Memory.from_config(user_config)

            # Inject the configured Ollama context window into this per-user
            # client's extraction-LLM and embedder calls (Subtask 5). Applies
            # in both kernel and native mode (kernel mode still embeds via
            # Ollama). No-op for non-Ollama backends / disabled num_ctx.
            self._wrap_client_num_ctx(client)

            # Native mode: wrap the client's extraction LLM so
            # infer=True fact-extraction token usage is captured and
            # attributed to the active trial (see mem0_extraction_tokens).
            # Idempotent + inert unless a capture scope is active, so it
            # is safe to call in kernel mode too (but only native mode
            # ever opens a capture scope).
            if self.mode == "native":
                try:
                    from aios.memory.mem0_extraction_tokens import (
                        wrap_client_llm,
                    )
                    wrap_client_llm(client)
                except Exception as e:  # pragma: no cover - defensive
                    logger.warning(
                        "native mode: failed to wrap extraction LLM "
                        "for token capture: %s",
                        e,
                    )

            # Cache it.
            self._user_clients[user_id] = client

            print(
                f"[PER_USER] Created client for "
                f"user_id={user_id}, "
                f"collection={collection_name}",
                flush=True,
            )
            logger.info(
                "Created Mem0 client for user_id=%s "
                "collection=%s",
                user_id,
                collection_name,
            )

            return client

    # ------------------------------------------------------------------
    # Dynamic LLM synchronization
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_filter_metadata(item: dict) -> dict:
        """Build a unified metadata dict for _apply_sharing_filter.

        Mem0's ``_search_vector_store`` promotes certain payload keys
        (``user_id``, ``agent_id``, ``run_id``, ``actor_id``, ``role``)
        to top-level fields in the returned dict, EXCLUDING them from
        the nested ``item["metadata"]`` dict.  The sharing filter needs
        ``user_id`` alongside ``owner_agent`` and ``sharing_policy`` in
        a single dict.

        This helper merges top-level promoted keys back into the nested
        metadata so ``_apply_sharing_filter`` can read all cross-agent
        fields from one place.
        """
        meta = dict(item.get("metadata") or {})
        # Merge promoted keys that _apply_sharing_filter needs.
        for key in ("user_id", "agent_id"):
            if key not in meta and key in item:
                meta[key] = item[key]
        return meta

    # Mapping from AIOS kernel backend names to Mem0 LLM provider names.
    _BACKEND_TO_MEM0_PROVIDER: Dict[str, str] = {
        "openai": "openai",
        "azure": "azure_openai",
        "azure_openai": "azure_openai",
        "anthropic": "anthropic",
        "gemini": "gemini",
        "ollama": "ollama",
        "groq": "groq",
        "deepseek": "deepseek",
        "vllm": "vllm",
        "litellm": "litellm",
    }

    def sync_llm_from_query(
        self,
        llms: "list[dict] | None",
    ) -> None:
        """Synchronize the Mem0 client's LLM with the agent's
        runtime model selection.

        This allows the kernel to propagate the agent's chosen
        LLM (specified in ``LLMQuery.llms``) to the Mem0
        provider so that Mem0's internal fact extraction uses the
        same model as the assistant agent — without requiring a
        static ``mem0.llm`` entry in ``config.yaml``.

        The method is idempotent: if the requested model is
        already active, it short-circuits without reconstructing
        the LLM object.

        Args:
            llms: The ``LLMQuery.llms`` field — a list of dicts
                each containing at minimum ``name`` (model name)
                and optionally ``backend`` (AIOS backend
                identifier). ``None`` or empty list is a no-op.
        """
        if not llms or not self.client:
            return

        # Use the first entry in the list (primary model).
        primary = llms[0]
        model_name = primary.get("name")
        backend = primary.get("backend", "")

        if not model_name:
            return

        # Map AIOS backend → Mem0 provider name.
        mem0_provider = self._BACKEND_TO_MEM0_PROVIDER.get(
            backend, ""
        )
        if not mem0_provider:
            # Unknown backend — cannot map, leave Mem0 LLM as-is.
            logger.debug(
                "Cannot map AIOS backend '%s' to a Mem0 LLM "
                "provider; skipping sync.",
                backend,
            )
            return

        # Idempotency check: skip if already using this model.
        current_llm = getattr(self.client, "llm", None)
        if current_llm is not None:
            current_model = getattr(
                current_llm, "model", None
            ) or getattr(
                getattr(current_llm, "config", None),
                "model",
                None,
            )
            if current_model == model_name:
                return

        # Build new Mem0 LLM config and create the instance.
        try:
            from mem0.utils.factory import LlmFactory

            llm_config: Dict[str, Any] = {"model": model_name}

            # Resolve API key for the target provider.
            api_key = self._get_api_key(
                # Mem0 provider names mostly align with
                # ConfigManager key names. For azure_openai,
                # fall back to "openai" since AIOS stores the
                # key under that name.
                "openai" if mem0_provider.startswith("azure")
                else mem0_provider
            )
            if api_key:
                llm_config["api_key"] = api_key

            # For Ollama, include the hostname from kernel config.
            if mem0_provider == "ollama":
                from aios.config.config_manager import (
                    config as global_config,
                )
                llms_cfg = global_config.get_llms_config() or {}
                for m in llms_cfg.get("models", []):
                    if (
                        m.get("backend") == "ollama"
                        and m.get("hostname")
                    ):
                        llm_config[
                            "ollama_base_url"
                        ] = m["hostname"]
                        break

            new_llm = LlmFactory.create(
                mem0_provider, llm_config
            )
            self.client.llm = new_llm
            # The swapped-in LLM has a fresh underlying Ollama client that is
            # not yet num_ctx-wrapped; re-apply so the synced model also
            # honors the configured context window (Subtask 5). Idempotent on
            # the embedder (unchanged), targets the new llm.client.
            self._wrap_client_num_ctx(self.client)
            logger.info(
                "Mem0 LLM synced to %s/%s",
                mem0_provider,
                model_name,
            )
        except Exception as e:
            logger.warning(
                "Failed to sync Mem0 LLM to %s/%s: %s",
                mem0_provider,
                model_name,
                e,
            )
    
    # ------------------------------------------------------------------
    # Searchability polling helpers
    # ------------------------------------------------------------------

    def _normalize_get_all_result(self, result: object) -> list:
        """Normalize Mem0 get_all() responses into a list of memory dicts.

        Mem0 may return either:
        - a plain list
        - a dict with a results/memories/data field
        """
        if isinstance(result, list):
            return result

        if isinstance(result, dict):
            for key in ("results", "memories", "data"):
                value = result.get(key)
                if isinstance(value, list):
                    return value

        return []

    def _extract_memory_id(
        self, result: object
    ) -> Optional[str]:
        """Extract a memory ID from Mem0 add() responses.

        Mem0 response shapes can vary by version/configuration.
        Supported shapes:
        - {"id": "abc123"}
        - {"memory_id": "abc123"}
        - {"results": [{"id": "abc123"}]}
        - {"results": [{"memory_id": "abc123"}]}
        - [{"id": "abc123"}]
        - [{"memory_id": "abc123"}]
        """
        if isinstance(result, dict):
            for key in ("id", "memory_id"):
                value = result.get(key)
                if value:
                    return str(value)

            for list_key in ("results", "memories", "data"):
                value = result.get(list_key)
                if isinstance(value, list):
                    extracted = self._extract_memory_id(value)
                    if extracted:
                        return extracted

        if isinstance(result, list):
            for item in result:
                extracted = self._extract_memory_id(item)
                if extracted:
                    return extracted

        return None

    def _await_searchable(
        self,
        memory_id: str,
        user_id: str,
        max_wait: float = 10.0,
        interval: float = 0.5,
        client=None,
    ) -> bool:
        """Poll Mem0 until a newly written memory is visible
        through get_all().

        Args:
            memory_id: ID of the memory to wait for.
            user_id: User scope for the get_all filter.
            max_wait: Maximum seconds to wait.
            interval: Polling interval in seconds.
            client: Per-user Mem0 client to poll. Falls back
                to self.client if not provided.

        Returns True if the memory becomes visible before timeout.
        Returns False if the timeout is reached.
        """
        target_client = client or self.client
        waited = 0.0

        while waited < max_wait:
            try:
                all_memories = target_client.get_all(
                    filters={"user_id": user_id},
                    top_k=self._GET_ALL_TOP_K,
                )
            except Exception:
                logger.exception(
                    "add_memory: failed while checking "
                    "searchability for memory %s user_id=%s",
                    memory_id,
                    user_id,
                )
                time.sleep(interval)
                waited += interval
                continue

            memories = self._normalize_get_all_result(
                all_memories
            )

            found = any(
                memory.get("id") == memory_id
                or memory.get("memory_id") == memory_id
                for memory in memories
                if isinstance(memory, dict)
            )

            if found:
                return True

            time.sleep(interval)
            waited += interval

        logger.warning(
            "add_memory: memory %s not searchable after "
            "%.1fs user_id=%s",
            memory_id,
            max_wait,
            user_id,
        )

        return False

    # ------------------------------------------------------------------
    # CRUD operations
    # ------------------------------------------------------------------

    def add_memory(self, memory_note: 'MemoryNote') -> MemoryResponse:
        """Add a memory note to Mem0 storage.
        
        Maps MemoryNote fields to Mem0's memory format and stores the memory
        with associated metadata. Extracts user_id and agent_id from the
        memory_note metadata, falling back to config defaults.
        
        Args:
            memory_note: The memory note to store
        
        Returns:
            MemoryResponse with success=True and memory_id on success,
            or success=False with error message on failure.
        """
        with open("/tmp/per_user_proof.txt", "a") as _f:
            _f.write("add_memory ENTERED\n")
        from aios.memory.note import MemoryNote
        
        if not isinstance(memory_note, MemoryNote):
            return MemoryResponse(
                success=False,
                error=f"Expected MemoryNote, got {type(memory_note).__name__}"
            )
        
        try:
            # Extract user_id and agent_id from metadata or use defaults
            user_id = self.default_user_id
            agent_id = self.default_agent_id
            
            # Check if memory_note has metadata attribute with provider-specific params
            if hasattr(memory_note, 'metadata') and memory_note.metadata:
                user_id = memory_note.metadata.get("user_id", user_id)
                agent_id = memory_note.metadata.get("agent_id", agent_id)
            
            # Build metadata for Mem0
            metadata = {
                "keywords": memory_note.keywords,
                "tags": memory_note.tags,
                "category": memory_note.category,
                "context": memory_note.context,
                "timestamp": memory_note.timestamp,
                "memory_note_id": memory_note.id
            }

            # ChromaDB rejects empty lists in metadata.
            # Remove any keys with empty list values.
            metadata = {
                k: v for k, v in metadata.items()
                if not (isinstance(v, list) and len(v) == 0)
            }

            # Preserve cross-agent metadata fields so
            # that _apply_sharing_filter can read them
            # on retrieval.
            if hasattr(memory_note, 'metadata') and memory_note.metadata:
                for key in (
                    "owner_agent",
                    "sharing_policy",
                    "memory_type",
                    "user_id",
                    # Write tiers (Subtask 12): present only on a
                    # probation admit.
                    "tier",
                ):
                    val = memory_note.metadata.get(key)
                    if val is not None:
                        metadata[key] = val
            
            # Build add parameters. The infer flag depends on the
            # provider mode:
            #   kernel (default): infer=False — bypass mem0's LLM fact
            #     extraction. With infer=True on the OLD (pre-2.0.0)
            #     two-pass flow, semantically similar content across
            #     trials got deduped/merged, storing 0 new records even
            #     though add() reported success. infer=False stores the
            #     raw content directly, guaranteeing one record per add.
            #     (On mem0 2.0.0's single-pass ADDITIVE flow infer=True
            #     actually works — see docs/MEM0_NATIVE_MODE.md — but the
            #     kernel path deliberately keeps infer=False so the
            #     kernel gates control what is stored, byte-for-byte
            #     unchanged.)
            #   native: infer=True — off-the-shelf Mem0 runs its own LLM
            #     fact extraction and hash dedup, storing extracted facts
            #     rather than raw content. This is what mem0_native runs.
            infer = self.mode == "native"
            add_kwargs = {
                "user_id": user_id,
                "metadata": metadata,
                "infer": infer,
            }

            if agent_id:
                add_kwargs["agent_id"] = agent_id

            # Route to per-user collection.
            client = self._get_client_for_user(user_id)
            import sys
            print(
                f"[PER_USER] add_memory routed to "
                f"user_id={user_id}, "
                f"client_id={id(client)}",
                flush=True,
            )
            sys.stderr.write(
                f"[PER_USER] add_memory routed to "
                f"user_id={user_id}\n"
            )
            sys.stderr.flush()
            with open("/tmp/per_user_proof.txt", "a") as f:
                f.write(
                    f"add_memory user_id={user_id} "
                    f"client_id={id(client)}\n"
                )
            logger.debug(
                "Routing add_memory to user_id=%s", user_id
            )

            # Add memory to per-user Mem0 collection.
            #
            # kernel mode: pass the raw content string (infer=False
            # stores it directly) — unchanged.
            #
            # native mode: pass Mem0's expected message form so its
            # extraction LLM sees role-tagged turns, and scope the call
            # in an extraction-token capture context so infer=True's
            # extraction LLM tokens are attributed to the active trial.
            # ``memory_note.metadata`` may carry a pre-built
            # ``mem0_messages`` list (set by ConversationExtractor in
            # native mode for user+assistant turns); otherwise the raw
            # content is wrapped as a single user message.
            if self.mode == "native":
                from aios.memory.mem0_extraction_tokens import (
                    capture_extraction_usage,
                )
                meta = getattr(memory_note, "metadata", None) or {}
                messages = meta.get("mem0_messages")
                if not isinstance(messages, list) or not messages:
                    messages = [
                        {"role": "user", "content": memory_note.content}
                    ]
                trial_id = meta.get("trial_id")
                with capture_extraction_usage(trial_id) as _usage:
                    result = client.add(messages, **add_kwargs)
                # Stash the captured extraction usage on the provider so
                # the manager/syscall can surface it (best-effort;
                # thread-local via the return value is preferred, but a
                # last-write cache is enough for the single-threaded
                # add path per syscall).
                self._last_extraction_usage = _usage.as_dict()
                logger.info(
                    "MEM0_EXTRACTION_USAGE trial_id=%s prompt=%d "
                    "completion=%d total=%d calls=%d estimated=%s",
                    trial_id,
                    _usage.prompt_tokens,
                    _usage.completion_tokens,
                    _usage.total_tokens,
                    _usage.call_count,
                    _usage.estimated,
                )
            else:
                result = client.add(memory_note.content, **add_kwargs)

            # Extract memory ID from result
            memory_id = self._extract_memory_id(result)

            # Fall back to original memory_note ID if Mem0
            # doesn't return one
            memory_id = memory_id or memory_note.id

            # --- Diagnostic: verify memory was stored ---
            try:
                all_for_user = client.get_all(
                    filters={"user_id": user_id},
                    top_k=self._GET_ALL_TOP_K,
                )
                stored_count = len(
                    self._normalize_get_all_result(
                        all_for_user
                    )
                )
            except Exception as diag_err:
                stored_count = f"<error: {diag_err}>"
            logger.info(
                "[MEM0_DEBUG] add: user_id=%s, "
                "content='%s', memory_id=%s, "
                "add_result_type=%s, "
                "total_stored_for_user=%s",
                user_id,
                (memory_note.content or "")[:80],
                memory_id,
                type(result).__name__,
                stored_count,
            )
            # Also print to ensure capture in kernel.log
            print(
                f"[MEM0_DEBUG] add: user_id={user_id}, "
                f"content='{(memory_note.content or '')[:80]}', "
                f"memory_id={memory_id}, "
                f"add_result_type={type(result).__name__}, "
                f"total_stored_for_user={stored_count}",
                flush=True,
            )

            # Wait until the memory is visible through get_all()
            # so downstream retrievals (and the write barrier)
            # observe the committed state.
            if memory_id:
                self._await_searchable(
                    memory_id, user_id, client=client
                )
            else:
                logger.warning(
                    "add_memory: Mem0 write succeeded but no "
                    "memory_id was returned user_id=%s",
                    user_id,
                )
            
            return MemoryResponse(success=True, memory_id=memory_id)
            
        except Exception as e:
            return MemoryResponse(
                success=False,
                error=f"Mem0 add_memory failed: {str(e)}"
            )
    
    def remove_memory(self, memory_id: str) -> MemoryResponse:
        """Remove a memory from Mem0 by ID.
        
        Args:
            memory_id: Unique identifier of the memory to remove
        
        Returns:
            MemoryResponse with success=True on successful removal,
            or success=False with error message on failure.
        """
        try:
            # Without additional context, route to the default
            # user's collection. Callers that need precise
            # routing should ensure the memory was written to the
            # correct per-user collection.
            user_id = self._resolve_op_user_id()
            client = self._get_client_for_user(user_id)
            logger.debug(
                "Routing remove_memory to user_id=%s",
                user_id,
            )
            client.delete(memory_id)
            return MemoryResponse(success=True, memory_id=memory_id)
        except Exception as e:
            return MemoryResponse(
                success=False,
                error=f"Mem0 remove_memory failed: {str(e)}"
            )
    
    def delete_user_memory(self, memory_id: str, user_id: str) -> bool:
        """Delete ``memory_id`` from ``user_id``'s own collection.

        ``remove_memory`` routes to the DEFAULT user's collection; the
        write-tier expiry (Subtask 12) needs the owning user's. Returns
        True when the delete call succeeded.
        """
        try:
            self._get_client_for_user(user_id).delete(memory_id)
            return True
        except Exception as e:
            logger.warning(
                "delete_user_memory failed for %s: %s", memory_id, e)
            return False

    def set_user_memory_metadata(
        self, memory_id: str, user_id: str, updates: Dict[str, Any]
    ) -> bool:
        """Merge ``updates`` into one stored memory's metadata, leaving
        its content and embedding untouched (Subtask 12 promotion sets
        ``tier="active"``). Returns True on success, False when the
        memory is not in ``user_id``'s collection.

        Mem0 keeps the memory text (``data``), ``user_id`` and the
        sharing fields in this same metadata dict, so the existing dict
        is read first and the MERGED dict written back: the result does
        not depend on whether the installed ChromaDB merges or replaces
        metadata on ``update`` (1.5.8 merges), and an unknown id — which
        ``update`` ignores without error — is reported as a failure.
        """
        try:
            client = self._get_client_for_user(user_id)
            collection = getattr(
                getattr(client, "vector_store", None), "collection", None)
            if collection is None:
                return False
            existing = collection.get(
                ids=[memory_id], include=["metadatas"])
            if not existing.get("ids"):
                return False
            merged = dict((existing.get("metadatas") or [None])[0] or {})
            merged.update(updates)
            collection.update(ids=[memory_id], metadatas=[merged])
            return True
        except Exception as e:
            logger.warning(
                "set_user_memory_metadata failed for %s: %s", memory_id, e)
            return False

    def get_user_memory(
        self, memory_id: str, user_id: str
    ) -> Optional[Dict[str, Any]]:
        """One stored memory read from ``user_id``'s collection:
        ``{"content": text, "metadata": dict}``, or ``None`` when the id
        is not there. (``get_memory`` has no user context and reads the
        default user's collection.)"""
        try:
            client = self._get_client_for_user(user_id)
            collection = getattr(
                getattr(client, "vector_store", None), "collection", None)
            if collection is None:
                return None
            got = collection.get(ids=[memory_id], include=["metadatas"])
            if not got.get("ids"):
                return None
            metadata = dict((got.get("metadatas") or [None])[0] or {})
            return {"content": metadata.get("data", ""),
                    "metadata": metadata}
        except Exception as e:
            logger.warning(
                "get_user_memory failed for %s: %s", memory_id, e)
            return None

    def update_memory(self, memory_note: 'MemoryNote') -> MemoryResponse:
        """Update an existing memory in Mem0.
        
        Args:
            memory_note: The memory note with updated content/metadata
        
        Returns:
            MemoryResponse with success=True and memory_id on success,
            or success=False with error message on failure.
        """
        from aios.memory.note import MemoryNote
        
        if not isinstance(memory_note, MemoryNote):
            return MemoryResponse(
                success=False,
                error=f"Expected MemoryNote, got {type(memory_note).__name__}"
            )
        
        try:
            # Resolve user_id from the memory note's metadata.
            user_id = self._resolve_op_user_id(
                metadata=(
                    memory_note.metadata
                    if hasattr(memory_note, "metadata")
                    else None
                ),
            )
            client = self._get_client_for_user(user_id)
            logger.debug(
                "Routing update_memory to user_id=%s",
                user_id,
            )
            before = self.get_user_memory(memory_note.id, user_id)
            # Mem0 update takes memory_id and new data; it re-embeds
            # the text and rewrites data / hash / updated_at.
            client.update(memory_note.id, memory_note.content)
            # Mem0 rebuilds the payload from a short list of keys. Put
            # back any other key (memory_type, owner_agent,
            # sharing_policy, tier, ...) the vector store did not keep,
            # so the result does not depend on whether it merges or
            # replaces metadata on update.
            if before is not None:
                after = self.get_user_memory(memory_note.id, user_id)
                lost = {
                    key: value
                    for key, value in before["metadata"].items()
                    if after is not None
                    and key not in after["metadata"]
                }
                if lost:
                    self.set_user_memory_metadata(
                        memory_note.id, user_id, lost)
            return MemoryResponse(success=True, memory_id=memory_note.id)
        except Exception as e:
            return MemoryResponse(
                success=False,
                error=f"Mem0 update_memory failed: {str(e)}"
            )
    
    def get_memory(self, memory_id: str) -> MemoryResponse:
        """Retrieve a memory from Mem0 by ID.
        
        Args:
            memory_id: Unique identifier of the memory to retrieve
        
        Returns:
            MemoryResponse with success=True, content, and metadata on success,
            or success=False with error message if memory not found.
        """
        if not isinstance(memory_id, str):
            return MemoryResponse(
                success=False,
                error="Memory id must be a string"
            )
        
        try:
            # get_memory only receives memory_id — no user_id
            # context. Route to the default user's collection.
            user_id = self._resolve_op_user_id()
            client = self._get_client_for_user(user_id)
            logger.debug(
                "Routing get_memory to user_id=%s",
                user_id,
            )
            result = client.get(memory_id)
            
            if result is None:
                return MemoryResponse(success=False, error="Memory not found")
            
            # Extract content and metadata from Mem0 result
            content = result.get("memory", "") if isinstance(result, dict) else str(result)
            metadata = result.get("metadata", {}) if isinstance(result, dict) else {}
            
            return MemoryResponse(
                success=True,
                content=content,
                metadata={
                    "keywords": metadata.get("keywords", []),
                    "tags": metadata.get("tags", []),
                    "category": metadata.get("category", "Uncategorized"),
                    "timestamp": metadata.get("timestamp", "")
                }
            )
        except Exception as e:
            return MemoryResponse(
                success=False,
                error=f"Mem0 get_memory failed: {str(e)}"
            )

    def _collection_space(self, collection) -> str:
        """Read a ChromaDB collection's configured distance metric.

        Mirrors ``ChromaRetriever.space`` in ``aios/memory/retrievers``:
        Chroma defaults to ``l2`` when no ``hnsw:space`` is set. Read
        defensively across Chroma versions; falls back to ``l2``.
        """
        try:
            cfg = collection._model.configuration_json
            return cfg.get("hnsw", {}).get("space", "l2")
        except Exception:
            meta = getattr(collection, "metadata", None) or {}
            return meta.get("hnsw:space", "l2")

    def _raw_similarity_by_id(
        self, content: str, user_id: str
    ) -> Dict[str, float]:
        """Map memory id -> real similarity for a query.

        Queries the per-user ChromaDB collection directly for the raw
        distance of each stored memory to ``content`` (the semantic
        signal Mem0's get_all/search paths do not expose usably), then
        converts each distance to a bounded, monotonic similarity via
        the metric-aware ``distance_to_similarity`` helper.

        Best-effort: returns an empty map on any failure (missing
        client/collection, empty query, Chroma error) so the caller
        falls back to ``similarity=None`` (fail-open) rather than
        breaking retrieval.

        Args:
            content: The query text to score memories against.
            user_id: The resolved per-user collection scope.

        Returns:
            ``{memory_id: similarity}`` for every stored memory in the
            user's collection (empty on failure).
        """
        if not content:
            return {}
        try:
            from aios.memory.retrievers import distance_to_similarity

            client = self._get_client_for_user(user_id)
            embedder = getattr(client, "embedding_model", None)
            vector_store = getattr(client, "vector_store", None)
            collection = getattr(vector_store, "collection", None)
            if embedder is None or collection is None:
                return {}

            space = self._collection_space(collection)
            query_embedding = embedder.embed(content, "search")

            # Score every memory in this (small, per-user) collection.
            n_results = max(collection.count(), 1)
            res = collection.query(
                query_embeddings=[list(query_embedding)],
                n_results=n_results,
            )

            ids = res.get("ids") or []
            distances = res.get("distances") or []
            id_row = ids[0] if ids and isinstance(ids[0], list) else ids
            dist_row = (
                distances[0]
                if distances and isinstance(distances[0], list)
                else distances
            )

            sim_by_id: Dict[str, float] = {}
            for doc_id, distance in zip(id_row, dist_row):
                if doc_id is None or distance is None:
                    continue
                sim_by_id[doc_id] = distance_to_similarity(
                    distance, space
                )
            # Opt-in gate TRACE (Subtask 12; purely additive). Reads the
            # memory.gate_trace.enabled flag; emits nothing when off, and
            # never alters the returned map.
            try:
                from aios.config.config_manager import (
                    config as _gc,
                )
                if (
                    (_gc.get_memory_config() or {})
                    .get("gate_trace", {})
                    .get("enabled", False)
                    and sim_by_id
                ):
                    vals = list(sim_by_id.values())
                    logger.info(
                        "GATE_TRACE raw_similarity user_id=%s space=%s "
                        "n=%d sim_min=%.4f sim_mean=%.4f sim_max=%.4f",
                        user_id, space, len(vals), min(vals),
                        sum(vals) / len(vals), max(vals),
                    )
            except Exception:  # pragma: no cover - trace must never break
                pass
            return sim_by_id
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "retrieve_memory: raw-distance similarity probe "
                "failed for user_id=%s (%s); similarity will be None",
                user_id,
                e,
            )
            return {}

    def _retrieve_native(
        self,
        client,
        content: str,
        k: int,
        search_user_id: str,
        agent_id: Optional[str],
    ) -> MemoryResponse:
        """Native-mode retrieval via Mem0's own ``search()``.

        Uses Mem0's default threshold and rerank, returns Mem0's fused
        ``score`` and the memory id in the normalized result shape. No
        cross-agent sharing filter and no raw-Chroma probe — this is the
        off-the-shelf Mem0 read path. ``similarity`` is set to Mem0's
        ``score`` here (native mode's score is real, unlike the kernel
        get_all path where it is None).
        """
        filters = {"user_id": search_user_id}
        if agent_id:
            filters["agent_id"] = agent_id
        try:
            raw = client.search(
                query=content, filters=filters, top_k=k
            )
        except Exception as e:
            return MemoryResponse(
                success=False,
                error=f"Mem0 native search failed: {str(e)}",
            )

        items = self._normalize_get_all_result(raw)
        logger.info(
            "[MEM0_DEBUG] retrieve(native search): user_id=%s, "
            "top_k=%d, result_count=%d",
            search_user_id,
            k,
            len(items),
        )
        search_results = []
        for item in items[:k]:
            if not isinstance(item, dict):
                continue
            metadata = _enrich_metadata(
                self._extract_filter_metadata(item)
            )
            score = item.get("score")
            search_results.append({
                "memory_id": item.get("id"),
                "content": item.get("memory", ""),
                "keywords": metadata.get("keywords", []),
                "tags": metadata.get("tags", []),
                "category": metadata.get(
                    "category", "Uncategorized"
                ),
                "timestamp": metadata.get("timestamp", ""),
                # Mem0's fused score is real in native mode; expose it
                # both as ``score`` (native's native field) and
                # ``similarity`` for any downstream reader.
                "score": score,
                "similarity": score,
                "metadata": metadata,
            })
        return MemoryResponse(
            success=True,
            search_results=search_results,
        )

    def retrieve_memory(self, query: MemoryQuery) -> MemoryResponse:
        """Search for memories in Mem0 matching the query.
        
        Performs semantic search using Mem0's search functionality to
        find memories similar to the query content.  Results are
        filtered by cross-agent sharing rules when ``agent_name``,
        ``user_id``, or ``sharing_policy`` are present in
        ``query.params``.
        
        Args:
            query: MemoryQuery containing:
                  - params["content"]: The search query text
                  - params["k"]: Maximum number of results to return
                  - params["agent_name"]: (optional) requesting agent
                  - params["user_id"]: (optional) user-scope filter
                  - params["sharing_policy"]: (optional) policy filter
                  - params["agent_id"]: Optional agent ID for search
        
        Returns:
            MemoryResponse with success=True and search_results on
            success.
        """
        try:
            content = query.params.get("content", "")
            k = query.params.get("k", 5)
            agent_name = query.params.get("agent_name")
            sharing_policy = query.params.get(
                "sharing_policy"
            )

            # Use user_id from params when provided;
            # fall back to agent_name (which scopes to the
            # memories stored by ConversationExtractor for
            # this agent), then to the configured default.
            user_id = query.params.get("user_id")
            search_user_id = (
                user_id
                if user_id is not None
                else (agent_name or self.default_user_id)
            )

            agent_id = query.params.get(
                "agent_id", self.default_agent_id
            )

            # Route to per-user collection.
            client = self._get_client_for_user(search_user_id)
            logger.debug(
                "Routing retrieve_memory to user_id=%s",
                search_user_id,
            )

            # Native mode: use Mem0's own search() (semantic + hybrid
            # when available), returning Mem0's fused score and memory
            # id. No get_all(), no raw-Chroma similarity probe, no
            # cross-agent sharing filter (native Mem0 has no sharing
            # concept — all agents share one user_id scope).
            if self.mode == "native":
                return self._retrieve_native(
                    client, content, k, search_user_id, agent_id
                )

            # Read the user's WHOLE collection: Mem0's get_all
            # stops at 20 rows unless top_k says otherwise (see
            # _GET_ALL_TOP_K).
            get_all_filters: dict = {
                "user_id": search_user_id,
            }
            if agent_id:
                get_all_filters["agent_id"] = agent_id

            raw_result = client.get_all(
                filters=get_all_filters,
                top_k=self._GET_ALL_TOP_K,
            )

            # Normalise get_all response into a flat list.
            items = self._normalize_get_all_result(raw_result)

            # Real similarity signal: get_all() does not return a
            # distance/score (Mem0 drops it via model_dump(exclude=
            # {"score"})) and Mem0's search() clamps the semantic
            # distance to a saturated 1.0 ceiling, so both leave the
            # 'similarity' field unusable for the retrieve-time gates.
            # Instead, query the per-user ChromaDB collection directly
            # for the raw distance per memory id and convert it with the
            # metric-aware distance_to_similarity helper (the same
            # conversion the InHouseProvider path uses). Best-effort:
            # any failure leaves similarity as None (fail-open), never
            # breaking retrieval.
            similarity_by_id = self._raw_similarity_by_id(
                content, search_user_id
            )

            # --- Diagnostic ---
            logger.info(
                "[MEM0_DEBUG] retrieve(get_all): "
                "user_id=%s, top_k=%d, result_count=%d",
                search_user_id,
                k,
                len(items),
            )
            print(
                f"[MEM0_DEBUG] retrieve(get_all): "
                f"user_id={search_user_id}, "
                f"top_k={k}, result_count={len(items)}",
                flush=True,
            )

            # Per-user collections provide physical user isolation;
            # the sharing filter still enforces agent-level
            # visibility within the user's collection.
            # Apply cross-agent sharing filter ONLY when the
            # query is explicitly cross-agent (sharing_policy
            # is set in params). For basic user-scoped
            # retrieval, get_all() with the user_id filter
            # already provides correct scoping. Running the
            # sharing filter on basic calls drops memories
            # that lack owner_agent metadata (i.e., all
            # memories written without cross-agent fields).
            if agent_name is not None and sharing_policy is not None:
                pre_filter_count = len(items)
                items = _apply_sharing_filter(
                    items,
                    agent_name,
                    user_id,
                    sharing_policy,
                    self._extract_filter_metadata,
                )
                logger.debug(
                    "retrieve_memory sharing filter: "
                    "retained %d/%d for agent=%s "
                    "user_id=%s policy=%s",
                    len(items),
                    pre_filter_count,
                    agent_name,
                    user_id,
                    sharing_policy,
                )

            # Rank the rows this caller can see (after the sharing
            # filter) by similarity, most similar first, THEN take k.
            # get_all returns storage order, so slicing first would
            # hide every memory stored after the first k. The sort is
            # stable: ties, and rows with no similarity (probe
            # failed), keep storage order, after the scored rows.
            items = sorted(
                items,
                key=lambda item: -(
                    similarity_by_id.get(item.get("id"), float("-inf"))
                    if isinstance(item, dict) else float("-inf")
                ),
            )

            # Map ranked items to standard format, respecting k.
            search_results = []
            for item in items[:k]:
                if not isinstance(item, dict):
                    continue
                metadata = _enrich_metadata(
                    self._extract_filter_metadata(item)
                )
                search_results.append({
                    # Emit the underlying Mem0 item id so downstream
                    # reward attribution has a stable key to reference.
                    "memory_id": item.get("id"),
                    "content": item.get("memory", ""),
                    "keywords": metadata.get(
                        "keywords", []
                    ),
                    "tags": metadata.get("tags", []),
                    "category": metadata.get(
                        "category", "Uncategorized"
                    ),
                    "timestamp": metadata.get(
                        "timestamp", ""
                    ),
                    "score": item.get("score"),
                    # Real, differentiated similarity computed from the
                    # raw ChromaDB distance via distance_to_similarity
                    # (metric-aware). Falls back to None when the raw
                    # distance for this id is unavailable so the
                    # gate consumers fail open rather than break.
                    "similarity": similarity_by_id.get(
                        item.get("id")
                    ),
                    "metadata": metadata,
                })
            
            return MemoryResponse(
                success=True,
                search_results=search_results,
            )
            
        except Exception as e:
            return MemoryResponse(
                success=False,
                error=(
                    f"Mem0 retrieve_memory failed: "
                    f"{str(e)}"
                ),
            )
    
    def retrieve_memory_raw(self, query: MemoryQuery) -> List['MemoryNote']:
        """Retrieve raw memory objects from Mem0 for internal processing.
        
        Similar to retrieve_memory but returns raw MemoryNote objects
        instead of a formatted MemoryResponse.  Results are filtered
        by cross-agent sharing rules when ``agent_name``,
        ``user_id``, or ``sharing_policy`` are present in
        ``query.params``.
        
        Args:
            query: MemoryQuery containing:
                  - params["content"]: The search query text
                  - params["k"]: Maximum number of results (default: 5)
                  - params["agent_name"]: (optional) requesting agent
                  - params["user_id"]: (optional) user-scope filter
                  - params["sharing_policy"]: (optional) policy filter
                  - params["agent_id"]: Optional agent ID for search
        
        Returns:
            List of MemoryNote objects matching the query.
        """
        from aios.memory.note import MemoryNote
        
        content = query.params.get("content", "")
        k = query.params.get("k", 5)
        agent_name = query.params.get("agent_name")
        sharing_policy = query.params.get("sharing_policy")

        # Use user_id from params when provided;
        # fall back to agent_name (which scopes to the
        # memories stored by ConversationExtractor for
        # this agent), then to the configured default.
        user_id = query.params.get("user_id")
        search_user_id = (
            user_id
            if user_id is not None
            else (agent_name or self.default_user_id)
        )

        agent_id = query.params.get(
            "agent_id", self.default_agent_id
        )

        # Route to per-user collection.
        client = self._get_client_for_user(search_user_id)
        logger.debug(
            "Routing retrieve_memory_raw to user_id=%s",
            search_user_id,
        )

        # Read the user's WHOLE collection (see _GET_ALL_TOP_K).
        get_all_filters: dict = {
            "user_id": search_user_id,
        }
        if agent_id:
            get_all_filters["agent_id"] = agent_id

        try:
            raw_result = client.get_all(
                filters=get_all_filters,
                top_k=self._GET_ALL_TOP_K,
            )
        except Exception:
            return []

        items = self._normalize_get_all_result(raw_result)

        # --- Diagnostic ---
        logger.info(
            "[MEM0_DEBUG] retrieve_raw(get_all): "
            "user_id=%s, top_k=%d, result_count=%d",
            search_user_id,
            k,
            len(items),
        )
        print(
            f"[MEM0_DEBUG] retrieve_raw(get_all): "
            f"user_id={search_user_id}, "
            f"top_k={k}, result_count={len(items)}",
            flush=True,
        )

        # Per-user collections provide physical user isolation;
        # the sharing filter still enforces agent-level
        # visibility within the user's collection.
        # Apply cross-agent sharing filter ONLY when the
        # query is explicitly cross-agent (sharing_policy
        # is set in params). See retrieve_memory() for
        # rationale.
        if agent_name is not None and sharing_policy is not None:
            pre_filter_count = len(items)
            items = _apply_sharing_filter(
                items,
                agent_name,
                user_id,
                sharing_policy,
                self._extract_filter_metadata,
            )
            logger.debug(
                "retrieve_memory_raw sharing filter: "
                "retained %d/%d for agent=%s "
                "user_id=%s policy=%s",
                len(items),
                pre_filter_count,
                agent_name,
                user_id,
                sharing_policy,
            )

        # Convert filtered items to MemoryNote objects,
        # respecting k on the filtered set.
        memory_notes = []
        for item in items[:k]:
            if not isinstance(item, dict):
                continue
            metadata = _enrich_metadata(
                self._extract_filter_metadata(item)
            )
            memory_note = MemoryNote(
                content=item.get("memory", ""),
                id=(
                    item.get("id")
                    or metadata.get("memory_note_id")
                ),
                keywords=metadata.get("keywords", []),
                tags=metadata.get("tags", []),
                category=metadata.get(
                    "category", "Uncategorized"
                ),
                context=metadata.get("context", "General"),
                timestamp=metadata.get("timestamp"),
                metadata=metadata,
            )
            memory_notes.append(memory_note)
        
        return memory_notes
    
    def close(self) -> None:
        """Clean up Mem0 resources.
        
        Properly disconnects from Mem0 services and releases resources.
        """
        # Mem0 client doesn't require explicit cleanup
        # but we reset the client reference
        self.client = None

    def count_user_memories(self, user_id: str) -> int:
        """Ungated stored-memory count for ``user_id`` via ``get_all``.

        Overrides the base default (which would run a raw retrieval) with
        the cheaper direct Mem0 ``get_all(filters={"user_id": ...})`` on
        the per-user collection — the same ungated path the write-time
        diagnostic uses. This is the episode ``store_count`` metric; it
        NEVER routes through the gated retrieve path, so a retrieve gate
        dropping everything still reports the true stored count. Returns
        0 on any error (best-effort).

        ``top_k`` is passed explicitly (see ``_GET_ALL_TOP_K``); the
        default page silently capped this count at 20.
        """
        try:
            client = self._get_client_for_user(user_id)
            raw = client.get_all(
                filters={"user_id": user_id},
                top_k=self._GET_ALL_TOP_K,
            )
            return len(self._normalize_get_all_result(raw))
        except Exception:  # pragma: no cover - defensive
            return 0
