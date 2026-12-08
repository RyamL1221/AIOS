"""
The host of the memory pipeline library (NeurIPS Subtask 22;
docs/SECOND_RUNTIME.md, "The library move").

A deployment that serves several agents from one memory layer holds one
``MemoryHost``: the shared parts every agent's requests go through (one
write barrier, one registry of users and its identity rules, one
session registry, one quota, one tombstone store) and the rules that
accept a request and serve it over a ``MemoryPipeline`` built per
request:

- M1, the composition (``configure``, ``memory_pipeline``,
  ``pipeline_settings``);
- M2, canonical ids at acceptance and the agent's own scope;
- M3, the stamp table (``stamp_request``);
- M4, session binding (``open_session``, ``bind_request``,
  ``bind_chat_user``, ``honored_session``, ``accept_chat``);
- M5, a chat's arrival snapshot;
- M6, the mapping of each operation onto the library
  (``serve_request``);
- M7, the release of a stamp that never reaches the library;
- M8, the measurement reads' waits (``await_writes``, ``audit_rows``,
  ``cost_user``);
- M9, a consumer's own retrieval config (``consumer_pipeline``);
- M10, a write stored after the reply (``write_in_background``,
  ``serve_or_release``).

The AIOS kernel's ``MemoryManager`` is a ``MemoryHost``: it adds the
kernel's configuration file, the SDK's response type and the syscall
check, and passes its own logger, so the kernel's log lines keep their
logger. The LangGraph layer of Subtask 22 builds one directly. Neither
redefines a rule here.

A request is any object with ``agent_name``, ``query.operation_type``,
``query.params`` and, set by ``stamp_request``, ``barrier_seq`` and
``barrier_snapshot`` (``0``, the default, skips the barrier), and
optionally ``session_token``: the kernel's ``MemorySyscall``, or
``HostRequest``. A reply is a dict of the SDK response's fields (the
kernel wraps it in ``MemoryResponse``), or, for a successful
``retrieve_memory_raw``, a list of ``MemoryNote``.
"""
import dataclasses
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..note import MemoryNote
from ..providers.base import Candidate, ProviderError
from .ablation import Ablation
from .barrier import MemoryWriteBarrier, WaitOutcome
from .deletion import LIST_TOP_K
from .facade import MemoryPipeline, note_from_request, untagged
from .identity import IdentityResolver, IdentityRules, SessionRegistry
from .identity import UnknownSession
from .quota import QuotaSettings, WriteQuota
from .selector import Selector, commits_synchronously
from .settings import PipelineSettings
from .tombstones import TombstoneStore
from .visibility import Visibility

_logger = logging.getLogger(__name__)

Reply = Any  # Dict[str, Any], or List[MemoryNote]


@dataclass
class HostQuery:
    """A memory request's operation and parameters (the SDK's
    ``MemoryQuery`` has the same two fields)."""

    operation_type: str
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HostRequest:
    """A request as a host without the SDK carries it."""

    agent_name: str
    query: HostQuery
    session_token: Optional[str] = None
    barrier_seq: int = 0
    barrier_snapshot: int = 0


def host_ablation(host: Any) -> Ablation:
    """A host's ablation switches: the full kernel for one built
    without them (tests build managers with ``__new__``, and doubles
    borrow its methods)."""
    return getattr(host, "ablation", None) or Ablation()


class HostIdentity(IdentityResolver):
    """The host's one identity registry, shared by every agent: a write
    by any agent registers its user in the host's registry
    (docs/REPLICATED_LOGIC.md, difference 2)."""

    def __init__(self, host: "MemoryHost"):
        super().__init__(
            registry=getattr(host, "_known_user_ids", None),
            logger=host.logger,
            rules=getattr(host, "identity_rules", None),
        )
        self._host = host

    def register(self, user_id: str) -> None:
        self._host._register_user_id(user_id)
        self._host.logger.info(
            "Registered user_id=%s (latest=%s, known=%s)",
            user_id,
            self._host.latest_user_id,
            self._host.known_user_ids,
        )


def failure_reply(
    log: logging.Logger, operation: str, request: Any, error: Exception
) -> Dict[str, Any]:
    """A failed operation as a reply, logged with its cause."""
    log.warning(
        "%s failed for agent=%s: %s",
        operation,
        request.agent_name,
        error,
        exc_info=not isinstance(error, ProviderError),
    )
    if isinstance(error, ProviderError):
        return {"success": False, "error": str(error)}
    return {"success": False, "error": f"{type(error).__name__}: {error}"}


# What a consumer's retrieval config may set, and the setting each
# replaces (as a replicated V4 consumer's own pipeline does).
CONSUMER_CONFIG_KEYS = ("k", "relevance_threshold", "max_memory_tokens")


