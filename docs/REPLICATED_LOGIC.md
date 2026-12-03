# Replicated-logic conditions: `replicated_mem0`, `replicated_inhouse`

Written before any agent code (NeurIPS Subtask 8), so the condition is
defined before any result exists.

## Purpose

The replicated-logic condition is the anti-strawman for kernel-managed
memory. Every agent runs the kernel's own memory code, in its own
process space, against the backend directly. If kernel-managed memory
beats it, the gain comes from where the logic runs, not from better
logic.

"The kernel's own code" is meant literally. The kernel's memory
pipeline is a library, `aios/memory/pipeline/`, that depends only on
the provider contract (`aios/memory/providers/base.py`) and the
`memory:` config. The kernel is a thin client of it, and so is each
replicated agent. An equivalence test proves the kernel path and a
direct library call give byte-identical memory blocks and identical
diagnostics for 20 seeded users. The LangGraph reproduction (Subtask 22)
uses the same library.

## The condition

- **Agents.** `ProfileAgent`, `TaskAgent` and `AssistantAgent` in
  Cerebrum `cerebrum/example/agents/replicated/`.
- **Pipeline instances.** Each agent builds its own
  `MemoryPipeline(provider, config)`, with its own provider client,
  write barrier and identity resolver.
- **Writes and retrieval.** The writers extract with the same LLM calls
  as the kernel conditions' writers and upsert through their pipeline,
  with the kernel writers' logic: search their own memories, update the
  memory of their type if found, create it otherwise. The assistant
  retrieves through its pipeline, prepends `build_block`'s output as a
  system message, exactly where the kernel injector puts it, and writes
  the conversation turn through its pipeline, as the kernel's extractor
  does. A benchmark v2 probe turn writes nothing (`store_conversation`
  false; BENCHMARK_V2.md, Amendment 3).
- **Inference.** The kernel serves the LLM calls (`llm_chat`) and
  nothing else. `memory.auto_inject` and `memory.auto_extract` are off,
  and the harness refuses to run otherwise (the Subtask 6 pre-flight).
- **Config.** Each agent loads the kernel's `memory:` settings from
  `/memory/config` (threshold, count cap, token budget, barrier
  settings, embedding), so in the clean condition every copy matches
  the kernel's settings by construction.