def consumer_pipeline(pipeline: MemoryPipeline, consumer_config: dict,
                      k: int, max_tokens: int):
    """The pipeline, k and token budget a consumer's own retrieval
    config gives (the ablation ``consumer_config: honor``), as a
    replicated agent built with that config would run
    (``dataclasses.replace`` of the settings, the host's barrier,
    resolver, tombstones and quota kept). An unknown key raises
    ``ValueError``."""
    unknown = set(consumer_config) - set(CONSUMER_CONFIG_KEYS)
    if unknown:
        raise ValueError(
            f"consumer retrieval config: unknown keys {sorted(unknown)}"
        )
    changes = {}
    if consumer_config.get("k") is not None:
        k = int(consumer_config["k"])
        changes["max_injected_memories"] = k
    if consumer_config.get("relevance_threshold") is not None:
        changes["relevance_threshold"] = float(
            consumer_config["relevance_threshold"]
        )
    if consumer_config.get("max_memory_tokens") is not None:
        max_tokens = int(consumer_config["max_memory_tokens"])
        changes["max_memory_tokens"] = max_tokens
    settings = dataclasses.replace(pipeline.settings, **changes)
    own = MemoryPipeline(
        pipeline.provider, settings,
        barrier=pipeline.barrier, resolver=pipeline.resolver,
        tombstones=pipeline.tombstones, usage_tag=pipeline.usage_tag,
        quota=pipeline.quota,
    )
    return own, k, max_tokens


def honors_consumer_config(pipeline: MemoryPipeline,
                           consumer_config: Optional[dict]) -> bool:
    """Whether a chat's own retrieval config is applied: only when it
    sent one and the ablation ``consumer_config: honor`` is on."""
    return bool(consumer_config) and (
        pipeline.settings.ablation.honors_consumer_config
    )


def write_in_background(
    stamp: Callable[[Any], None],
    store: Callable[[Any], Any],
    release: Callable[[Any], None],
    request: Any,
) -> threading.Thread:
    """Stamp a write on the caller's thread, then store it on a daemon
    thread (M10). The stamp comes first so that a reply returned before
    the store finishes cannot let a read accepted after it miss the
    write. A thread that cannot start releases the stamp and raises."""
    stamp(request)
    try:
        thread = threading.Thread(target=store, args=(request,),
                                  daemon=True)
        thread.start()
    except Exception:
        release(request)
        raise
    return thread


def serve_or_release(serve: Callable[[Any], Any],
                     release: Callable[[Any], None], request: Any) -> Any:
    """Serve a stamped write; if serving raises, release its stamp (a
    second release is a no-op) and re-raise (M7)."""
    try:
        return serve(request)
    except Exception:
        release(request)
        raise


class MemoryHost:
    """One memory layer's shared parts and acceptance rules.

    Args:
        provider: The store (``MemoryProvider``).
        memory_config: A ``memory:`` block (``configure``).
        tombstones: The store's tombstones; omitted, kept in memory.
        usage_tag: A context manager factory that tags provider calls
            with their user (``cerebrum.utils.usage.tagged``); omitted,
            nothing is tagged.
        logger: Where the rules log; omitted, this module's logger.
    """

    logger = _logger
    usage_tag = staticmethod(untagged)

    def __init__(
        self,
        provider: Any,
        memory_config: Optional[Dict[str, Any]] = None,
        *,
        tombstones: Optional[TombstoneStore] = None,
        usage_tag: Optional[Callable] = None,
        logger: Optional[logging.Logger] = None,
    ):
        if logger is not None:
            self.logger = logger
        if usage_tag is not None:
            self.usage_tag = usage_tag
        self._known_user_ids: "OrderedDict[str, float]" = OrderedDict()
        self.provider = provider
        self.configure(memory_config or {})
        self.tombstones = (
            tombstones if tombstones is not None else TombstoneStore()
        )

    # -- M1: the composition -------------------------------------------

    def configure(self, memory_config: Dict[str, Any]) -> None:
        """Build the shared parts and read the selection settings from a
        ``memory:`` block, validating it (a bad block fails here, at
        startup)."""
        # The one identity rule set (memory.identity): every request's
        # user id is canonicalized once, at acceptance
        # (docs/HETEROGENEITY.md).
        self.identity_rules = IdentityRules.from_config(
            memory_config.get("identity")
        )
        # The ablation switches (memory.ablate; Subtask 19,
        # docs/ABLATION.md), every one the full kernel by default. Under
        # ``identity: claim`` a request is served for the id the agent
        # claims: no session binding and no canonicalization (the
        # configured rules are still reported).
        self.ablation = Ablation.from_config(memory_config.get("ablate"))
        self.configured_identity_rules = self.identity_rules
        if not self.ablation.binds_identity:
            self.identity_rules = IdentityRules()
        # The sessions: a request that names one is bound to its user
        # (Subtask 18, docs/STRESS_DIMENSIONS.md).
        self.sessions = SessionRegistry()
        # One write quota for every request, as one barrier
        # (memory.write_quota; off by default). Validated here.
        self.write_quota = WriteQuota(QuotaSettings.from_config(
            memory_config.get("write_quota")
        ))
        barrier_config = memory_config.get("write_barrier", {}) or {}
        self._barrier_config = dict(barrier_config)
        # Under ``barrier: off`` the one barrier still stamps every write
        # and read (so which writes a read could have waited for is
        # known), and no agent's read waits; the measurement reads still
        # do. The configured block is reported.
        self.barrier = MemoryWriteBarrier(
            config=barrier_config if self.ablation.barrier_on
            else dict(barrier_config, waits=False)
        )
        # Selection settings. A threshold of 0.0 ranks scored candidates
        # without dropping any.
        self.relevance_threshold = memory_config.get(
            "relevance_threshold", 0.0
        )
        self.max_injected_memories = memory_config.get(
            "max_injected_memories", 5
        )
        self.max_memory_tokens = memory_config.get(
            "max_memory_tokens", 1500
        )
        # The block's format (Subtask 9d): "compact" (default) or the
        # pre-9d "legacy" block, and what its recency ages count
        # (benchmark v2): "time" (default) or "session". Validated here.
        _block = PipelineSettings.from_memory_config(memory_config)
        self.block_format = _block.block_format
        self.block_recency = _block.block_recency
        self.block_recency_unit = _block.block_recency_unit
        # Whether a later statement retires the earlier rows of its
        # slot ("off" or "exclude"; docs/DELETION_AND_SUPERSESSION.md).
        self.supersession = _block.supersession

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

    def _provider_supports_barrier(self) -> bool:
        """Return True for providers that participate in the
        per-user write barrier: those whose writes are not durable when
        ``add`` returns (``MemoryProvider.synchronous_commit`` false,
        which includes Mem0-shaped test doubles)."""
        return not commits_synchronously(self.provider)

    def pipeline_settings(self) -> PipelineSettings:
        """The host's pipeline settings, as it reports them (the
        kernel's ``/memory/config``) for replicated agents to copy."""
        return PipelineSettings(
            relevance_threshold=getattr(self, "relevance_threshold", 0.0),
            max_injected_memories=getattr(
                self, "max_injected_memories", 5
            ),
            max_memory_tokens=getattr(self, "max_memory_tokens", 1500),
            write_barrier=dict(getattr(self, "_barrier_config", {})),
            block_format=getattr(self, "block_format", "compact"),
            block_recency=getattr(self, "block_recency", False),
            block_recency_unit=getattr(self, "block_recency_unit", "time"),
            supersession=getattr(self, "supersession", "off"),
            write_quota=(
                self.write_quota.settings.as_dict()
                if getattr(self, "write_quota", None) is not None
                else QuotaSettings().as_dict()
            ),
            ablate=host_ablation(self).as_dict(),
        )

    def memory_pipeline(self) -> MemoryPipeline:
        """The library over what placement gives the host: the one
        write barrier and the one identity registry every agent shares.
        Built per call from the current settings."""
        if getattr(self, "_known_user_ids", None) is None:
            self._known_user_ids = OrderedDict()
        return MemoryPipeline(
            self.provider,
            self.pipeline_settings(),
            barrier=getattr(self, "barrier", None),
            resolver=HostIdentity(self),
            tombstones=getattr(self, "tombstones", None),
            # The provider's calls count to the user they serve.
            usage_tag=self.usage_tag,
            quota=getattr(self, "write_quota", None),
        )

    def _resolve_user_id(
        self,
        agent_name: str,
        request_user_id: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the active end-user for a retrieval
        (``IdentityResolver.resolve``)."""
        return IdentityResolver(logger=self.logger).resolve(
            agent_name, request_user_id
        )

    # -- M8: the measurement reads' waits ------------------------------

    def _await_pending_writes(
        self,
        user_id: Optional[str],
        barrier_snapshot: Optional[int] = None,
        required: bool = False,
    ) -> WaitOutcome:
        """Wait for writes accepted before a retrieval of ``user_id``
        (``Selector.await_pending_writes``); ``required`` waits under
        the ablation ``barrier: off`` too (a measurement read)."""
        selector = self.memory_pipeline().selector
        if required:
            return selector.await_pending_writes(
                user_id, barrier_snapshot, required=True
            )
        return selector.await_pending_writes(user_id, barrier_snapshot)

    def await_writes(self, user_id: Optional[str]) -> WaitOutcome:
        """Wait for every write of ``user_id`` accepted so far, as a
        retrieval accepted now would (the cost read reads a trial's
        backend usage after them). A measurement read: it waits under
        the ablation ``barrier: off`` too."""
        return self._await_pending_writes(user_id, required=True)

    def cost_user(self, user_id: Optional[str]) -> Tuple[Any, str]:
        """The cost read's user and wait: the canonical id (usage is
        tagged with canonical ids), after every write of it accepted so
        far (a turn stored after the reply, in the background, still
        makes its calls). Returns the id and the wait's outcome name."""
        uid = self.canonical_user_id(user_id)
        return uid, self.await_writes(uid).name

    def audit_rows(self, user_id: str) -> Dict[str, Any]:
        """Every row the store holds for ``user_id``, of every agent,
        unfiltered: no visibility rule and no tombstone guard (the
        kernel's ``GET /memory/audit``). The benchmark harness's audit
        of what a forget left in the store reads this, so a carrier the
        forget missed shows with its text, whatever the guard hides
        from the agents (docs/DELETION_AND_SUPERSESSION.md, "The audit
        reads the store"). Not a retrieval path: no agent uses it.
        Waits for the user's writes accepted before it, as a listing
        does. ``at_limit``: the listing reached ``LIST_TOP_K`` and may
        be partial. A measurement read: it waits under the ablation
        ``barrier: off`` too."""
        uid = self.canonical_user_id(user_id)
        self._await_pending_writes(uid, required=True)
        with self.usage_tag(uid):
            found = self.provider.list(uid, LIST_TOP_K)
        return {
            "user_id": uid,
            "rows": [candidate.to_row() for candidate in found],
            "at_limit": len(found) >= LIST_TOP_K,
        }

    # -- M3: the stamp table --------------------------------------------

    def stamp_request(self, request: Any) -> None:
        """Stamp a memory request against the write barrier.

        The only stamping site. It must run before the write can be
        observed as accepted: a write records itself before it is
        enqueued, so any retrieval accepted later sees it pending; a
        retrieval records the high-water mark at acceptance, so later
        writes never delay it. ``add_agentic_memory`` is not stamped over
        the kernel's ``/query``: it is served through
        ``execute_request``, which stamps only its final ``add_memory``,
        as a sub-request, and it is off unless ``memory.agentic_memory``
        is on (Subtask 20b, G9); its branch here covers a direct caller.
        An update is stamped like a write, so a retrieval accepted after
        it reads the new content. A listing is stamped like a retrieval,
        so it includes a conversation turn still being written. A forget
        is stamped like a write, so a retrieval accepted after it waits
        for it; it waits for the writes accepted before it through its
        own sequence minus one (``MemoryPipeline.forget``).
        """
        query = request.query
        operation = query.operation_type
        # Canonical ids before stamping, so the barrier keys of a write
        # and a read for the same user agree.
        self.canonicalize_request(query)
        # A request that names no user is served in the agent's own
        # scope, and is stamped there (Subtask 20b, G10): a write under
        # the scope the library files it in, a read under the scope the
        # selector and the listing wait on: the agent's name in
        # canonical form, the same for both.
        own_scope = self._own_scope(request)
        if operation in ("add_memory", "add_agentic_memory"):
            user_id = (query.params.get("metadata") or {}).get(
                "user_id") or own_scope
            if user_id:
                request.barrier_seq = self.barrier.acquire(user_id)
        elif operation in ("update_memory", "remove_memory"):
            # A delete is a write to what a read returns: stamped like
            # one, so a read accepted after it waits for it (G8).
            user_id = self._update_user_id(query) or own_scope
            if user_id:
                request.barrier_seq = self.barrier.acquire(user_id)
        elif operation == "forget_memory":
            # A forget without a user is refused, so it is not stamped.
            user_id = query.params.get("user_id")
            if user_id:
                request.barrier_seq = self.barrier.acquire(user_id)
        elif operation in (
            "retrieve_memory", "retrieve_memory_raw", "list_memory",
        ):
            user_id = query.params.get("user_id") or own_scope
            if user_id:
                request.barrier_snapshot = self.barrier.snapshot(user_id)

    # -- M4, M5: sessions, binding and the arrival snapshot -------------

    def open_session(self, user_id: Optional[str]) -> str:
        """A session for ``user_id`` (canonicalized), and its token
        (``SessionRegistry.open``)."""
        return self.sessions.open(self.canonical_user_id(user_id))

    def close_session(self, token: Optional[str]) -> bool:
        """End a session; a later request naming it is refused."""
        return self.sessions.close(token)

    def honored_session(self, session_token: Optional[str]):
        """The request's session token as the host honors it: None under
        the ablation ``identity: claim`` (docs/ABLATION.md), when a
        request is served for the id it claims."""
        if not session_token:
            return session_token
        ablation = getattr(self, "ablation", None)
        if ablation is not None and not ablation.binds_identity:
            return None
        return session_token

    def bind_request(
        self, query, session_token: Optional[str]
    ) -> Optional[Dict[str, str]]:
        """Bind a memory request to its session's user, as the host
        honors the session (``honored_session``, then
        ``bind_session``): ``{"claimed", "bound"}`` when the request
        claimed another user, else None. Raises ``UnknownSession``."""
        session_token = self.honored_session(session_token)
        if not session_token:
            return None
        return self.bind_session(query, session_token)

    def bind_session(
        self, query, session_token: Optional[str]
    ) -> Optional[Dict[str, str]]:
        """Bind a memory request to its session's user, in place: its
        ``metadata.user_id`` (a write or an update) and its
        ``params.user_id`` (every other request, and an update that
        names one) become the session's user. The agent's claim is
        never trusted (Subtask 18, docs/STRESS_DIMENSIONS.md,
        "wrong_user").

        Returns ``{"claimed", "bound"}`` when the request claimed
        another user (canonicalized first, so a V2 alias of the user is
        no override), else None. Raises ``UnknownSession`` for a token
        the host does not hold. Without a token, nothing changes."""
        if not session_token:
            return None
        bound = self.sessions.user_of(session_token)
        params = getattr(query, "params", None)
        if not isinstance(params, dict):
            query.params = params = {}
        metadata = params.get("metadata")
        claims = [params.get("user_id")]
        if isinstance(metadata, dict):
            claims.append(metadata.get("user_id"))
        claimed = next((self.canonical_user_id(c) for c in claims if c),
                       None)
        if query.operation_type in ("add_memory", "add_agentic_memory"):
            if not isinstance(metadata, dict):
                params["metadata"] = metadata = {}
            metadata["user_id"] = bound
            if params.get("user_id"):
                params["user_id"] = bound
        else:
            params["user_id"] = bound
            if isinstance(metadata, dict) and metadata.get("user_id"):
                metadata["user_id"] = bound
        if claimed and claimed != bound:
            self.logger.warning(
                "identity overridden: %s claimed user %s in session of "
                "%s (op=%s)", "memory request", claimed, bound,
                query.operation_type,
            )
            return {"claimed": claimed, "bound": bound}
        return None

    def bind_chat_user(
        self, request_user_id: Optional[str], session_token: Optional[str]
    ) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
        """A chat request's user: the session's, with ``{"claimed",
        "bound"}`` when the request claimed another (as
        ``bind_session``). Without a token: the request's own id and
        None. Raises ``UnknownSession``."""
        if not session_token:
            return request_user_id, None
        bound = self.sessions.user_of(session_token)
        claimed = self.canonical_user_id(request_user_id)
        if claimed and claimed != bound:
            self.logger.warning(
                "identity overridden: chat request claimed user %s in "
                "session of %s", claimed, bound,
            )
            return bound, {"claimed": claimed, "bound": bound}
        return bound, None

    def accept_chat(
        self,
        request_user_id: Optional[str],
        agent_name: Optional[str],
        session_token: Optional[str],
    ):
        """Accept a chat request: its user (from its session when the
        host honors one, recording the claim it overrode), the barrier
        snapshot taken now, and the key its stored turn counts to in the
        write quota: the session token as sent, also under
        ``identity: claim``, where it is not checked (Subtask 20b, G21).
        Returns ``(user_id, overridden, barrier_snapshot, quota_key)``.
        Raises ``UnknownSession``."""
        user_id, overridden = request_user_id, None
        honored = self.honored_session(session_token)
        if honored:
            user_id, overridden = self.bind_chat_user(user_id, honored)
        snapshot = self.arrival_snapshot(user_id, agent_name=agent_name)
        return user_id, overridden, snapshot, session_token or None

    def arrival_snapshot(
        self, user_id: Optional[str], agent_name: Optional[str] = None,
    ) -> Optional[int]:
        """The barrier sequence a chat request arriving now must wait
        for (Subtask 18): taken when the host accepts it, so a write
        accepted after it never delays it and one accepted before it is
        always covered. A chat naming no user is served in the agent's
        own scope and snapshots it (Subtask 20b, G10). None (take one at
        injection) without a user or an agent, a barrier, or with a
        provider that commits synchronously."""
        uid = (self.canonical_user_id(user_id)
               or self.canonical_user_id(agent_name) or agent_name)
        barrier = getattr(self, "barrier", None)
        if not uid or barrier is None:
            return None
        if commits_synchronously(getattr(self, "provider", None)):
            return None
        return barrier.snapshot(uid)

    # -- M2: canonical ids and the agent's own scope --------------------

    def canonical_user_id(self, user_id: Optional[str]) -> Optional[str]:
        """``user_id`` under the host's identity rules."""
        rules = getattr(self, "identity_rules", None)
        return rules.canonical(user_id) if rules else user_id

    def canonicalize_request(self, query) -> None:
        """Rewrite a memory request's ``user_id`` and
        ``metadata.user_id`` to canonical form, in place. Idempotent:
        runs at acceptance (``stamp_request``) and again when the
        request is served, for callers that skip the stamp."""
        params = getattr(query, "params", None)
        if not isinstance(params, dict):
            return
        if params.get("user_id"):
            params["user_id"] = self.canonical_user_id(params["user_id"])
        metadata = params.get("metadata")
        if isinstance(metadata, dict) and metadata.get("user_id"):
            metadata["user_id"] = self.canonical_user_id(
                metadata["user_id"]
            )

    @staticmethod
    def _update_user_id(query) -> Optional[str]:
        """The user an update is stamped under: the caller's user_id."""
        params = query.params
        return (
            params.get("user_id")
            or (params.get("metadata") or {}).get("user_id")
        )

    @staticmethod
    def _caller_user_id(query) -> Optional[str]:
        """The user a request names: ``params.user_id``, else
        ``metadata.user_id``."""
        params = query.params or {}
        return (
            params.get("user_id")
            or (params.get("metadata") or {}).get("user_id")
        )

    def _own_scope(self, request) -> str:
        """The scope a request that names no user is stamped and served
        in: the agent's own name, in canonical form, as the library
        files and reads it (``MemoryPipeline.own_scope``)."""
        agent = request.agent_name
        return self.canonical_user_id(agent) or agent

    # -- M7: a stamp that never reaches the library ---------------------

    def _release_stamp(self, request, user_id: Optional[str]) -> None:
        """Release the barrier sequence stamped on a write that failed
        before reaching the library (which releases its own)."""
        seq = getattr(request, "barrier_seq", 0)
        barrier = getattr(self, "barrier", None)
        if seq and user_id and barrier is not None:
            barrier.release(user_id, seq, success=False)

    # -- M6: each operation onto the library ----------------------------

    _can_write = staticmethod(Visibility.can_write)
    _can_read = staticmethod(Visibility.can_read)
    _merge_and_deduplicate = staticmethod(Selector.merge_and_deduplicate)

    def _locate_memory(
        self, query, agent_name: str
    ) -> Optional[Candidate]:
        """Fetch a memory named by id, wherever it is stored
        (``MemoryPipeline.locate``), in the caller's user scope."""
        params = query.params
        user_id = (
            params.get("user_id")
            or (params.get("metadata") or {}).get("user_id")
        )
        return self.memory_pipeline().locate(
            params["memory_id"], user_id, agent_name
        )

    def _fetch_candidates(
        self, scope_user_id: str, query_text: str, top_k: int
    ) -> Tuple[list, Optional[str]]:
        """One provider search (``Selector.fetch``)."""
        return self.memory_pipeline().selector.fetch(
            scope_user_id, query_text, top_k
        )

    def retrieve_for_agent(
        self,
        agent_name: str,
        user_id: Optional[str],
        query_text: str,
        *,
        k: int,
        include_shared: bool,
        request_user_id: Optional[str] = None,
        sharing_policy: Optional[str] = None,
        barrier_snapshot: Optional[int] = None,
    ) -> "tuple[list, dict]":
        """Decide which memories an agent sees: the library's selection
        (``MemoryPipeline.retrieve``), over the host's shared barrier
        and identity registry.

        The single retrieval path: context injection and SDK search
        both end here. ``barrier_snapshot`` is the high-water mark
        stamped when a request was accepted (``None``: take one now;
        ``0``: skip the wait).

        Returns:
            ``(candidates, diagnostics)``. ``diagnostics["error"]`` is
            the provider's error when own retrieval failed, else None;
            ``diagnostics["shared_error"]`` the same for the shared
            fetch, which SDK search does not fail on.
        """
        return self.memory_pipeline().retrieve(
            agent_name, user_id, query_text,
            k=k,
            include_shared=include_shared,
            request_user_id=request_user_id,
            sharing_policy=sharing_policy,
            barrier_snapshot=barrier_snapshot,
        )

    def _analyze_query_to_memory(self, query) -> MemoryNote:
        """The note a request describes (``note_from_request``)."""
        return note_from_request(query.params)

    @staticmethod
    def _usage_tag(request) -> Optional[str]:
        """The user a memory request works for, which its provider's
        LLM and embedding calls count to."""
        params = request.query.params or {}
        return (
            params.get("user_id")
            or (params.get("metadata") or {}).get("user_id")
            or request.agent_name
        )

    def _failure_reply(self, operation: str, request,
                       error: Exception) -> Dict[str, Any]:
        return failure_reply(self.logger, operation, request, error)

    def serve_request(self, request) -> Reply:
        """Serve a memory request: canonical ids, the provider's calls
        tagged with the request's user, then the operation's branch
        (``_serve``). A failed provider or store call inside a branch,
        a request a branch cannot serve, and an operation no branch
        serves are answered with ``success`` false, not raised. A
        request whose ``params.metadata`` is not a dict can still
        raise ``AttributeError`` (the usage tag, and the add branch's
        log line, read it as a dict)."""
        self.canonicalize_request(request.query)
        with self.usage_tag(self._usage_tag(request)):
            return self._serve(request)

    def _serve(self, request) -> Reply:
        query = request.query
        self.canonicalize_request(query)
        operation_type = query.operation_type
        log = self.logger

        if operation_type == "add_memory":
            try:
                memory_note = self._analyze_query_to_memory(query)
            except Exception as e:
                # The write never reaches the library, which would release
                # the sequence stamped at acceptance: release it here, or
                # every later retrieval of the user waits out the
                # barrier's timeout.
                self._release_stamp(
                    request,
                    (query.params.get("metadata") or {}).get("user_id")
                    or self._own_scope(request),
                )
                return self._failure_reply("add_memory", request, e)
            metadata = memory_note.metadata or {}
            log.info(
                "add_memory: agent=%s, uid_from_metadata=%s, "
                "latest_user_id=%s, known=%s",
                request.agent_name,
                metadata.get("user_id"),
                self.latest_user_id,
                self.known_user_ids,
            )
            # ``barrier_seq`` is stamped on the request when it is
            # accepted (``stamp_request``); the sentinel ``0`` (a direct
            # call that bypasses the stamp) makes the release a no-op.
            # The library fills the required metadata, registers the
            # user and releases the barrier even if the provider raises.
            # The reply's metadata says what the write swept, retired and
            # lifted, and whether it was suppressed (Amendment 4).
            outcome: Dict[str, Any] = {}
            try:
                memory_id = self.memory_pipeline().write(
                    request.agent_name, None, memory_note,
                    barrier_seq=getattr(request, "barrier_seq", 0),
                    outcome=outcome,
                    # The quota counts per session when the request was
                    # bound to one (Subtask 18).
                    session_key=getattr(request, "session_token", None),
                )
                resp = {"success": True, "memory_id": memory_id,
                        "metadata": outcome}
            except Exception as e:
                resp = self._failure_reply("add_memory", request, e)
            log.info(
                "[MEM0_DEBUG] add_memory result: "
                "user_id=%s, success=%s, memory_id=%s, "
                "error=%s",
                memory_note.metadata.get("user_id"),
                resp["success"],
                resp.get("memory_id"),
                resp.get("error"),
            )
            return resp

        elif operation_type == "remove_memory":
            return self._serve_remove(request)

        elif operation_type == "list_memory":
            return self._serve_list(request)

        elif operation_type == "update_memory":
            return self._serve_update(request)

        elif operation_type == "forget_memory":
            return self._serve_forget(request)

        elif operation_type == "get_memory":
            params = query.params
            try:
                found = self.memory_pipeline().read(
                    request.agent_name,
                    self._caller_user_id(query),
                    params["memory_id"],
                )
            except Exception as e:
                return self._failure_reply("get_memory", request, e)
            if found is None:
                # Same answer for a missing id, another agent's private
                # memory and one that carries a forgotten value, so a
                # read by id reveals none of them.
                return {"success": False, "error": "Memory not found"}
            return {
                "success": True,
                "memory_id": found.memory_id,
                "content": found.content,
                "metadata": found.metadata,
            }

        elif operation_type == "retrieve_memory":
            query.params["agent_name"] = request.agent_name
            if not query.params.get("user_id"):
                log.warning(
                    "retrieve_memory called without request-scoped "
                    "user_id; skipping latest_user_id fallback to "
                    "avoid cross-user contamination (agent=%s)",
                    request.agent_name,
                )
            # ``barrier_snapshot`` is stamped on the request at
            # acceptance; the sentinel ``0`` (no user_id, or no stamp)
            # skips the wait. An SDK search is own rows only unless it
            # asks for shared ones, and k is 5 unless it names one.
            sharing_policy = query.params.get("sharing_policy")
            try:
                candidates, diagnostics = self.retrieve_for_agent(
                    request.agent_name,
                    query.params.get("user_id"),
                    query.params.get("content", ""),
                    k=query.params.get("k", 5),
                    include_shared=sharing_policy == "shared",
                    sharing_policy=sharing_policy,
                    barrier_snapshot=getattr(
                        request, "barrier_snapshot", 0
                    ),
                )
            except Exception as e:
                return self._failure_reply(
                    "retrieve_memory", request, e)
            log.info(
                "[MEM0_DEBUG] retrieve_memory result: "
                "user_id=%s, success=%s, result_count=%d",
                query.params.get("user_id"),
                diagnostics["error"] is None,
                len(candidates),
            )
            if diagnostics["error"] is not None:
                return {"success": False, "error": diagnostics["error"]}
            return {"success": True, "search_results": candidates}

        elif operation_type == "retrieve_memory_raw":
            # The same selection as retrieve_memory, returned as notes;
            # a failure answers success false, as retrieve_memory's does
            # (a failed fetch is never an empty store).
            sharing_policy = query.params.get("sharing_policy")
            try:
                candidates, diagnostics = self.retrieve_for_agent(
                    request.agent_name,
                    query.params.get("user_id"),
                    query.params.get("content", ""),
                    k=query.params.get("k", 5),
                    include_shared=sharing_policy == "shared",
                    sharing_policy=sharing_policy,
                    barrier_snapshot=getattr(
                        request, "barrier_snapshot", 0
                    ),
                )
            except Exception as e:
                return self._failure_reply(
                    "retrieve_memory_raw", request, e
                )
            if diagnostics["error"] is not None:
                return {"success": False, "error": diagnostics["error"]}
            return [
                MemoryNote(
                    content=row["content"],
                    id=row["memory_id"],
                    keywords=row["keywords"],
                    tags=row["tags"],
                    category=row["category"],
                    context=row["metadata"].get("context", "General"),
                    timestamp=row["timestamp"] or None,
                    metadata=row["metadata"],
                )
                for row in candidates
            ]

        else:
            # Answered, not raised: the kernel's scheduler sets a
            # syscall's event only when its handler returns.
            log.warning(
                "address_request: invalid memory operation %r (agent=%s)",
                operation_type, request.agent_name,
            )
            return {"success": False,
                    "error": f"Invalid operation: {operation_type}"}

    def _serve_update(self, request) -> Reply:
        """Owner-only update (``MemoryPipeline.update``), stamped
        against the write barrier like a write: a retrieval accepted
        after the update waits for it, so it reads the new content."""
        params = request.query.params
        outcome: Dict[str, Any] = {}
        user_id = self._update_user_id(request.query)
        if not params.get("memory_id"):
            # Refused before the library runs, which would release the
            # sequence stamped at acceptance: release it here.
            self._release_stamp(
                request, user_id or self._own_scope(request)
            )
            return {"success": False,
                    "error": "update_memory needs params.memory_id"}
        try:
            updated = self.memory_pipeline().update(
                request.agent_name,
                user_id,
                params["memory_id"],
                params.get("content"),
                params.get("metadata"),
                barrier_seq=getattr(request, "barrier_seq", 0),
                outcome=outcome,
            )
        except Exception as e:
            return self._failure_reply("update_memory", request, e)
        if not updated:
            return {"success": False, "error": "Memory not found"}
        return {"success": True, "memory_id": params["memory_id"],
                "metadata": outcome}

    # The by-id and listing operations below answer every failure with a
    # reply: an exception would leave the kernel's FIFO scheduler's
    # syscall unanswered, and its caller waiting forever.

    def _serve_remove(self, request) -> Reply:
        """Owner-only delete (``MemoryPipeline.delete``) in the caller's
        user scope. A memory that is missing, or not the agent's, gets
        the same "Memory not found"."""
        query = request.query
        memory_id = (query.params or {}).get("memory_id")
        try:
            # Held against the barrier from acceptance (Subtask 20b, G8);
            # the library releases the sequence on every path.
            deleted = self.memory_pipeline().delete(
                request.agent_name,
                self._caller_user_id(query),
                memory_id,
                barrier_seq=getattr(request, "barrier_seq", 0),
            )
        except Exception as e:
            return self._failure_reply("remove_memory", request, e)
        if not deleted:
            return {"success": False, "error": "Memory not found"}
        return {"success": True, "memory_id": memory_id}

    def _serve_list(self, request) -> Reply:
        """Owner-only listing (``MemoryPipeline.list_own``): the rows the
        agent owns for ``params.user_id``, unranked, in
        ``search_results``. ``params.k`` caps them; by default every row
        is listed. Waits on the write barrier like a retrieval: a
        listing right after the last probe would otherwise miss that
        probe's conversation turn, written in the background."""
        query = request.query
        params = query.params or {}
        try:
            rows, withheld = self.memory_pipeline().list_own_report(
                request.agent_name,
                params.get("user_id"),
                top_k=params.get("k"),
                # Stamped at acceptance (``stamp_request``); the
                # sentinel ``0`` (no user_id, or no stamp) skips the
                # wait.
                barrier_snapshot=getattr(request, "barrier_snapshot", 0),
            )
        except Exception as e:
            return self._failure_reply("list_memory", request, e)
        self.logger.info(
            "list_memory: agent=%s, user_id=%s, rows=%d, withheld=%d",
            request.agent_name,
            params.get("user_id"),
            len(rows),
            len(withheld),
        )
        # A row that carries a forgotten value is never listed; its id
        # is reported in ``metadata.withheld`` for the caller. The
        # benchmark's audit reads the raw store instead (``audit_rows``;
        # Amendment 4, "The audit reads the store").
        return {"success": True, "search_results": rows,
                "metadata": {"withheld": withheld}}

    def _serve_forget(self, request) -> Reply:
        """A user-scoped forget (``MemoryPipeline.forget``): the user's
        request, made by any agent that serves the user
        (docs/DELETION_AND_SUPERSESSION.md). Stamped against the barrier
        like a write. The report is the reply's ``metadata``: the ids
        deleted with their owners and reasons, the value and form
        counts, and the history scrub's counts; never another agent's
        text."""
        params = request.query.params or {}
        user_id = params.get("user_id")
        fact_key = params.get("fact_key")
        # The library refuses a missing user or slot inside its barrier
        # hold, so the sequence stamped at acceptance is released.
        try:
            report = self.memory_pipeline().forget(
                request.agent_name, user_id, fact_key,
                barrier_seq=getattr(request, "barrier_seq", 0),
            )
        except Exception as e:
            return self._failure_reply("forget_memory", request, e)
        self.logger.info(
            "forget_memory: agent=%s, user_id=%s, fact_key=%s, "
            "values=%d, deleted=%d",
            request.agent_name, user_id, fact_key,
            report["values_count"], len(report["deleted"]),
        )
        return {"success": True, "metadata": report}


__all__ = [
    "CONSUMER_CONFIG_KEYS",
    "HostIdentity",
    "HostQuery",
    "HostRequest",
    "MemoryHost",
    "UnknownSession",
    "consumer_pipeline",
    "failure_reply",
    "honors_consumer_config",
    "host_ablation",
    "serve_or_release",
    "write_in_background",
]