- **Backend.** `replicated_mem0` uses the kernel's `Mem0Provider`
  (scored search; since Subtask 9 the kernel's `infer` setting, read
  from `/memory/config` `backend_extraction`, with the pinned
  `memory.backend_llm`, so it extracts facts as the kernel's Mem0 does). `replicated_inhouse`
  uses the kernel's `ChromaInHouseProvider`. Each condition has its own
  store, separate from the kernel's, with its own Mem0 history file
  (`history.db` next to its `chroma` directory) and its own tombstones
  (`tombstones.sqlite`, Subtask 15).
- **Deletion and supersession** (Subtask 15,
  `docs/DELETION_AND_SUPERSESSION.md`). A v2 writer revokes through
  `MemoryPipeline.forget`, as the kernel's `forget_memory` does, and
  under the `writer_scoped` control through `list_own` and `delete`.
  A store's agents share its tombstones through the file, which every
  check reads, as the kernel's per-request pipelines share the
  kernel's; a variant's tuned pipeline keeps them. `supersession` is a
  pipeline setting, copied from `/memory/config` like the others.
- **Records.** Every trial records `locus` (`kernel`, `replicated`,
  `native`, or `none` for the no-memory baselines) and
  `pipeline_version`, a hash of the library's source, so a later
  heterogeneity condition shows as a version difference.

## The three inherent differences

Replicated logic differs from kernel-managed memory in three ways that
come with where the code runs, and in nothing else.

1. **No shared write barrier.** Each agent's barrier is local, so it
   orders only that agent's own writes. A read by one agent cannot wait
   for another agent's write that is accepted but not yet durable.
   Cross-agent read-after-write cannot be enforced from inside one
   agent. A test shows it: ProfileAgent writes, the assistant reads
   immediately, before the write is durable, and does not see it. The
   kernel, with one barrier shared by all agents, makes the same read
   wait and see the write.
2. **No shared identity resolution.** Each agent resolves `user_id`
   from its own request. There is no cross-agent registry of the users
   other agents have written for: each agent's resolver knows only its
   own writes.
3. **No single policy instance.** Each agent holds its own copy of the
   pipeline and its config. In the clean condition the copies are
   identical, the same source (`pipeline_version`) and the same
   settings. Heterogeneity (Subtask 10) and the faulty agent (Subtask
   18) are the conditions where they diverge.

## Guarantee fixes of Subtask 20b: library and kernel-only

`GUARANTEES.md` ("Triage") fixed some gaps in the library, which the
replicated agents run too, and some in the kernel only. The kernel-only
ones are part of what the locus comparison measures: a replicated
agent does not have them.

In the library (`aios/memory/pipeline/`, `aios/memory/providers/`), so
in both loci; `PIPELINE_VERSION` changes with them, the same in both:
- G1: a row without a string `owner_agent` is visible to nobody; a
  write is owned by its writer, whatever owner it names.
- G4, G5: a read, update or delete by id returns a row only if its
  stored `user_id` is the request's scope; every Mem0 collection name
  carries a digest of the raw user id.
- G8: `MemoryPipeline.delete` holds the barrier like a write. A
  replicated agent's barrier is its own (difference 1), so this orders
  only its own reads.
- G13: a forget that records a tombstone lists the partition again
  after it.
- G18: every tombstone lift is logged; a write lifts only after its
  sweep and supersession marks succeed, so a failed write lifts
  nothing.
- G20: a write whose `after_write` fails deletes its own rows and is
  refunded its quota slot; supersession marks are all or nothing.
- G10 (the library's half): a request that names no user is filed and
  read in the agent's own scope, its name in canonical form
  (`MemoryPipeline.own_scope`).

Kernel-only (`runtime/launch.py`, `aios/memory/manager.py`,
`aios/syscall/`, `aios/scheduler/`, the conversation extractor):
- G1: `/query` refuses an empty or blank agent name.
- G6: requests carrying a kernel session token are bound to the
  session's user (Subtask 18); every kernel cell of the grid runs in
  kernel sessions (`FULL_GRID.md`). A replicated agent has no session.
- G7, G21, G23: the kernel's own conversation turn is filed for the
  chat's bound user, counted in its kernel session's quota bucket, and
  logged as not stored when rejected or suppressed. The replicated
  assistant writes its turn itself.
- G8, G10: deletes, and requests that name no user, are stamped against
  the one barrier at acceptance.
- G9: `add_agentic_memory` is refused unless `memory.agentic_memory`.
- G12: `/core/refresh` is refused while memory is served.
- G17: the kernel's tombstones persist by default
  (`~/.aios_state/tombstones.sqlite`); a replicated store keeps its own
  file, `<store root>/tombstones.sqlite`, under the run's
  `.replicated_memory/<prefix>`, in the Cerebrum checkout (iCloud).
- G26, G27: each queued request is served once, in the order it was
  stamped (the conversation turn is written off the queue).

## Differences that are not memory logic

These are recorded so they are not mistaken for logic differences:

- **Conversation write timing.** The kernel writes the conversation on
  a background thread after the reply. The replicated assistant writes
  it synchronously after the reply. Both are excluded from latency.
- **Stamping.** The kernel stamps a write against its barrier when the
  syscall is accepted. A replicated agent acquires its own barrier when
  it calls `write`. With a local barrier, the two are the same moment.
- **Memory operations are in-process.** There are no HTTP or scheduler
  hops for memory, only for LLM calls.

## Expected result

On this benchmark, writers run sequentially, every request carries an
explicit `user_id`, and the copies are identical. So the design predicts
a **tie** with `kernel_shared` on the same backend, and a tie is the
correct result. Separation is predicted only under stress: concurrent
cross-agent writes, heterogeneous copies, a faulty agent. If replicated
beats kernel by more than noise (0.25 on a judge mean), that means the
kernel path does something the library does not, and it is investigated
before moving on.

## Block order (Decision 1)

The library ranks candidates by score for the threshold, the count cap
and the token budget. It then prints the block in a fixed type order:
profile, task context, conversation, then any other type, each in score
order. Before this, the kernel printed the block in score order (task
context first since Subtask 5). The v2 baseline was produced in storage
order, profile first. Because the block order changes, `kernel_shared`
is re-run under the library for the comparison.
