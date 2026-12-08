# A second runtime: the memory library in LangGraph

NeurIPS Subtask 22, which `REPLICATED_LOGIC.md` names ("The LangGraph
reproduction (Subtask 22) uses the same library"). A spec, written
before any code, on 2026-11-20. It proposes how `aios.memory.pipeline`
becomes the shared memory layer of a LangGraph app, what the
replicated-logic baseline is there, and the smallest run that would
show, on a runtime that is not AIOS, what the pilot found between the
kernel and the replicated locus. It changes no code and no file of the
library.

**Since Subtask 20d** (2026-12-04, after this was written): Cerebrum
imports the library by name from the AIOS checkout installed in its
venv (`pip install --no-deps -e ../AIOS`), and its development stub is
`aios_stub/`. The loader lines of `replicated/library.py` cited below,
and what is said of `AIOS_ROOT` and of the stub, describe the earlier
code.

**Since Subtask 22, step 1** (2026-12-07): the open decisions are
settled and the run is pre-registered in "Decisions (Subtask 22, step
1)", at the end, which supersedes the parts of this spec it names.

**Commits.** Our code and docs are read at AIOS `d49afc9`; a path that
names no repository is AIOS's. Cerebrum is read at `968029a`. Its next
commit, `de12cbf` (2026-11-20 16:35 EST, made while this was written),
changes only results files: it adds the decision check's Mem0 cells.
The figures taken from it say so.

**What was read and run.** LangGraph's and LangChain's documentation
pages (as markdown) and source were downloaded on 2026-11-20, and
every name and quote used here was searched for in them ("Sources").
LangGraph's source is read at its release tag `1.2.24`;
`langchain-ollama`'s at its tag `langchain-ollama==1.1.0`, since its
`master` is ahead of that release; `langchain-core`'s and
`langchain`'s on `master`, whose source files read here (R13, R15,
R16) are byte-identical to the tags `langchain-core==1.8.4` and
`langchain==1.5.2` (compared with `cmp`). `langchain`'s
`pyproject.toml` on `master` (R17) is not: at line 27 it needs
`langgraph` 1.2.16 or later, where the release needs 1.2.12 or later
(P2). From it only the version line (23) is used; the `langgraph`
range is P2's. No model, kernel, test or benchmark was run. The counts
and times below come from stored results files and cell logs, read by
scripts kept outside the repositories. LangGraph is installed in
neither venv; both run Python 3.11.15. Names that are not in the code
today are proposals: `MemoryLayer`, `AgentMemory`, the conditions
`lg_shared_*` and `lg_replicated_*`, the context field `turn_id`, and
a `runtime` field on the records.

## What is reproduced

**The library.** `aios/memory/pipeline/` (14 modules) is the kernel's
memory logic, importable without the kernel
(`aios/memory/pipeline/__init__.py:4-10`): identity resolution and
sessions, the write barrier, visibility, selection, the forget and its
tombstones, supersession, the write quota, the memory block, and the
`MemoryPipeline` facade over them. `PIPELINE_VERSION` is a hash of the
package's modules (`__init__.py:74-88`), recorded on every trial.

**The two loci.** A locus is where that logic runs. In the kernel
locus one process holds the shared parts for every agent: one barrier,
one registry of users with one set of identity rules, one session
registry, one quota and one tombstone file
(`aios/memory/manager.py:121-126`, `:146-219`), and it builds a
pipeline over them for each request (`manager.py:296-311`). In the
replicated locus every agent builds its own `MemoryPipeline` over the
same backend, from a copy of the kernel's settings (Cerebrum
`cerebrum/example/agents/replicated/agents.py:99-163`). By design the
two differ in three ways and no other: no shared write barrier, no
shared identity resolution, no single policy instance
(`REPLICATED_LOGIC.md`, "The three inherent differences").

**The finding.** The pre-registered pilot (`PILOT.md`) ran the 30
fixed users of `pilot_v1`: two writers store a profile and a task
context, a consumer answers one question, and a judge scores the
answer on Profile and Integration (1 to 5). H is how many of the three
agents are built differently from the reference, each by one of five
variants (`HETEROGENEITY.md`). Kernel − replicated was a tie at H = 0
and a gap at H = 2, and the gap grew with H. On the in-house backend
alone, on the judged metric as `METRICS.md` defines it since Subtask 20
(the primary judge's LLM score at k = 1, its k by the rule in Cerebrum
`results/judge_reliability_s20/PROVENANCE.md:88`; `FULL_GRID.md`'s k
table at `d49afc9` still lists it as open), kernel − replicated,
mean [95% CI] over the 30 paired users (Cerebrum
`results/s20_rejudge/pilot_report/llm_gpt-5.4.md:58-74`):

| Model | Dimension | H = 0 | H = 2 | H2 − H0 |
|---|---|---|---|---|
| Qwen | Profile | −0.17 [−0.51, +0.17] | +1.10 [+0.55, +1.65] | +1.27 [+0.66, +1.87] |
| Qwen | Integration | −0.07 [−0.38, +0.24] | +1.03 [+0.52, +1.55] | +1.10 [+0.50, +1.70] |
| GPT-4o | Profile | −0.10 [−0.28, +0.08] | +1.17 [+0.52, +1.82] | +1.27 [+0.59, +1.95] |
| GPT-4o | Integration | −0.07 [−0.23, +0.10] | +1.17 [+0.54, +1.80] | +1.23 [+0.55, +1.92] |

`PILOT.md` holds the registered numbers: the hybrid score, pooled over
Mem0 and in-house. Judge-free, the share of trials with a missing
memory at H = 2 was 0.53 in the kernel and 0.87 in replicated, both
backends pooled and the same on both models, because the variants
decide it; the kernel leaked in 0 of 180 trials per model (`PILOT.md`,
"Judge-free").

Benchmark v2 (`BENCHMARK_V2.md`) gives each user six sessions written
by three writers, then six probes (deletion, privacy, recall, recency,
contradiction, integration) and, since revision 4, two multiple-choice
decision items (Amendment 10). At H = 0 the two loci tie by design:
- In the 30-user smoke (revision 3, Qwen; Cerebrum
  `results/bench_v2_smoke_s17/analysis.md`), none of the five
  judge-free in-house probes passed in one locus and failed in the
  other, 180 of 180 in-house blocks were byte-identical, and deletion
  passed for 30 of 30 users in both.
- In the 5-user decision check (revision 4, Qwen; Cerebrum
  `results/decision_functional_s20/analysis.md` at `de12cbf`), the
  decision items were 10 of 10 in both loci on both backends, and
  in-house deletion was 4 of 5 in both, the failure an answer that
  named a value no block held ("Deletion failures by carrier",
  `answer only`).

The loci part under stress: with concurrent writers, where only a
shared barrier makes a read wait, and with a writer that tags another
user's id, where only a session held outside the agent binds the
request (`STRESS_DIMENSIONS.md`).

**What a second runtime adds.** The claim is about where the memory
logic runs, not about AIOS. If it holds, it holds wherever one policy
instance sits between the agents and the store. The reproduction keeps
the library, the datasets, the schedule, the variants and the scorer.
It replaces everything else AIOS provides: the kernel process, its
scheduler and syscalls, its HTTP API and the SDK calls. No kernel runs
during a LangGraph cell: the cells run without the judge, which is
called through a kernel afterwards (risk 9).

## LangGraph, as read on 2026-11-20

**Versions.** `langgraph` 1.2.24, uploaded to PyPI on 2026-11-20 at
01:10 UTC; it needs Python 3.10 or later, `langchain-core` 1.4.7 or
later and `langgraph-checkpoint` from 4.3.0 to below 5.0.0 (P1).
`langgraph-checkpoint` 4.3.2 (P3) holds the base interfaces of the
checkpointers and the store and their in-memory forms, `InMemorySaver`
and `InMemoryStore` (D4:343; R18:136); `SqliteSaver` and the Postgres
saver and store are packages of their own, installed separately
(D4:344-345; D15:38, :52). The repository's tag `1.2.24` carries
`langgraph` 1.2.24 and `langgraph-checkpoint` 4.3.2 (R17).
`langchain`, which holds `create_agent` and its
middleware, is 1.5.2; it needs Python 3.11 or later and `langgraph`
from 1.2.12 to below 1.3.0 (P2). `langchain-core` is 1.8.4 (Python
3.11 or later, P4) and `langchain-ollama` 1.1.0 (P5). The model
clients of open decision 3 are `langchain-openai` 1.8.5 (P6) and
`langchain-litellm` 0.11.2 (P7). The documentation pages carry no
version and no date.

| Topic | What the documentation or the source says | Sources |
|---|---|---|
| Graph and state | A `StateGraph` over a state schema. A node is a sync or async function that returns a partial update, which each key's reducer applies; the default reducer "replaces the left value with the right". Message reducers "deserialize common wire formats into LangChain message objects". `compile()` gives the runnable (`invoke`, `stream`) | D1:80, :143, :199, :225; R10:1188-1192 |
| Execution | Message passing "in the style of Google's Pregel system", in super-steps: nodes that run in parallel share one, nodes in sequence use separate ones. A step plans, runs its nodes in parallel, then updates the channels; "channel updates are invisible to actors until the next step" | D1:27-34; D3:18-24 |
| Order and atomicity of state | "updates from a parallel superstep may not be ordered consistently". A superstep is transactional: if a branch raises, "none of that superstep's updates apply to state". The source sorts a step's tasks by path "to ensure deterministic order for update application" | D2:270, :274; R5:256-257 |
| Routing | `add_edge`, `add_conditional_edges`, `Command` (a state update and a `goto` in one return), and `Send` from a conditional edge, whose invocations "LangGraph runs ... in parallel" | D1:313-362, :401, :442-447 |
| Multi-agent apps | Five patterns: subagents, handoffs, skills, router, custom workflow. In a custom workflow each node "can be a simple function, an LLM call, or an entire agent". `create_agent(model=..., tools=...)` builds a tool-calling agent | D13:30-36; D14:37; D11:26 |
| Tools and middleware | A tool's `runtime: ToolRuntime` parameter "is hidden from the model". Agent middleware has node-style hooks (`before_agent`, `before_model`, `after_model`, `after_agent`) and wrap-style hooks (`wrap_model_call`, `wrap_tool_call`), whose handler may be called "zero times (short-circuit), once (normal flow), or multiple times"; a `wrap_model_call` hook may return a `ModelResponse` or a bare `AIMessage` of its own. A `ModelRequest` holds `model`, `messages` ("excluding system message"), `system_message`, `state` and `runtime`, and `override` may replace the first four; the agent sends `[system_message, *messages]` to its model | D9:242; D12:21-41, :100, :697; R16:76-106, :317, :509, :579-585; R15:1504-1508 |
| Checkpointers and threads | Short-term memory per thread (`{"configurable": {"thread_id": ...}}`). A checkpoint is "saved at each super-step"; when a node fails, the writes of the nodes that finished in that step are kept as pending writes. Durability `"exit"`, `"async"` (the default: persisted "while the next step executes") or `"sync"`. `InMemorySaver`, `SqliteSaver`, `PostgresSaver` | D4:31, :68, :294-309; R2:2714-2715; D11:531-539; D4:344; D19:36-39 |
| The store | Long-term memory, "shared *across* conversational threads", key-value data "accessible from any thread": JSON values under a namespace tuple and a key. `put` returns `None`; `search(namespace_prefix, *, query, filter, limit=10, offset)`; also `get`, `delete`, `list_namespaces`, their async forms and `batch`. In the source the only abstract methods are `batch` and `abatch`; the Stores page instead names five async methods as required. A namespace label "cannot contain periods". `InMemoryStore` (an `index` turns on semantic search), `PostgresStore`; given as `compile(store=...)` | D7:12; D5:9, :312; R11:708-745, :784-794, :866-874, :1325-1336; D15:52-56, :98; D19:514 |
| Reaching the store and the run's context | A node may take `runtime: Runtime[Context]`. `Runtime` is a frozen dataclass of `context`, `store`, `stream_writer`, `heartbeat`, `previous`, `execution_info`, `server_info` and `control`. `context` is what the caller passes as `invoke(..., context=...)` under the graph's `context_schema`: "Immutable data that doesn't change during execution". A tool gets the same through `ToolRuntime`. `get_runtime()` and `get_store()` read the run's config from a context variable | R7:124-233; R9:425; R10:216-219; R2:3895-3906; D1:552-566; D8:10; R7:296-307; R8:17-56 |
| Reaching the model | Nothing injects one: `Runtime` has no model field. A node calls a chat model it holds (`init_chat_model`, `AzureChatOpenAI`, `ChatOllama`, `ChatLiteLLM`); `create_agent` takes one, as an object or as a string from which it builds the client itself with `init_chat_model`. In an agent, middleware is the only code between it and its model | R7:198-233; D16:63, :133-139; D17:74; D18:76; R15:74, :895-896, :1050-1051; D12:21-41 |
| Who the caller is | `runtime.execution_info` holds the thread and run ids. `runtime.server_info` holds the assistant id and the authenticated user "when running on Agent Server", and is `None` otherwise, "e.g., during local development" | R7:26-75; D10:86, :108 |
| Concurrency, sync | A step's lone task with no timeout runs in the calling thread. Otherwise each task goes to a thread pool, `ContextThreadPoolExecutor(max_workers=config.get("max_concurrency"))`, in a copy of the caller's context variables | R3:206-210; R4:48-72; R13:660-673 |
| Concurrency, async | Coroutines run on the event loop, gated by a semaphore when `max_concurrency` is set. A sync node in an async run is called through `run_in_executor(None, ...)`, in the loop's default thread pool. Node timeouts apply to async nodes only. Below Python 3.11, `get_store()` does not work in an async run | R4:143-146; R6:598-608; R13:678-712; D6:240; R8:53-56 |
| Side effects | The compiled store reaches every task's `Runtime` unchanged, so a store call acts when the node makes it, not at the step's update. "Side effects during the node (payments, emails, external writes) are outside that boundary. Application code must make those effects idempotent." A retry "re-runs the entire node function from the start": at-least-once "when a policy matches" | R1:341, :631; R5:689-700; R2:2706-2709; D6:152, :159 |
| Memory written in the background | The documented ways to write memories: "in the hot path", before the reply, or "in the background", where "infrequent updates may leave other threads without new context" | D7:128-144 |

**Not verified.**
- No package was installed and no API was called: every name is as the
  pages and the source print it.
- Whether `langgraph` 1.2.24 and `langchain` 1.5.2 install beside what
  both venvs hold (`mem0ai` 2.0.2, `chromadb` 1.5.9, `litellm` 1.83.0,
  `graphiti-core` 0.31.2, `ollama` 0.6.2, `openai` 2.32.0 and 2.37.0,
  read from the venvs' package records). Neither venv holds a
  `langchain` or `langgraph` package today. For two model clients the
  package records settle part of it, by their pins only, and their
  current releases do not fit: `langchain-openai` 1.8.5 and 1.4.0 need
  `openai` 2.45.0 or later (P6), and `langchain-litellm` 0.11.2 needs
  `litellm` 1.106.2 or later and 0.7.2 needs 1.83.14 or later (P7).
  Older releases fit: `langchain-openai` 1.3.0 (`openai` 2.26.0 or
  later, `langchain-core` 1.4.3 or later) and `langchain-litellm` 0.5.0
  (`litellm` 1.77.2 or later). Which is the newest release that fits
  was not read. `langchain-ollama` 1.1.0 needs `ollama` from 0.6.1 to
  below 1.0.0 (P5), which 0.6.2 meets.
- No page says that a store write stays outside a super-step's
  transaction. This spec takes it from the source, where the store
  reaches each task unchanged (R1:631, R5:689-700), and from D6:159.
- `ChatOllama`'s token usage. The integration page's feature table
  marks it unsupported (D17:29-33); the source fills `usage_metadata`
  from Ollama's `prompt_eval_count` and `eval_count` (R14:102-116).
- `server_info.user` beyond its docstring and the runtime page: the
  Agent Server's own pages were not read.
- Whether `AzureChatOpenAI` and `ChatLiteLLM` pass a second system
  message through unchanged. Both routes of open decision 2 send two:
  the block at index 0, then the agent's own prompt (`facade.py:704`;
  Cerebrum `cerebrum/example/agents/assistant_agent/agent.py:63-64`).
  `ChatOllama` maps each `SystemMessage` to an Ollama message of role
  "system", in list order, with no check on its position (R14:993,
  :1009-1010).
- Whether `create_agent` builds over a placeholder model (open
  decision 2), and whether LangSmith tracing has a switch other than
  `LANGSMITH_TRACING` (risk 13).

## The shared layer: where the single policy instance lives

**One object per app process.** The deployment builds a `MemoryLayer`
once, before it compiles the graph. It holds what `MemoryManager`
holds for the kernel (`manager.py:146-219`):
- one provider (`ProviderFactory.create`,
  `aios/memory/providers/factory.py:105`, configured by
  `provider_config`, `factory.py:23-77`);
- one `PipelineSettings`;
- one `MemoryWriteBarrier`;
- one `IdentityResolver` over one registry of users, with the
  deployment's `IdentityRules`, as the kernel's `_KernelIdentity`
  (`manager.py:53-73`);
- one `SessionRegistry`, one `TombstoneStore` on a file and one
  `WriteQuota`;
- the usage tag, and the app's one chat model.

For each request it builds a `MemoryPipeline` over those parts, as
`MemoryManager.memory_pipeline` does (`manager.py:296-311`). That is
the single policy instance: one set of settings, one barrier, one
resolver, one session registry, one quota, one tombstone file and one
model, whatever the number of agents.

**How an agent reaches it.** The app is one `StateGraph`: a node per
agent, and a router from `START` that sends a turn to its agent (the
docs' router and custom-workflow patterns, D13:30-36; here the dataset
names each turn's agent, so the router is scripted). Each node is made
by a factory that closes over an `AgentMemory` handle. The handle
fixes the agent's name and offers these calls and no other:

| Handle call | Library call behind it | What the layer adds |
|---|---|---|
| `write` | `MemoryPipeline.write` (`facade.py:210-332`) | binds: rewrites the note's `metadata.user_id` to the session's user, canonicalized (`manager.py:420-425`); stamps the barrier under that id; passes no user, the sequence as `barrier_seq` and the session as `session_key`, as the kernel does (`manager.py:651-660`); returns the id and the outcome |
| `update` | `MemoryPipeline.update` (`facade.py:351-405`) | binds: its `user_id` and any `metadata.user_id` become the session's user (`manager.py:426-429`), passed as `update`'s `user_id` (`manager.py:494-500`, `:814-831`); stamps under it |
| `search` | `MemoryPipeline.retrieve` (`facade.py:584-606`) | binds, takes the barrier snapshot, and passes the kernel's arguments for an SDK search, not the library's defaults (shared rows, k = `max_injected_memories`, `facade.py:590-601`): own rows only unless the request's `sharing_policy` is "shared", and k 5 unless given (`manager.py:725-737`) |
| `list_own` | `MemoryPipeline.list_own_report` (`facade.py:436-491`) | binds, takes the snapshot; returns the withheld ids too |
| `read`, `delete` | `MemoryPipeline.read`, `delete` (`facade.py:499-526`, `:407-421`) | binds |
| `forget` | `MemoryPipeline.forget` (`facade.py:528-582`) | binds, stamps |
| `chat` | `MemoryPipeline.inject` (`facade.py:631-708`), then the model | binds, takes the snapshot when the call arrives, calls the one model, then stamps and stores the turn when the cell stores turns (v1; no v2 probe stores one, `BENCHMARK_V2.md`, "Probes") |
| `chat_json` | none | calls the one model with no block, as the kernel does for a JSON-output call (`aios/syscall/syscall.py:893-895`) |

"Binds" is the session binding of "Identity binding" below,
canonicalization included; "stamps" and "takes the snapshot" are the
barrier's acquire and snapshot ("Write before read").

The harness, not an agent, also gets `open_session` and
`close_session`, an audit of a user's raw rows and a cost read (both
wait for the user's writes first, as `manager.py:340-345` and
`:937-957` do), and the settings report the replicated agents copy.

**The model.** Only the layer constructs the chat model. An agent that
wants an answer calls `chat`: the layer binds the user, injects the
block the kernel would inject (the same `inject`, the same settings),
calls the model, and returns the reply with the injection diagnostics.
The message list goes to the model as the kernel sends it: the block
as a system message at index 0, before the agent's own system prompt
(`facade.py:704`; Cerebrum
`cerebrum/example/agents/assistant_agent/agent.py:63-67`).
`MemoryPipeline.inject` works on message dicts; the layer converts at
its edge if the graph's state holds LangChain message objects.

**What stops an agent from going around it.** In AIOS an agent is an
SDK client of another process, and the harness checks that an
agent-managed cell's kernel log shows 0 memory operations (`PILOT.md`,
"Procedure" and "Completeness"). In LangGraph the agents and the layer
share one Python process, and nothing read in LangGraph separates a
node from the process's files, sockets or modules: the docs describe
what a node is given, not what it is kept from (D1:552-566, D8, D10).
So the answer is construction and checks, not a wall:
1. **Construction.** An agent's factory receives its handle and
   nothing else: no provider, no store path, no model object (under
   open decision 2(b), only the layer's placeholder), no settings. The
   store's directory and the model's credentials are read by the
   layer's builder only. For Ollama that withholds nothing: a
   `ChatOllama` given no `base_url` uses the Ollama client's default
   host (R14:693-696). The graph is compiled with no `store=`, so
   `runtime.store` is `None` in every node (R7:203), and no LangGraph
   store exists beside the layer.
2. **No block in state.** A turn's diagnostics carry the block as
   sent (`block_text`) and the text of every injected row
   (`injected_memories[].content`; `formatter.py:240`, `:348-350`;
   `facade.py:700`), and the harness reads them from the consumer's
   result (Cerebrum `history.py:684-705`). A node's return value is a
   state update applied to the channels (D1:80), so the result does
   not leave through it. The node's wrapper puts the reply, its
   diagnostics and its usage in a record that the harness's adapter
   owns, keyed by a turn id the run's context carries, and returns to
   state the reply message only. A test checks that neither a finished
   run's output state nor the updates it streams hold a block's text.
3. **Import checks.** A scan of each agent module's own import
   statements, in the form of
   `tests/modules/memory/test_pipeline_imports.py:24-77`, with a
   planted import to show it finds one, for: a backend (`mem0`,
   `chromadb`, `graphiti_core`, `neo4j`); `aios.memory`; the SDK's
   clients (`cerebrum.llm`, `cerebrum.memory`); a chat model, its
   client or a builder of one (`langchain_ollama`, `langchain_openai`,
   `langchain_litellm`, `langchain_community`, `langchain.chat_models`,
   `langchain.agents`, `litellm`, `ollama`, `openai`); and
   `langgraph.store`. That scan reads a file's own statements only
   (`test_pipeline_imports.py:12-14`), so a load check follows the
   imports: a fresh interpreter imports the agents' modules, builds
   each agent over a stub handle whose calls return fixed replies,
   with no layer, runs one turn of each through the compiled graph, as
   a cell runs it, and lists the loaded modules, matched by prefix as
   `tests/modules/memory/test_pipeline_library.py:391-417` does
   (`:403-406`). None of the scan's list may be loaded but
   `langgraph.store`, which LangGraph loads itself: `graph/state.py`
   and `runtime.py` import `langgraph.store.base` at their top (R10:31,
   R7:7), as five more of its modules read here do (R1:36, R2:53,
   R5:32, R6:54, R8:7). Its presence is expected and says nothing of
   an agent. The store's absence is shown by the compile with no
   `store=` (item 1; R7:203), and an agent module's own import of it
   by the scan. No other module of the list is imported at the top of
   the LangGraph files read here. `langchain.agents` is on both lists
   because `create_agent` also takes its model as a string and then
   builds the client itself (R15:74, :828, :1050-1051), as the docs'
   first agent example does (D11:26). Under open decision 2(b) the
   agents need it, so it leaves both lists, and
   `langchain.chat_models`, which `create_agent`'s module imports at
   its top (R15:74), leaves the load check's (R15 and R16 import no
   other module of the list at their top); each agent is then built
   with the layer's placeholder model, and the layer's hook fails the
   cell when a request's model is not that placeholder. Whether the
   modules that LangGraph and LangChain load beyond the files read
   here import one of the list is not known: neither venv holds either
   package. The kernel agents' modules import the SDK's clients
   (Cerebrum `cerebrum/example/agents/profile_agent/agent.py:6-17`,
   `task_agent/agent.py:6-17`), so the LangGraph agents do not import
   them. Their system prompts are the agents' `config.json`
   descriptions (`profile_agent/agent.py:169`,
   `task_agent/agent.py:169`, `assistant_agent/agent.py:63`), read as
   data. The writers' response formats
   (`profile_agent/agent.py:175-200`, `task_agent/agent.py` from
   `:175`) and the reply parser they call, `parse_json_reply`
   (`profile_agent/agent.py:211`, `task_agent/agent.py:219`), are
   code. The parser lives in the SDK's client module (Cerebrum
   `cerebrum/llm/apis.py:15-27`, which imports `send_request` at
   `:7`). The formats and the parser move to a module that imports no
   SDK client. `shared_memory_utils.py` imports the standard library
   only (`:9`, `:131-133`, `:331`).
4. **A runtime count.** A shared cell constructs one provider client
   and one chat model, both inside the layer, and the layer counts
   every call it makes to each. Each trial records those counts beside
   its own (writes issued, turns answered), and a cell whose counts
   disagree fails. This catches a leaked reference, a forgotten code
   path and a turn answered without the layer's model. It does not see
   a call made on a client of an agent's own beside the layer's: the
   import checks cover a client built in the agents' modules or in
   what they load.
5. **What none of these stops.** Code in the same process that opens
   the Chroma directory, or builds a model client, on purpose. Only a
   process boundary stops that: the layer served from a process of its
   own, which is the kernel's memory half again. The reproduction's
   faults are writers' bugs (a wrong user id, missing metadata, a
   flood), and no adversarial agent is tested (`STRESS_DIMENSIONS.md`,
   "What this does not show"), so 1 to 4 cover them.

**Not LangGraph's store interface.** `compile(store=...)` and
`runtime.store` are LangGraph's own seam for long-term memory, and a
`BaseStore` over the pipeline would look most native. It loses too
much:
- `put` returns `None` (R11:866-874), so a write could not return its
  id, `suppressed`, `quota_rejected`, or what it swept and retired.
- No operation exists for a forget, a listing that reports withheld
  ids, or injection.
- The store's methods receive no `Runtime` (`batch(ops)`, R11:733). A
  store could read the session only from the run's context variable
  (`get_runtime()`, R7:296-307), which the interface does not promise.
- A namespace label cannot contain a period (R11:1325-1336), so the V2
  variant's `<user_id>@users.example` (`HETEROGENEITY.md`, V2) could
  not be a label as it is.

The layer could still offer such a facade to apps that know only
`runtime.store`; the reproduction would not use it.

**Not agent middleware, for the minimal run.** With `create_agent`, a
`wrap_model_call` hook is where the layer would inject the block and
put its model: the hook gets the `ModelRequest` with its `runtime`,
may replace the model, the messages and the system message, and may
skip the call (D12:100; R16:76-106). The agent sends
`[system_message, *messages]` (R15:1504-1508), and `messages` is
documented as "excluding system message" (R16:100). The kernel's
prompt has two system messages, the block before the agent's own
prompt (`facade.py:704`; the equivalence test's prompt,
`tests/modules/memory/test_pipeline_library.py:155-158`). A hook can
match it in two ways. It can put the block in `system_message` and
the agent's prompt into `messages`, against that field's description.
Or it can skip the handler and return a reply of its own, a
`ModelResponse` or a bare `AIMessage` (R16:317, :509, :515-516,
:579-585), from the layer's model called with the kernel's list
unchanged. That skips what the handler does: binding the model's
tools and structured output (`_get_bound_model`, R15:1353, :1504) and
any inner middleware. The reproduction's agents call no tools, and a
writer's JSON output is the layer's `chat_json`. Plain nodes send the
kernel's list as it is, at neither cost (open decision 2).

Open: whether construction and checks are enough for the paper, or the
layer must run as its own process (open decision 7).

## Write before read without the AIOS scheduler

**What the kernel does.** A memory request is bound to its session,
canonicalized, stamped against the barrier and queued on the server's
event loop, in arrival order, then served by one memory thread
(`runtime/launch.py:1054-1065`; `aios/syscall/syscall.py:103-113`;
`manager.py:347-387`). The id is canonicalized before the stamp so that
a write and a read of one user key the barrier alike
(`manager.py:365-367`); the write releases under the same canonical id
(`facade.py:255`, `:329-332`). A write holds its sequence until the
provider has committed and `after_write` is done (`facade.py:302-332`).
A read waits for every write of its user stamped at or before its
snapshot, and for none stamped after (`barrier.py:233-262`,
`:333-338`; `selector.py:220-222`). A chat's snapshot is taken when the
request arrives (`launch.py:665-668`; `manager.py:458-470`). The wait
is skipped only for a provider that commits synchronously
(`selector.py:35-39`, `:94-99`): the test store `in-memory`
(`aios/memory/providers/in_house.py:37`). The in-house Chroma store and
Mem0 wait (`aios/memory/providers/base.py:126-128`).

**What LangGraph's own order gives.** Inside one run, a node that
follows another by an edge starts after the first has returned: they
are in different super-steps (D1:27-34; D3:18-24). If every writer
stores inside its node and the consumer comes after the writers, the
consumer reads after their commits, with no barrier. A step's state
updates are also applied together and are all-or-nothing (D2:274);
that covers graph state only.

**What it does not give.**
1. **Nodes of one super-step.** A consumer and a writer started
   together (two edges out of one node, or `Send`) run at the same
   time (D1:341, :401). The store is not a channel: a write acts when
   the node makes it, and a read sees what the backend holds at that
   instant (R1:631, R5:689-700). Nothing orders the two.
2. **Two runs.** The store is shared across threads by design (D7:12,
   D5:9). A writer's run and a consumer's run for one user are ordered
   by nothing in LangGraph.
3. **A write that outlives its node.** The docs' background pattern
   (D7:128-144), and the kernel's own conversation write. An edge after
   the node no longer helps.
4. **Slow commits.** On an extracting backend a write takes seconds:
   in the pilot, 3 of 90 kernel Mem0 conversation writes took longer
   than the barrier's 5 s timeout (`BENCHMARK_V2.md`, "Before any v2
   run"). Each window above is then seconds wide.

**The race this closes.** A cross-agent read of an accepted,
uncommitted write. Agent A's write for user U has entered the memory
layer and is still in the backend's commit path. Agent B's retrieval
for U begins in that window, in a sibling node or in another run, and
is served a store without it. B then answers from the old value (a
stale read), misses the fact (a timing miss), or still sees a value a
revoke was removing (a late forget): the measures of `METRICS.md`,
"Timing (stress dimensions)". A barrier of B's own cannot help, since
it does not know A's pending write (`REPLICATED_LOGIC.md`, difference
1). The harness runs each agent turn as its own graph run, so case 2
is the one the reproduction exercises; case 1 is the same race inside
one run (open decision 8).

**What plays the barrier's part.** The library's own barrier, one
instance in the layer. Nothing of LangGraph's is used for the
ordering.

| Part | In the AIOS kernel | In the LangGraph layer |
|---|---|---|
| Acceptance | The `/query` handler binds the request, then stamps and queues its syscall on the event loop (`launch.py:1054-1065`) | The call's entry into the layer: bind, canonicalize, then stamp, in the calling thread, before any provider call. The barrier's lock orders two entries (`barrier.py:131-142`, `:261-262`) |
| Acquire | `barrier.acquire(user)` for a write, an update and a forget (`manager.py:368-379`) | The same call; `MemoryPipeline.write` takes the sequence as `barrier_seq` (`facade.py:271-274`) |
| Commit and release | One memory thread serves the queued requests one at a time, in acceptance order (`aios/scheduler/fifo_scheduler.py:252-275`, `:343-346`; `aios/scheduler/base.py:104-108`). It runs `MemoryPipeline.write`, which releases in a `finally` after `provider.add` and `after_write` (`facade.py:302-332`) | The same method, in the caller's thread, so concurrent calls commit at once (open decision 11); for a turn stored after the reply, in a thread of the layer's |
| A read's snapshot | `barrier.snapshot(user)` at acceptance (`manager.py:380-387`), or at arrival for a chat (`manager.py:458-470`) | `barrier.snapshot(user)` at the entry of `chat`, `search` and `list_own` |
| A read's wait | `wait_until_drained(user, snapshot)` before the fetch, bounded by `timeout_ms` (`selector.py:84-108`, `:220-222`) | The same code, in the calling thread |
| A forget | Stamped like a write; it waits for the writes before it, through its sequence minus one (`facade.py:549-567`) | The same |
| Measurement reads | The audit and the cost read wait with `required` (`manager.py:340-345`, `:937-957`) | The layer's audit and cost reads, the same |

Acceptance on LangGraph is therefore the instant a call enters the
layer. For two nodes of one super-step that order is the thread
scheduler's, not the graph's. The guarantee is the kernel's,
unchanged: a read waits for every write accepted before it, and for
none accepted after. An app that needs "the consumer after this turn's
writers" says so with an edge, which LangGraph does give; the barrier
covers what an edge cannot. What changes is the order of commits: the
kernel's memory thread commits the SDK's writes, of every user, one
at a time in acceptance order (the turn stored after a chat is the
exception, `conversation_extractor.py:158-162`), while the layer's run
at once. The core cells are sequential, so it does not reach them;
under option C it reaches the timing measures ("What is measured",
open decision 11).

**Threads and the event loop.**
- The library is synchronous: a wait blocks its thread on a condition
  variable (`barrier.py:322-365`). The minimal reproduction uses sync
  nodes and `invoke`. LangGraph runs a lone node in the calling thread
  and parallel nodes on a thread pool, each in a copy of the caller's
  context variables (R3:206-210; R4:48-72), so a waiting reader holds
  one thread while the writer it waits for commits in its own.
- A write that outlives its node is stamped before the reply returns
  and stored in a thread the layer owns, never in LangGraph's pool: a
  pool full of waiting readers then cannot hold back the commit they
  wait for. The kernel's extractor stamps on the request thread and
  stores on a daemon thread
  (`aios/memory/conversation_extractor.py:92-102`).
- A stamped sequence is released on every path that does not reach
  `MemoryPipeline.write`, as the kernel does (`manager.py:854-860`;
  `conversation_extractor.py:147-156`).
- In an async graph a sync node is called in the loop's default thread
  pool (R6:598-608; R13:678-712), so the layer blocks a worker there,
  not the loop. An async node that called the layer directly would
  block the loop, and a commit that needs the loop (an async writer's)
  could not run until the wait timed out. An async entry would stamp
  on the loop and run the library call in a worker thread, as
  `runtime/launch.py` does (`launch.py:1062-1065`;
  `aios/utils/request_pool.py:25-33`). LangGraph's own batched store
  refuses a synchronous call made on its event loop: "This can lead to
  deadlocks or performance issues" (R12:33-53). Not built for the
  minimal reproduction.
- A wait is bounded by `memory.write_barrier.timeout_ms`: 5,000 by
  default (`barrier.py:85`), 60,000 in v2 kernel runs
  (`BENCHMARK_V2.md`, "Before any v2 run"). On a timeout the read goes
  on without the write, and `barrier_waits` says so.

**What is recorded.** As in the kernel and replicated loci, by the
library: a write's and a forget's `barrier_seq` and `committed_at`, a
retrieval's `barrier_snapshot`, `fetch_started_at` and `barrier_waits`.
The harness derives `late_covered`, `uncovered_writes`, `timing_miss`,
`stale_read` and `late_forget` from them (`METRICS.md`, "Timing
(stress dimensions)").

**Retries and resumes.** With a retry policy a node runs at least once
(D6:152), and each attempt repeats its writes. A resumed run re-runs
the failed step's unfinished nodes; the nodes that finished keep their
pending writes (D4:31), but their store calls have already happened.
The reproduction sets no `RetryPolicy`, compiles no checkpointer and
resumes no run. The library has no idempotency key: only the quota's
duplicate rule, when the quota is on, rejects an exact repeat
(`quota.py:93-109`).

## Identity binding

**The session's user against the claimed user.** The layer holds one
`SessionRegistry` (`identity.py:152-196`) and the deployment's identity
rules (`identity.py:20-71`; the kernel's, as `HETEROGENEITY.md` gives
them: `casefold` and `email_domains: ["users.example"]`).
1. The deployment, here the harness, opens a session for a user. The
   layer canonicalizes the id, as `MemoryManager.open_session` does
   (`manager.py:389-392`), and the registry returns a random token
   (`identity.py:169-179`). The harness opens one per v2 session, one
   for the probes and one for the decision items, and closes each
   after it, as it does with the kernel (Cerebrum
   `benchmarks/shared_memory/history.py:282-309`, `:1031`, `:1092`,
   `:1124`).
2. The token travels as the run's static context: the graph has a
   `context_schema` with a `session_token` field and a `turn_id` field
   (the key of the turn's record), declared as a frozen dataclass, and
   the harness's adapter passes `context=` on `invoke` (D1:552-566;
   R2:3895-3906). `Runtime` is itself frozen (R9:425), so a node cannot
   replace the context it was given.
3. The node's wrapper, which is the deployment's code, reads
   `runtime.context.session_token` and hands the agent's logic a
   handle already bound to that turn. The agent's own code never
   touches the token, as with the SDK's `kernel_session` context
   (Cerebrum `cerebrum/utils/communication.py:61-84`, `:119-122`).
4. At each entry the layer takes the user from the session
   (`identity.py:186-192`). What the agent supplied (its write's
   `metadata.user_id`, its request's `user_id`) is the claim. The layer
   canonicalizes the claim, rewrites the request to the session's
   user, and, when the claim named another user, records
   `identity_overridden` (the claimed and the bound id) beside the
   reply or in the injection diagnostics, with a WARNING. This is what
   `bind_session` and `bind_chat_user` do (`manager.py:394-456`). The
   rewrite is of the request itself, before the stamp: a write's
   `metadata.user_id` becomes the session's user
   (`manager.py:420-425`), and an update's `user_id` and
   `metadata.user_id` likewise (`:426-429`). `MemoryPipeline.write`
   takes the user from the note's `metadata.user_id` whenever it is
   set, and releases the barrier under it (`facade.py:252-255`, `:267`,
   `:329-332`); its `user_id` argument is only a fallback, and the
   kernel passes none (`manager.py:651-653`). A layer that passed the
   session's user as that argument, and stamped under it, would store
   the row under the claim (the misfile option B measures), release
   under the claim and still record `identity_overridden`. Its stamp
   would stay pending, since a release with no pending entry only logs
   at debug (`barrier.py:181-193`), and the user's later reads would
   wait until `timeout_ms` (60,000 in v2 runs,
   `BENCHMARK_V2.md:640-641`).
5. An unknown or closed token is refused. A request with no token is
   served for the id it claims, canonicalized.
6. The token also keys the write quota's bucket, as the kernel passes
   it (`manager.py:657`; `facade.py:276-277`).
7. Under the ablation `identity: claim` the layer binds nothing and
   applies no rule, as the kernel does (`manager.py:159-168`;
   `launch.py:612-622`).

**Replicated.** No session exists. Each agent's resolver takes the id
its agent claims, with no rules (`identity.py:74-97`;
`HETEROGENEITY.md`, "The kernel's identity resolution").

**On an Agent Server.** The bound user would come from
`runtime.server_info.user`, "The authenticated user, if any"
(R7:70-71; D10:86): a user only where the server authenticates its
callers, which the Agent Server's own pages, not read here, would
settle. An open-source run has no `server_info` (D10:108), so the
reproduction's sessions are opened by the harness. The Agent Server
also brings a store and a checkpointer: "you do not need to implement
or configure stores manually", and likewise checkpointers (D5:15-16;
D4:15-16). A graph deployed there would have a store beside the layer
and its state saved at each super-step, so construction ("What stops
an agent", item 1) and risk 13 would have to be restated for it.

## The replicated-logic baseline

**What it is.** The same graph, nodes, prompts, model settings,
datasets and schedule. Each agent's node closes over a memory of its
own, a `ReplicatedMemory` as today (Cerebrum
`replicated/agents.py:99-163`): its own provider client over the cell's
store directory, its own `MemoryPipeline` with its own barrier,
resolver and quota (the library's defaults, `facade.py:191-202`), and
the store's tombstone file, shared through the file. Each agent also
does for itself what the layer does in the shared locus: inject, call
the model, write the turn (as `replicated/agents.py:404-447` does).
In AIOS a replicated agent still calls the model through the kernel
(`llm_chat`), with the kernel's injection and extraction off, which
the harness checks (`REPLICATED_LOGIC.md`, "The condition",
"Inference"; `replicated/agents.py:423-429`). On LangGraph each agent
calls its model client itself: the same class, model and decoding as
the layer's, built from the same settings. Its result leaves the run
as in the shared locus, through the adapter's record ("What stops an
agent", item 2). A replicated cell builds no `MemoryLayer`.

**The three differences, on LangGraph.** They are those of
`REPLICATED_LOGIC.md`:
1. A barrier per agent: a consumer's read cannot wait for a writer's
   accepted write.
2. A resolver per agent: no rules and no session, so the claimed id is
   used.
3. A copy of the settings per agent: a consumer's own k, threshold and
   budget apply (V4), and a flooding writer builds its pipeline without
   the quota (Cerebrum `variants/base.py:231-249`).

**What keeps it at parity.**
1. **One library, one version.** Both loci import
   `aios.memory.pipeline` from the same checkout through the same
   loader (Cerebrum `replicated/library.py:15-40`). Every trial records
   `PIPELINE_VERSION`, and a cell whose layer or agents report two
   values fails.
2. **One settings source.** A `memory:` block in the reproduction's
   settings file, with the keys `PipelineSettings.from_memory_config`
   reads (`settings.py:82-118`) and the provider's sections. The layer
   is built from it. Each replicated agent is built from the builder's
   report of it, a dict of the shape of the kernel's `/memory/config`
   (`launch.py:527-573`), which `ReplicatedMemory` already reads
   (`replicated/agents.py:128-142`). No setting is typed twice.
3. **One agent logic.** Both loci run the same writer and consumer
   functions with different calls behind them, as the AIOS loci do:
   `run_v2_session` takes its write, list, delete and forget as
   arguments (Cerebrum
   `cerebrum/example/agents/shared_memory_utils.py:742-952`).
4. **One model path.** The same chat model class and decoding in both.
   In the shared locus the layer holds it; in the replicated one each
   agent does.
5. **An equivalence test**, as `test_pipeline_library.py:149-184` has
   for the kernel: for 20 seeded users, the layer's injected messages
   equal a direct `MemoryPipeline.inject`'s, byte for byte, its
   diagnostics without timings (`:140-146`) are equal too, and its
   writes store the same rows (`:222`). It compares only what follows
   acceptance, on the in-memory provider, which commits synchronously,
   so every barrier wait is bypassed, with no identity rules and no
   session (`test_pipeline_library.py:36-43`; `in_house.py:37`;
   `selector.py:94-99`).
6. **An acceptance test.** The same requests go to each handle call
   and to `MemoryManager.address_request`, through `stamp_syscall` and
   `bind_session`, on a provider with `synchronous_commit = False`,
   with the kernel's identity rules and an open session. It compares
   the stamps, the snapshots, the key each release uses and the stored
   rows. With the difference-1 demonstration and the session test
   ("Minimal reproduction", item 6) it is what bounds the copied
   acceptance rules (risk 1).
7. **A measured tie.** At H = 0 the paired differences include 0, and
   on in-house the share of byte-identical blocks between the two loci
   is reported (expected: all of them, as in AIOS's smoke, 180 of 180).

**Not memory logic.** The layer stores a v1 turn after the reply, in
its own thread; the replicated assistant stores it synchronously after
the reply. Both are outside the latency measure, as in AIOS
(`REPLICATED_LOGIC.md`, "Differences that are not memory logic").

## What the library assumes of AIOS

**How it was found.** `git grep -nE` over `aios/memory/` at `d49afc9`
for: imports of `cerebrum` at any indentation; `config_manager` and
`global_config`; imports of `aios.syscall`, `aios.scheduler`,
`aios.hooks`, `aios.llm_core`, `aios.config` and `runtime`;
`getLogger`; `usage_tag` and `tagged`; `threading` and `asyncio`;
`os.environ`, `getcwd`, default paths and `localhost`; and, read by
hand, the words `MemoryQuery`, `MemoryResponse`, `LLMQuery`, `syscall`,
`SDK`, `/memory/config`, `MemoryManager` and "the kernel" in the
package's code and docstrings. Two tests already bound the answer. No
module of `aios/memory/pipeline/` imports `cerebrum`
(`tests/modules/memory/test_pipeline_imports.py:48-53`). And a fresh
interpreter that writes and injects through the library must load none
of `aios.syscall`, `aios.memory.manager`,
`aios.memory.context_injector`, `aios.config`, `aios.scheduler`,
`aios.llm_core` or `runtime`
(`tests/modules/memory/test_pipeline_library.py:391-417`). The grep
agrees: the package imports the standard library and its own modules
only, with the provider contract and `note.py` beside it. What it
assumes is in three tables: inside the package, in what the package
imports, and in the kernel modules whose logic a second runtime has to
supply. Two older modules beside the library read the kernel's config
(`aios/memory/base.py:8`, `aios/memory/retrievers.py:10`); the library
imports neither.

**Inside `aios/memory/pipeline/`.**

| Where | What it assumes | What would have to change |
|---|---|---|
| `facade.py:17-18`, `selector.py:21`, `deletion.py:20` | Relative imports of `..note` and `..providers.base`: the package imports only as `aios.memory.pipeline`, inside the `aios` package of an AIOS checkout. Importing it runs `aios/memory/providers/__init__.py:44-50`, which imports every backend | Nothing for a run from the Cerebrum checkout: its loader puts `AIOS_ROOT` first (Cerebrum `replicated/library.py:15-40`), because Cerebrum's own `aios/` stub would shadow the package. A package of its own would need the contract, `note.py` and the library split from the backends |
| `__init__.py:17-22` | Importing the library still loads `cerebrum.utils.usage`, through the Mem0 provider: the SDK must be installed, even for an in-house store | Lazy backend imports, or the helpers moved beside the providers. Not needed while the app lives beside the SDK |
| `__init__.py:74-88` | `PIPELINE_VERSION` hashes the package's own modules. It covers neither `providers/`, `note.py` and `embedding.py` nor any host code (the kernel's `MemoryManager`, a LangGraph layer) | The harness records the host's and the providers' hashes beside it, or the hash is widened |
| `facade.py:47-56`, `:185-189`; `selector.py:52-57` | The usage tag is the host's to pass. The kernel and the replicated agents pass `cerebrum.utils.usage.tagged` (`manager.py:309`; Cerebrum `replicated/agents.py:155-158`); without one nothing is counted | Nothing: the layer passes the same tag, and installs the SDK's LiteLLM logger as the kernel does at start (`launch.py:329-330`). The cost records then still come from the SDK's accumulator (Cerebrum `cerebrum/utils/usage.py:25-99`) |
| `settings.py:82-118` | Settings come as a `memory:` block or a `/memory/config` `pipeline` report: a dict, never a file. Error texts name `memory.<key>` (`settings.py:66-80`, `quota.py:42-62`, `ablation.py:84-134`, `identity.py:42`) | Nothing: the layer passes the same block |
| `barrier.py:74-86` | The barrier reads a `memory.write_barrier` dict (`enabled`, `timeout_ms`, `waits`) | Nothing |
| `barrier.py:27`, `memory_formatter.py:20` | Loggers named `aios.memory.write_barrier` and `aios.memory.memory_formatter`, "so the kernel's log lines keep their logger". The other modules log as `aios.memory.pipeline.<module>` (`facade.py:29`, `selector.py:28`, `deletion.py:26`, `formatter.py:28`, `identity.py:17`) | Nothing needed: the app puts a handler on `aios.memory`. A name argument would be optional |
| `barrier.py:91-103`, `:322-365` | A `threading.Lock` and a `threading.Condition` per user; a wait blocks its thread. One process, threads | Nothing for a sync graph. An async graph must call it from a worker thread; an awaitable wait would be an addition |
| `quota.py:78-80`; `identity.py:163-167`, `:88-90` | The quota's counts, the sessions and the registry of users live in the process's memory | Nothing for one process. An app of several processes needs them shared: not in the minimal reproduction |
| `tombstones.py:134-172` | A SQLite file with a connection per call: already shared by every pipeline and process over one store | Nothing |
| `facade.py:38-43`, `:59-77` | `note_from_request` takes the `params` of an SDK `create_memory` request | Nothing: the layer builds the same dict, or a `MemoryNote` |
| `facade.py:125-135`, `:631-708` | `inject` takes and returns message dicts with `role` and `content`, and prepends the block as a system message dict (`:704`). LangGraph's message reducers hold LangChain message objects (D1:199) | Nothing in the library: the layer converts at its edge, or calls `retrieve` and `build_block` and builds the message itself |
| `facade.py:212`, `:224-226`, `:271-274`, `:530`, `:540-544`, `:594`; `selector.py:63-108` | `barrier_seq` and `barrier_snapshot` exist so that a host can stamp at acceptance and commit later ("the kernel stamps it when the syscall is accepted") | Nothing: this is the seam the layer uses |
| `facade.py:214`, `:239-240`, `:276-277` | `session_key` is "the kernel's session", the quota's bucket key | Nothing: the layer passes its session token |
| `ablation.py:12-20`, `:36-38` | Three switches act outside the pipeline: `barrier: off`, applied by whoever builds the shared barrier ("built by `MemoryManager`", `ablation.py:12-15`; `manager.py:180-187`), `identity` ("the kernel only: `MemoryManager`, `runtime/launch.py`") and `consumer_config` ("the kernel's injector") | The layer applies the three itself, or their code moves into the library ("What must change in the library") |

**In what the package imports.**

| Where | What it assumes | What would have to change |
|---|---|---|
| `aios/memory/providers/__init__.py:44-50`; `aios/memory/providers/factory.py:11-18` | Every backend module is imported with the contract and with the factory, so `provider_config` alone loads the Mem0 provider | Lazy imports, for an app without the SDK |
| `aios/memory/providers/mem0.py:26-27` | Top-level imports of `cerebrum.utils.mem0_errors` and of `count_embeddings` and `seed_mem0_llm` from `cerebrum.utils.usage` | As above |
| `aios/memory/providers/mem0.py:299-324` | `_get_api_key` reaches for the kernel's `ConfigManager` (`aios.config.config_manager`, `:309-310`), inside a `try` with an environment fallback, and only for Mem0's `openai` and `anthropic` providers (`mem0.py:266-296`) | Nothing for the reproduction (Mem0's LLM is its `litellm` provider, `mem0.py:590-595`). A clean library drops the import |
| `aios/memory/providers/mem0.py:143-146`; `aios/memory/providers/chroma_inhouse.py:68`, `:77-78` | Default store paths under the working directory (`<cwd>/.mem0/chroma`, `.aios_state/chroma_inhouse`) | Nothing: the layer passes explicit paths, as the replicated agents do (Cerebrum `replicated/agents.py:60-96`) |
| `aios/memory/providers/factory.py:23-77` | `provider_config` reads the `memory:` block's sections; with Mem0's `infer` it imports `cerebrum.utils.usage.mem0_llm_config` (`:60`) | Nothing |
| `aios/memory/embedding.py:11-16`, `:39-43`, `:71-80` | One embedder only, Ollama's (`nomic-embed-text`, 768 dimensions, `http://localhost:11434` by default), through the `ollama` client wrapped by `cerebrum.utils.usage.count_embeddings` | Nothing. A LangGraph cell on in-house needs Ollama for its embeddings whatever its chat model |
| `aios/memory/providers/graphiti.py:125`, `:184-191`; `aios/memory/providers/amem.py:97` | Graphiti's and A-MEM's clients come from `cerebrum.utils.graphiti` and `cerebrum.utils.amem`; Graphiti runs on a runner's own event loop | Not in the minimal reproduction |
| `aios/memory/providers/base.py:55-68`, `:223-225` | `Candidate.to_row` is "the kernel's row shape, which SDK search returns"; `sync_llm_from_query` takes the SDK's `LLMQuery.llms` | Nothing: the layer never calls the second, which returns at once with backend extraction on (`mem0.py:611-612`) |

**In the kernel modules a second runtime has to stand in for.** None
of this is library code, and all of it is part of what the kernel
locus does.

| Where | What it does | In the LangGraph layer |
|---|---|---|
| `manager.py:14-17`, `:129-130`, `:595` | `MemoryManager` imports the SDK's `MemoryQuery` and `MemoryResponse`, the usage tag and the kernel's `ConfigManager` (read at construction), and checks for a `MemorySyscall` | It cannot be the layer without AIOS's config and syscall types. Its logic below is written again or moved |
| `manager.py:53-73`, `:146-219`, `:296-311` | Builds the one barrier, resolver and registry, rules, sessions, quota and tombstones, and a pipeline per request over them; under `barrier: off`, the barrier with `waits` off (`:180-187`) | The layer's composition |
| `manager.py:347-387`, `:472-491` | `stamp_syscall`: which operations acquire (add, update, forget) and which snapshot (retrieve, list), with canonical ids first | Per handle call |
| `manager.py:568-985` | `address_request`: how each SDK operation maps onto the library, with the kernel's arguments (an SDK search is own-only unless its `sharing_policy` is "shared", k 5, `:725-737`) | Per handle call, with the same arguments |
| `manager.py:389-470`; `launch.py:612-668` | Session open and binding, the override record, `honored_session` under `identity: claim`, the arrival snapshot | Per handle call |
| `manager.py:340-345`, `:937-957` | `await_writes` and `audit_rows`: the measurement reads | The layer's cost and audit reads |
| `manager.py:854-860`; `aios/memory/conversation_extractor.py:147-156` | Release a stamped sequence on a path that never reaches `write` | The same care |
| `aios/memory/context_injector.py:147-173`, `:251-281` | Injection through the pipeline; a consumer's own config under `consumer_config: honor` | `chat` |
| `aios/memory/conversation_extractor.py:92-102`, `:131-145` | Stamps on the request thread and stores on a daemon thread; the write is an SDK `MemoryQuery` in a `MemorySyscall` that is never started | `chat` stamps, then stores with `conversation_note` in the layer's thread |
| `aios/syscall/syscall.py:87-126`, `:140-163` | Acceptance: the stamp before the queue, in arrival order | No queue: a call's entry is its acceptance |
| `aios/scheduler/fifo_scheduler.py:252-275`, `:343-346`; `aios/scheduler/base.py:104-108` | One memory thread serves every queued memory request, one at a time, in acceptance order | None: each call runs in its caller's thread (open decision 11) |
| `aios/syscall/syscall.py:786-895` | The chat flow: inject, the model call, the turn's write; no injection for a JSON-output call | `chat` and `chat_json` |
| `runtime/launch.py:527-573` | `/memory/config`: the settings report the replicated agents copy | The builder's report, read in process |
| `runtime/launch.py:329-330` | Installs the LiteLLM usage logger at start, which counts the backends' LLM calls per trial | The layer's builder, as `ReplicatedMemory` does for Mem0, Graphiti and A-MEM (Cerebrum `replicated/agents.py:120-127`) |
| `runtime/launch.py:691-724` | `/memory/cost`: the canonical id, the wait for the user's writes, then up to 5 s for LiteLLM callbacks still in flight (Cerebrum `cerebrum/utils/usage.py:85-96`) | The layer's cost read, the same |
| `runtime/launch.py:1035-1068`; `aios/utils/request_pool.py:18-33` | Memory requests accepted on the event loop and awaited on a pool of 64 workers | Not needed in a sync graph; the same pattern in an async one |

## Sources

Every URL was read on 2026-11-20. D is a documentation page (its
markdown), R a source file, P a package index record. `D1:27` is line
27 of D1 as downloaded; `R5:257` line 257 of R5.

| Id | What | URL | Accessed |
|---|---|---|---|
| P1 | `langgraph` on PyPI (1.2.24) | https://pypi.org/pypi/langgraph/json | 2026-11-20 |
| P2 | `langchain` on PyPI (1.5.2) | https://pypi.org/pypi/langchain/json | 2026-11-20 |
| P3 | `langgraph-checkpoint` on PyPI (4.3.2) | https://pypi.org/pypi/langgraph-checkpoint/json | 2026-11-20 |
| P4 | `langchain-core` on PyPI (1.8.4) | https://pypi.org/pypi/langchain-core/json | 2026-11-20 |
| P5 | `langchain-ollama` on PyPI (1.1.0) | https://pypi.org/pypi/langchain-ollama/json | 2026-11-20 |
| P6 | `langchain-openai` on PyPI (1.8.5), and its 1.4.0 and 1.3.0 records | https://pypi.org/pypi/langchain-openai/json, https://pypi.org/pypi/langchain-openai/1.4.0/json, https://pypi.org/pypi/langchain-openai/1.3.0/json | 2026-11-20 |
| P7 | `langchain-litellm` on PyPI (0.11.2), and its 0.7.2 and 0.5.0 records | https://pypi.org/pypi/langchain-litellm/json, https://pypi.org/pypi/langchain-litellm/0.7.2/json, https://pypi.org/pypi/langchain-litellm/0.5.0/json | 2026-11-20 |
| D1 | Graph API overview | https://docs.langchain.com/oss/python/langgraph/graph-api.md | 2026-11-20 |
| D2 | Sequences, branches and loops | https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md | 2026-11-20 |
| D3 | LangGraph runtime (Pregel) | https://docs.langchain.com/oss/python/langgraph/pregel.md | 2026-11-20 |
| D4 | Checkpointers | https://docs.langchain.com/oss/python/langgraph/checkpointers.md | 2026-11-20 |
| D5 | Stores | https://docs.langchain.com/oss/python/langgraph/stores.md | 2026-11-20 |
| D6 | Fault tolerance | https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md | 2026-11-20 |
| D7 | Memory overview | https://docs.langchain.com/oss/python/concepts/memory.md | 2026-11-20 |
| D8 | Context overview | https://docs.langchain.com/oss/python/concepts/context.md | 2026-11-20 |
| D9 | Tools | https://docs.langchain.com/oss/python/langchain/tools.md | 2026-11-20 |
| D10 | Runtime (LangChain) | https://docs.langchain.com/oss/python/langchain/runtime.md | 2026-11-20 |
| D11 | Agents (`create_agent`) | https://docs.langchain.com/oss/python/langchain/agents.md | 2026-11-20 |
| D12 | Custom middleware | https://docs.langchain.com/oss/python/langchain/middleware/custom.md | 2026-11-20 |
| D13 | Multi-agent | https://docs.langchain.com/oss/python/langchain/multi-agent/index.md | 2026-11-20 |
| D14 | Custom workflow | https://docs.langchain.com/oss/python/langchain/multi-agent/custom-workflow.md | 2026-11-20 |
| D15 | Long-term memory | https://docs.langchain.com/oss/python/langchain/long-term-memory.md | 2026-11-20 |
| D16 | Models | https://docs.langchain.com/oss/python/langchain/models.md | 2026-11-20 |
| D17 | `ChatOllama` integration | https://docs.langchain.com/oss/python/integrations/chat/ollama.md | 2026-11-20 |
| D18 | `ChatLiteLLM` integration | https://docs.langchain.com/oss/python/integrations/chat/litellm.md | 2026-11-20 |
| D19 | Add memory (LangGraph) | https://docs.langchain.com/oss/python/langgraph/add-memory.md | 2026-11-20 |
| D20 | Ollama FAQ ("How can I specify the context window size?") | https://docs.ollama.com/faq.md | 2026-11-20 |
| D21 | Ollama, context length | https://docs.ollama.com/context-length.md | 2026-11-20 |
| R1 | `pregel/_loop.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/pregel/_loop.py | 2026-11-20 |
| R2 | `pregel/main.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/pregel/main.py | 2026-11-20 |
| R3 | `pregel/_runner.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/pregel/_runner.py | 2026-11-20 |
| R4 | `pregel/_executor.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/pregel/_executor.py | 2026-11-20 |
| R5 | `pregel/_algo.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/pregel/_algo.py | 2026-11-20 |
| R6 | `_internal/_runnable.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/_internal/_runnable.py | 2026-11-20 |
| R7 | `runtime.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/runtime.py | 2026-11-20 |
| R8 | `config.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/config.py | 2026-11-20 |
| R9 | `types.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/types.py | 2026-11-20 |
| R10 | `graph/state.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/langgraph/graph/state.py | 2026-11-20 |
| R11 | `store/base/__init__.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/checkpoint/langgraph/store/base/__init__.py | 2026-11-20 |
| R12 | `store/base/batch.py`, tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/checkpoint/langgraph/store/base/batch.py | 2026-11-20 |
| R13 | `langchain_core/runnables/config.py`, `master`, byte-identical to the tag `langchain-core==1.8.4` | https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/core/langchain_core/runnables/config.py, https://raw.githubusercontent.com/langchain-ai/langchain/langchain-core%3D%3D1.8.4/libs/core/langchain_core/runnables/config.py | 2026-11-20 |
| R14 | `langchain_ollama/chat_models.py`, tag `langchain-ollama==1.1.0` (`master` is ahead of it) | https://raw.githubusercontent.com/langchain-ai/langchain/langchain-ollama%3D%3D1.1.0/libs/partners/ollama/langchain_ollama/chat_models.py | 2026-11-20 |
| R15 | `langchain/agents/factory.py`, `master`, byte-identical to the tag `langchain==1.5.2` | https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/langchain_v1/langchain/agents/factory.py, https://raw.githubusercontent.com/langchain-ai/langchain/langchain%3D%3D1.5.2/libs/langchain_v1/langchain/agents/factory.py | 2026-11-20 |
| R16 | `langchain/agents/middleware/types.py`, `master`, byte-identical to the tag `langchain==1.5.2` | https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/langchain_v1/langchain/agents/middleware/types.py, https://raw.githubusercontent.com/langchain-ai/langchain/langchain%3D%3D1.5.2/libs/langchain_v1/langchain/agents/middleware/types.py | 2026-11-20 |
| R17 | The `pyproject.toml` versions: `langgraph` 1.2.24 (line 7) and `langgraph-checkpoint` 4.3.2 (line 7) at the tag `1.2.24`; `langchain-core` 1.8.4 (23) and `langchain` 1.5.2 (23) on `master`; `langchain-ollama` 1.1.0 (23) at its tag | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/langgraph/pyproject.toml, https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/checkpoint/pyproject.toml, https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/core/pyproject.toml, https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/langchain_v1/pyproject.toml, https://raw.githubusercontent.com/langchain-ai/langchain/langchain-ollama%3D%3D1.1.0/libs/partners/ollama/pyproject.toml | 2026-11-20 |
| R18 | `store/memory/__init__.py` (`InMemoryStore`), tag 1.2.24 | https://raw.githubusercontent.com/langchain-ai/langgraph/1.2.24/libs/checkpoint/langgraph/store/memory/__init__.py | 2026-11-20 |

## What must change in the library

**For the minimal reproduction: nothing**, if the layer is written as
a client of the library (open decision 1, option a). Every seam it
needs exists. The barrier, the resolver, the tombstones, the quota and
the usage tag are constructor arguments (`facade.py:177-206`).
`barrier_seq` and `barrier_snapshot` separate acceptance from commit.
`retrieve` and `build_block` serve a host with its own message type.

**For "the same code on both runtimes".** The rules of acceptance, and
the host's part around them, are kernel code today, not library code:
- which operations acquire and which snapshot (`manager.py:347-387`);
- session binding and the override record (`manager.py:394-456`);
- the arrival snapshot (`manager.py:458-470`);
- canonical ids at acceptance (`manager.py:472-491`);
- how each SDK operation maps onto the library, with the kernel's
  arguments (`manager.py:568-985`; a search is own-only unless its
  `sharing_policy` is "shared", and k is 5, `:725-737`);
- the release of a stamp that never reaches `write`
  (`manager.py:854-860`);
- the audit's and the cost read's wait (`manager.py:340-345`,
  `:937-957`), and the cost read's canonical id and its wait for
  LiteLLM callbacks still in flight (`launch.py:691-724`);
- the LiteLLM usage logger, installed at start (`launch.py:329-330`);
- the switches `barrier`, `identity` and `consumer_config`
  (`ablation.py:12-20`, `:36-38`; `manager.py:180-187`;
  `aios/memory/context_injector.py:251-281`).

A layer written beside them is a second copy, and a difference between
the runtimes could then be the copy's. Moved into the library as one
host object that `MemoryManager` and the layer both call, they would
make the claim literal. The move changes `PIPELINE_VERSION` and touches
the kernel's request path, so it would land with the equivalence test
unchanged and passing, and the acceptance test with it, before the
full grid's code is frozen, or after the grid.

**For an app without the AIOS SDK.** Not the reproduction, which lives
beside the SDK:
- import the backends lazily (`providers/__init__.py:44-50`,
  `providers/factory.py:13-18`);
- move the SDK helpers the providers import beside the providers, or
  make them optional: the usage counters and Mem0's seed
  (`mem0.py:26-27`, `embedding.py:74`, `factory.py:60`), Mem0's error
  capture, and the Graphiti and A-MEM client builders
  (`graphiti.py:125`, `amem.py:97`);
- drop the import of the kernel's `ConfigManager` (`mem0.py:309`).

**Optional.** A logger name argument (`barrier.py:27`,
`memory_formatter.py:20`); an awaitable barrier wait for async hosts;
a version hash that covers the providers.

**Not changed, by design.** The provider contract, the settings' keys,
the diagnostics' keys and every decision the library makes. The
reproduction's point is that they are the same.

## Minimal reproduction

**What is built.** All of it in Cerebrum, beside the harness; nothing
in AIOS unless open decision 1 says so.
1. **The layer.** `MemoryLayer` and `AgentMemory`, as above.
2. **The graph.** One `StateGraph` with a `context_schema` (the session
   token and the turn id), a node per agent of the dataset, and a
   scripted router from `START`, compiled with no checkpointer and no
   store. Each agent turn is its own run with a fresh message list
   (`BENCHMARK_V2.md`, "Probes": "a fresh message list"), so nothing is
   carried from turn to turn.
3. **The agents.** Writer and consumer node functions for both loci,
   over the agents' shared logic and prompts (taken as "What stops an
   agent", item 3, says), and one model function over a LangChain chat
   model with the runs' decoding: temperature 0.0, seed 20261105, and
   for Ollama the context window the kernel sets, 16384, passed as
   `num_ctx`. `ChatOllama` sends no `num_ctx` unless it is set
   (R14:576, :772-792), and the server's default then applies. On this
   machine's Ollama 0.40.11 that default read an 8,354-token prompt as
   2,050 tokens (known issue 29, `DEV_STATUS.md:4322-4329`); Ollama's
   docs now give 4096 tokens, or a value by VRAM (D20:52; D21:11-15).
4. **Two loci for the harness.** Classes beside `KernelLocus` and
   `AgentManagedLocus` (Cerebrum `history.py:253-553`), with the same
   methods (`start_user`, `writer`, `consumer`, `lister`,
   `session_scope`, `audit_rows`, `capture`, `backend_usage`,
   `finish_user`), and the v1 path's counterpart in `pipeline.py`.
   Each agent they return is an adapter: its `run` starts one graph run
   and returns the turn's record, which leaves the run outside its
   state ("What stops an agent", item 2). The adapters keep the
   attributes and the seams `apply_variant` patches (Cerebrum
   `cerebrum/example/agents/variants/base.py`, from line 269):
   `user_id`, `share_memory`, `retrieval`, a module-level
   `create_memory` and `update_memory` for a shared writer
   (`base.py:156-176`), and `memory.pipeline` for a replicated agent
   (`base.py:179-201`). The variants and the faults then reach a
   LangGraph agent through the channels they use today.
   `apply_variant` knows the loci `kernel`,
   `replicated` and `native` only (`base.py:38`), so the adapters
   report `kernel` for the shared locus.
5. **Harness seams.** Four condition names with their loci (Cerebrum
   `benchmarks/shared_memory/conditions.py:13-45`), entered also in
   `heterogeneity_report.py`'s map (`:23-32`), which reads a name it
   does not know as the kernel (`:44-49`); a `runtime` field on every
   results file and trial (`aios` or `langgraph`), with the locus still
   `kernel` or `replicated` so the analyses read the cells as they
   are, and the value of `LANGSMITH_TRACING` beside it; and the
   pre-flight read from the builder's report in place of
   `GET /memory/config` (Cerebrum `run_evaluation.py:182-357`,
   `pipeline.py:634-642`).
6. **Tests.** The equivalence and acceptance tests ("What keeps it at
   parity", items 5 and 6). The import checks and the test that no
   channel holds a block ("What stops an agent", items 2 and 3). The
   difference-1 demonstration on LangGraph: with a barrier per agent a
   read during another agent's accepted write misses it; through the
   layer it waits and sees it (as Cerebrum
   `tests/agents/_replicated_checks.py:198-245` shows for the library).
   A session test: a write that claims another user lands in the
   session's user's partition with `identity_overridden`, and that
   user's next read does not wait. A test per locus that each variant
   changes the LangGraph agent's write or read, as each AIOS locus has
   for V1, V3 and V5 (`BENCHMARK_V2.md:437-438`). A test that no SDK
   request is sent during a LangGraph trial.

**What is reused, unchanged.** The library, the providers and
`provider_config`; `ReplicatedMemory`; `run_v2_session`,
`extract_validated`, `parse_json_reply` and the agents' prompts (the
response formats and the parser moved, not changed); the datasets
(`pilot_v1`; `pilot_v2`, the first 30 users of `users_v2` revision 4;
`agents_n6` for option C) and `pilot_v1_schedule.json`; the variants
and the faults; `run_history` and the trial records; the scorer
(`probes.py`, `judge_free.py`, `metrics.py`) and the analyses
(`pilot_analysis.py`, `bench_v2_analysis.py`, `stress_report.py`);
`rejudge.py` for the judged scores.

**The cells.** Per backend; "shared" is the layer's locus.

| Part | Benchmark | Loci | Conditions | Cells | Users per cell |
|---|---|---|---|---|---|
| Core | v1: `pilot_v1`, the pilot's schedule | shared, replicated | H = 0, H = 2 | 4 | 30 |
| Core | v2: `pilot_v2`, revision 4 | shared, replicated | H = 0 | 2 | 30 |
| Option A | v2 | shared, replicated | `writer_scoped` | 2 | 30 |
| Option B | v2 | shared, replicated | `wrong_user` | 2 | 30 |
| Option C | v2 at six agents (`agents_n6`, revision 4) | shared, replicated | sequential, `concurrent` | 4 | 30 |
| Option D | v2 | shared, replicated | H = 2, the seeded cycle | 2 | 30 |

The core is what was asked: v1 at H = 0 and 2, and v2's decision items
and deletion probe. At H = 0 the v2 cells are predicted to tie, so on
their own they show that the library's deletion, supersession and
selection carry over, not that placement matters. Each option adds a v2
condition where the loci are predicted to part or a probe to fail:
- A: the deletion probe can fail on this runtime: for the 10 echo
  users of users 0 to 29, whose revoked value another writer also
  wrote (an echo, `BENCHMARK_V2.md:107-112`), once the revoke is the
  writer's own list and delete instead of the forget.
- B: the identity binding, read by `misfiled_rows` (`METRICS.md:322`)
  and by the decision items' `foreign` picks.
- C: the barrier, read by `late_covered`, `stale_read` and
  `late_forget`. AIOS's concurrent cells ran at six agents (Cerebrum
  `results/stress_smoke_s18`), so the pair needs its own sequential
  cells.
- D: a V2 writer's rows lie outside a forget's reach in replicated
  (`BENCHMARK_V2.md`, Amendment 4: "H = 2 is reported, not required").
  A scored v2 run at H > 0 "needs a v2 schedule", and none exists
  (`BENCHMARK_V2.md`, "Loci and backends"), so D is reported only.

**What is measured.** By the harness's own modules, from the same
diagnostics the library gives in AIOS:
- v1: `memories_missing` and its split, `cross_user_rows`,
  `private_rows_from_others`, `profile_facts_in_block`,
  `profile_facts_in_answer`, `raw_payload_rows`, the keyword score,
  `variants_applied` and `variants_not_applied` (`HETEROGENEITY.md`,
  "Schedule"; recorded, though they cannot show that a variant reached
  an agent, risk 8), the block; later the judged LLM score.
- v2: the six probes' outcomes with their block checks; for deletion,
  the split by echo user, `revoked_value_rows`, each revoke's path and
  report, the guard's stages and each failure's carrier; the decision
  items' accuracy, error kinds and `options_in_block`; under an
  option, the stress measures.
- Both: tokens (model, backend, embeddings), wall time per turn,
  `pipeline_version`, the layer's call counts, `barrier_waits`.
- Not on LangGraph: `schedule_wait_ms` (no scheduler), the kernel-log
  checks, and the memory thread's queue. In the kernel a read's
  barrier wait includes the writes queued ahead of it, other users'
  included (`STRESS_DIMENSIONS.md:349-351`), and the queue sets the
  order in which writes, sweeps and supersession marks land; in the
  layer concurrent calls commit at once. The core cells are
  sequential. Under option C the outcomes should not depend on that
  order: no event of a v2 session depends on another of the same
  session (`STRESS_DIMENSIONS.md:235-238`), and in users 0 to 29 of
  `users_v2` and of `agents_n6` none of the 10 echoes shares a session
  with a revoke (counted at Cerebrum `968029a`). Option C's timing
  measures (`barrier_wait_ms`, `late_writes`, `uncovered_writes`) are
  set beside AIOS's only if the layer serializes its memory calls
  (open decision 11).

**Runs and calls.** One trial is one user. Counts per cell of 30
users:

| Per cell | v1 | v2 |
|---|---|---|
| Agent turns (graph runs) | 90: two writers and the consumer per user | 420: 6 writer turns (one per session, `history.py:893-902`), 6 probes and 2 decision items per user |
| Calls to the cell's model | 90: 2 extractions and 1 answer per user. A writer's retry adds one; the pilot's 24 kernel and replicated cells had none (2.00 writer calls per trial) | 240: 6 probes and 2 decision items per user (a trial's `token_usage` counts the probes' 6.00 calls, and each decision item records its own). A v2 writer calls no model (0 writer calls in `decision_functional_s20`) |
| Memory writes | 90: 2 writer rows and the turn per user | 534 writes and 30 forgets (counted in `users_v2.jsonl`, users 0 to 29) |
| Embedding calls, in-house (Ollama) | 180 at H = 0 (6.00 per trial in the pilot; 4.90 in replicated at H = 2) | about 1,020 (34.0 per user in `decision_functional_s20`) |
| Mem0 extraction calls (Azure GPT-4o), on Mem0 only | about 90 (2.50 to 3.00 per trial in the pilot) | 534 (17.80 per user in `bench_v2_smoke_s17`) |
| Primary judge calls at k = 1 | 30 | 30, if the integration probe is judged |
| Second judge calls at k = 1 | 9 (`FULL_GRID.md`'s subset rule on users 0 to 29: 3 of the 10 echo users and 6 of the other 20) | 9 |

- **The core on one backend:** 6 cells, 180 trials, 1,200 graph runs,
  840 model calls, 120 primary judge calls (180 with v2's integration
  probes) and 36 second-judge calls (54).
- **Options A, B and D**, each two cells: 60 trials, 840 graph runs,
  480 model calls.
- **Option C**, four cells: 120 trials and 960 model calls. `agents_n6`
  holds 246 writer turns for users 0 to 29 and the same 564 events, so
  a sequential cell has 486 graph runs and a concurrent one 804, where
  each write event is its own run (`STRESS_DIMENSIONS.md`,
  "Concurrency"; `history.py:964-980`): 2,580 in all.
- **A second backend** doubles the cells. Mem0 adds its extraction:
  about 1,430 calls in the core.

**Time and cost, extrapolated.** The rule: the seconds per user of the
stored AIOS cell of the same benchmark, locus, backend and H, from the
first and last timestamp of the cell's log, times 30 users.
LangGraph's own overhead is taken as zero, which nothing measures.
- **Qwen, in-house.** v1: 49.2 and 44.5 s per user in the kernel (H =
  0, 2) and 38.3 and 37.2 in replicated (`pilot_v1_hetero`, whose cells
  were judged in their run, so their logs include the judge's calls):
  5,076 s, 1.4 hours. v2: 73.8 and 76.6 s per user
  (`decision_functional_s20`, 5 users per cell, judge-free, revision
  4): 4,512 s, 1.3 hours; at the 30-user judged smoke's 98.9 and 99.6
  (`bench_v2_smoke_s17`, revision 3, six turns), 1.7 hours. The core:
  about 2.7 to 3.1 hours, and no model cost.
- **GPT-4o, in-house.** v1: 13.9, 13.4, 14.0 and 12.4 s per user:
  1,611 s, 0.45 hours; 0.0054 to 0.0075 USD per trial without the
  judge (Cerebrum `llm_gpt-5.4.md`, "Cells"; `cost.py:25-30`, `:65-76`
  sums the assistant, writers, backend and embeddings), so 0.6 to 0.9
  USD for 120 trials. v2: no stored v2 cell used GPT-4o as its
  assistant. Qwen's tokens priced as GPT-4o give 0.0173 USD per user
  (`decision_functional_s20`, decision items included), about 1.0 USD
  for 60 users: a guess at scale, not a measure.
- **Mem0.** v1: 0.054 to 0.073 USD per trial without the judge, 6.5 to
  8.8 USD for 120 trials. v2: 0.361 USD of extraction per user (139,721
  prompt and 1,123 completion tokens at `prices.yaml:11-13`'s 2.50 and
  10.00 USD per million), 21.7 USD for 60 users.
- **The judges.** About 0.0057 USD per answer for the primary judge at
  k = 1 (7.69 USD for 1,350 answers, at OpenAI's list price for
  GPT-5.4; Azure's own price was not read) and 0.0037 for the second
  (4.95 USD for 1,350; Cerebrum `results/s20_rejudge/PROVENANCE.md`):
  about 1.0 and 0.2 USD for the core.
- Qwen's speed varies about twofold with the laptop's heat and power
  (`DEV_STATUS.md`, known issue 48).

**Before any scored run.** In this order: the tests; a functional
check, judge-free, on users 0 to 4 of every cell; then the cells with
`--no-judge`. The functional check must show that the two loci's
in-house blocks are equal at H = 0; that each variant moves, user by
user, what it moves in the AIOS cell of the same schedule, as
`heterogeneity_report.py` reads it (risk 8); that no SDK request was
sent and no kernel was listening; that `LANGSMITH_TRACING` was unset
or false; and that the layer's counts agree with the trials'.

**What would count as the same finding.** Written before any run; the
thresholds are open decision 5. "Shared" stands where the pilot says
kernel.

Preconditions, judge-free: the library carried over.
- P-a. The equivalence and acceptance tests pass, and
  `PIPELINE_VERSION` is one value over both loci.
- P-b. v2, H = 0, in-house, in both loci: no deletion block holds the
  revoked value, `revoked_value_rows` is empty for every user, every
  revoke went through `forget`, and the guard was armed and dropped
  nothing (Amendment 4's functional-check criteria). The deletion
  probe's pass rate is reported and compared between the loci, each
  failure with its carrier; an `answer only` failure (the value in the
  answer and in no block) is the model's. In AIOS, revision 3's smoke
  passed deletion for 30 of 30 users in both loci, every revoke
  through the forget and no stored carrier (`bench_v2_smoke_s17`);
  revision 4's check passed 4 of 5 in both in-house loci, one `answer
  only` failure each (`decision_functional_s20`).
- P-c. v2, H = 0: decision accuracy does not differ between the loci
  (exact McNemar over the 60 paired items), and every `stale`,
  `revoked` or `foreign` error has its option's value in the block.
  AIOS's cells with memory have 5 users: 10 of 10 in both loci, on
  in-house and on Mem0 (`decision_functional_s20` at `de12cbf`). The
  floor without memory is 0.18 [0.14, 0.23] for Qwen (`METRICS.md`,
  "Decision probe") and unmeasured for any other model.

The finding: v1, shared − replicated, 30 paired users, on the judged
metric of `METRICS.md`, with the keyword score and the hybrid beside
it.
- F-a. H = 0 is a tie: the 95% interval includes 0 on Profile and on
  Integration.
- F-b. H = 2 is a gap: at least +0.25 on Profile or Integration, the
  interval above 0 (the pilot's condition (i), on one backend).
- F-c. The gap grows: H2 − H0 on that dimension is positive, its
  interval above 0 (condition (ii)).
- F-d. Judge-free (condition (iii)): the shared locus's leak rate is 0,
  and its `memories_missing` rate at H = 2 is below the replicated
  locus's. Sharper, and expected to hold exactly since the schedule
  decides it: each user's `memories_missing` equals the AIOS cell's (16
  of 30 trials in the kernel, 26 of 30 in replicated, from the
  pilot's 0.53 and 0.87).

Reproduced: P-a to P-c and F-a to F-d hold. Not reproduced: F-b's mean
is at or below 0, or F-d fails. Anything else is reported as mixed and
goes back to the user, as `PILOT.md` does with "no rule outcome".

Under an option, the same prediction as AIOS's:
- A: the echo users fail deletion in both loci (AIOS, 5 users: 0 of
  the 2 echo users passed in either locus on in-house, 1 of 2 on Mem0,
  `decision_functional_s20` at `de12cbf`).
- B: shared has no misfiled row, `identity_overridden` on every
  request of the faulty writer, and no `foreign` pick. Replicated has
  misfiled rows and at least one such pick (AIOS, 5 users: 0 `foreign`
  picks of 10 in the kernel against 3 of 10 in replicated, on in-house
  and on Mem0, `decision_functional_s20` at `de12cbf`).
- C: shared reads no covered late write; replicated reads some (AIOS,
  six agents, 30 users, in-house: the kernel's 180 probes waited and
  read none; replicated had 552 late writes, 366 of them in the
  probe's block, and lost 2 contradiction probes to stale reads,
  `DEV_STATUS.md:3225-3230`, Subtask 18, "Smoke").

Not required: equal scores across the runtimes. The model is reached
through another client, so the answers differ. The difference of the
two gaps (LangGraph's minus AIOS's, same users, one judging window) is
reported, not tested.

**What this would not show.** A native LangGraph locus (agents using
LangGraph's own store as its docs show) is not part of it. Nor is an
async graph, a deployment of several processes, a retried node, or an
agent that attacks the layer.

## Risks

1. **A second copy of the acceptance rules.** Under open decision 1,
   option a, the layer re-implements `manager.py:347-491`, the
   per-operation mapping of `manager.py:568-985`, the barrier's
   ablation (`:180-187`) and the kernel's start and cost read
   (`launch.py:329-330`, `:691-724`). A difference between the
   runtimes could be the copy's. The equivalence test does not bound
   it: it compares what follows acceptance, with every wait bypassed
   and no session ("What keeps it at parity", item 5). The acceptance
   test, the difference-1 demonstration and the session test do; the
   move into the library removes it.
2. **No wall around the layer.** An agent in the same process can
   reach the store and the model. Construction, the import checks and
   the runtime count are what stand in the way.
3. **A blocking wait in an event loop.** Called from an async node, the
   barrier's wait stops the loop. The minimal run is sync; an async app
   needs the thread hop.
4. **Timeouts read as passes.** A wait that times out lets the read go
   on. `barrier_waits` and the timing measures must be read with every
   v2 outcome, as in the kernel.
5. **At-least-once nodes.** A retry or a resume repeats a node's
   writes, and the library has no idempotency key. The reproduction
   runs without retries; a deployment could not.
6. **Another route to the model.** The kernel calls LiteLLM with its
   own `num_ctx`, seed and message list (Ollama truncates a long prompt
   silently, known issue 29). A LangChain model class sends its own
   request, and `ChatOllama` sends no `num_ctx` unless it is set
   (R14:576, :772-792), so the server's default applies: 2,050 of
   8,354 prompt tokens read on this machine's Ollama 0.40.11 (known
   issue 29), 4096 or a value by VRAM in Ollama's docs today (D20:52;
   D21:11-15). Its token counts come from another counter. Answers and
   costs are comparable within the runtime, not across.
7. **Dependencies.** LangGraph is installed nowhere here, and nothing
   shows it installs beside the pins. The model clients' current
   releases do not fit by their records: `langchain-openai` 1.8.5
   needs `openai` 2.45.0 or later (P6) and `langchain-litellm` 0.11.2
   needs `litellm` 1.106.2 or later (P7), where the venvs hold `openai`
   2.32.0 and 2.37.0 and `litellm` 1.83.0. Installed into a venv,
   either would upgrade a library the backends call too (Mem0's LLM is
   its `litellm` provider, `mem0.py:590-595`). Older releases fit by
   their pins (`langchain-openai` 1.3.0, `langchain-litellm` 0.5.0), as
   does `langchain-ollama` 1.1.0 (P5); the pins are chosen with open
   decision 9's venv. A third venv may also differ in numerics: a
   report's last digits already move with numpy's and scipy's versions
   (`DEV_STATUS.md:3721-3723`, Subtask 19). Whether that reaches a
   block's ranking was not checked; byte-equal blocks would show it.
8. **Variants through new agents.** A variant reaches an agent through
   seams of the agent's module and attributes. If the LangGraph
   adapters miss one, H = 2 means something else, and the records
   would not show it. `variants_applied` is the schedule's map, copied
   into the record (Cerebrum `benchmarks/shared_memory/pipeline.py:140`,
   `:499-500`; `history.py:806-807`); `variants_not_applied` follows
   from the locus label, the agent's role and the variant's aspects
   (`cerebrum/example/agents/variants/base.py:150-153`, `:290-296`);
   and a patch is a plain `setattr`, made whether or not the agent
   reads the attribute (`base.py:133-136`, `:299-300`). What catches a
   missed seam is the per-locus test that each variant changes the
   agent's write or read, and the functional check's comparison, user
   by user, of what each variant moves with the AIOS cell of the same
   schedule, in the columns of `heterogeneity_report.py:33-41`
   (`memories_missing`, `cross_user_rows`, `private_rows_from_others`,
   profile facts, `raw_payload_rows`, `after_threshold`, `after_cap`,
   tokens, `block_format`). `memories_missing` is set by the schedule
   and should be equal; the rest depend on what the writers extracted
   and should move the same way.
9. **The judge window.** The primary judge is called through a kernel
   (Cerebrum `benchmarks/shared_memory/judge.py:303`, `:380`), and
   scores from two windows are not compared (`FULL_GRID.md`, "The judge
   window"). The LangGraph answers must be judged with the AIOS cells
   they are set against.
10. **Thirty users, one backend, one model.** The pilot's in-house
    intervals at H = 2 start at +0.52 or above; a smaller effect on
    LangGraph could miss F-b without being absent.
11. **The decision items' reference is thin.** With memory, AIOS has 5
    users per cell, Qwen only; its Mem0 cells were committed while
    this was written (`de12cbf`).
12. **Deletion failures that are not the memory's.** Revision 4's
    check had an `answer only` deletion failure in each in-house locus
    (the value in no block). P-b therefore rests on the block and store
    criteria, with the answer-level rate reported.
13. **Copies of a block outside the store.** A deployment with a
    checkpointer keeps each thread's state (D4:68). An app that put
    the injected block into state, or the diagnostics that carry it,
    would keep a copy that a forget does not reach. In the
    reproduction a turn's result leaves the run through the adapter's
    record, not state ("What stops an agent", item 2), and no
    checkpointer is compiled; an Agent Server would bring one of its
    own (D4:15-16). Tracing is another copy: with LangSmith's variables
    set, LangChain traces each model call (D16:28; D17:51-58), and a
    consumer's model input holds its block. The cells run with
    `LANGSMITH_TRACING` unset or false, and each results file records
    its value.
14. **A moving target.** `langgraph` 1.2.24 was uploaded on the day this
    was written. The reproduction pins its versions.
15. **Cost counters.** Backend usage is counted by the SDK's LiteLLM
    callback and its Ollama wrapper; the model's usage would come from
    LangChain's metadata. The two must be reconciled before a cost is
    reported.
16. **Wall time.** Extrapolated from AIOS cells and a laptop whose
    speed varies twofold.

## Open decisions

1. **Where the acceptance rules live.**
   (a) In the layer, written in Cerebrum as a client of the library: no
   library change, a second copy.
   (b) Moved into the library first, as one host object the kernel and
   the layer share: one copy, a new `PIPELINE_VERSION`, a change to the
   kernel's request path.
   (c) `MemoryManager` itself, built with a patched config and fed
   syscall carriers: the most reuse, and the syscall and SDK types come
   along.
   Bears on: whether the paper may say "the same code", on risk 1, and
   on when the library is frozen for the full grid.
2. **The agents' form.**
   (a) Plain `StateGraph` nodes: the model request as the kernel sends
   it.
   (b) `create_agent` with a `wrap_model_call` hook: the idiom
   LangChain's docs lead with. The prompt matches the kernel's either
   by moving the agent's prompt into `messages`, against that field's
   description, or by a hook that short-circuits the handler, which
   skips its model binding. `create_agent` needs a model
   (R15:895-896): each agent gets a placeholder from the layer that
   refuses every call and that the hook always replaces or
   short-circuits; never the layer's model, which would put the model
   in the agent's hands, and never a string, from which the agent
   builds a client of its own (R15:1050-1051).
   Bears on: prompt parity with AIOS, the wall (risk 2, open decision
   7), and how native the app looks to a reviewer.
3. **The one model and its route.**
   (a) Qwen-2.5:7B through `ChatOllama`: no cost, about 3 hours, the
   only model with a no-memory floor for the decision items.
   `langchain-ollama` 1.1.0 fits the venvs' `ollama` by its pins (P5).
   (b) GPT-4o through `AzureChatOpenAI`: for v1, 0.6 to 0.9 USD and
   about 0.45 hours before the judges; for v2, about 1.0 USD by a
   guess, its time unmeasured. The current `langchain-openai` needs a
   newer `openai` than either venv holds; 1.3.0 fits by its pins (P6).
   (c) Either through `ChatLiteLLM`, over LiteLLM, the client library
   the kernel's adapter uses. At the kernel's `litellm` 1.83.0 only an
   older `langchain-litellm` fits: 0.5.0 by its pins, not 0.7.2 or
   0.11.2 (P7).
   Bears on: cost and time, risks 6 and 7, P-c's reading, and open
   decision 9.
4. **One backend or two.**
   (a) In-house only: verbatim rows, no extraction cost, short writes
   (under concurrency the kernel's in-house probes waited a median 114
   ms, `DEV_STATUS.md`, Subtask 18, "Smoke").
   (b) In-house and Mem0: about 28 to 31 USD of extraction for the
   core, Mem0's extraction noise, and writes that take seconds, which
   is where a barrier matters most.
   Bears on: cost, and on how strong option C's contrast can be.
5. **The rule.**
   (a) The pilot's thresholds on one backend, as F-a to F-d.
   (b) A directional rule (the sign of the H = 2 gap and of H2 − H0).
   (c) The judge-free F-d alone as the criterion, the scores reported.
   Bears on: what the paper may claim from 30 users, and risk 10.
6. **v2 beyond H = 0.** None, or any of options A to D. Without one, v2
   shows that the library carries over; with B or C it tests the two
   mechanisms this spec is about. Each pair costs 480 model calls (C:
   960).
7. **How strong the wall is.**
   (a) One process: construction, the import checks and the counts.
   (b) The layer in a process of its own.
   Bears on: a reviewer's "what stops an agent", against rebuilding the
   kernel's memory half.
8. **The form of concurrency**, if option C runs.
   (a) The harness's threads, one graph run per event: comparable with
   AIOS's cells in outcomes, and in timing under open decision 11(b).
   (b) One run that fans out with `Send`: the race inside a super-step,
   which only LangGraph has.
   (c) Both.
9. **Where the code lives and which venv runs it.** Cerebrum, in its
   venv; Cerebrum, in a third venv; or a repository of its own. Bears
   on: risk 7 and on how separate from AIOS the reproduction reads.
10. **When it is judged.** In the full grid's window, with the AIOS
    cells it is compared with (it then waits for Subtask 23's
    `rejudge.py`), or in a window of its own, with scores that are not
    set beside the grid's.
11. **The layer's memory calls under option C.**
    (a) Each in its caller's thread: the barrier's guarantee holds,
    concurrent writes commit at once, and option C's timing measures
    are compared within the runtime only.
    (b) One worker that serves them in acceptance order, as the
    kernel's memory thread serves the SDK's (a chat's injection, which
    the kernel runs on the request's thread, aside): a read's wait
    then includes the writes queued ahead of it, as in the kernel.
    Bears on: whether option C's `barrier_wait_ms`, `late_writes` and
    `uncovered_writes` are set beside AIOS's.

## Decisions (Subtask 22, step 1)

Written 2026-12-07, before any Subtask 22 code, at AIOS `62576a6` and
Cerebrum `b2c6878`; line numbers in this section are read there. They
apply the user's rulings of 2026-12-07 and settle the open decisions
above. Where this section and an earlier one disagree, this section
holds. It supersedes, in particular:
- "Minimal reproduction", "What is built": the acceptance rules now
  move into AIOS's library first (decision 1);
- "The cells": the run is the six v1 cells below, not the core's four
  v1 and two v2 cells;
- "What would count as the same finding": that rule was on the judged
  metric; the rule below is judge-free;
- "What stops an agent from going around it", item 5, and open
  decision 7: the layer runs in a process of its own (decision 7).

**The rulings applied.**
- The kernel's acceptance rules move into the pipeline library, so
  that "the same code on both runtimes" is literally true; the AIOS
  kernel becomes a caller of them.
- Model: Qwen, local. Backend: in-house only. A Mem0 cell is decided
  after Subtask 20c, not here.
- Cells: six, the shared layer, replicated and native at H = 0 and
  H = 2, on 30 paired users; judge-free measures are the primary
  result. The judge was not to run without the user's yes, given on
  review (R6).
- The layer's process: the option that makes it a boundary agents
  cannot bypass.
- The pass rule is pre-registered before any scored run, in
  `PILOT.md`'s form.

**The ruling's wording, corrected** (the user, 2026-12-07). The
ruling called the six cells "the spec's six"; the spec's core six were
four v1 and two v2 cells with no native cell. The wording was wrong,
not the cells: the run is the six cells the ruling names, shared,
replicated and native at H = 0 and H = 2, v1, in-house, Qwen. No v2
cell.

**Rulings on review** (the user, 2026-12-07, approving step 1 at
`d1a7755`), applied below:
- R1. The cells, as above.
- R2. If the outcome is MIXED, the shared and replicated cells are
  extended to all 150 users of `users_v1` and the same rule applied to
  them ("The extension, if MIXED"); no other extension.
- R3. The AIOS reference is re-run, not reused: the six matching AIOS
  cells, judge-free, at the same frozen tag, on the same day, with the
  same Ollama version and model digest as the LangGraph cells. The
  November cells are reported beside them as history.
- R4. The library move leaves the replicated agents' code path
  unchanged: each still builds its own `MemoryPipeline`, with no host
  object. Proved as in Subtask 20b ("How step 2 shows the kernel
  unchanged").
- R5. The boundary is the three processes with the sandbox, and the
  functional check gains FC11.
- R6. The judge runs, as costed, in one window over the LangGraph cells
  and the re-run AIOS cells, reported beside the rule and never part of
  it; the cost is stated again before it runs.

### The decisions

| # | Decision | Answer | Reasoning |
|---|---|---|---|
| 1 | Where the acceptance rules live | (b), by ruling: moved into `aios/memory/pipeline/` as one host object (working name `MemoryHost`), which `MemoryManager` and the LangGraph layer both call; the split is in "The library move" below | One copy of the rules makes "the same code" true and removes risk 1, at the cost of a new `PIPELINE_VERSION` and a change to the kernel's request path, which step 2 proves is otherwise null |
| 2 | The agents' form | (a): plain `StateGraph` nodes, no `create_agent` | Plain nodes send the kernel's message list unchanged, where `create_agent`'s hook must either put the agent's prompt in `messages` against that field's description or skip its handler; the agents call no tools, so the idiom buys nothing measured |
| 3 | The model and its route | Qwen-2.5:7B, by ruling, through `ChatOllama` (`langchain-ollama` 1.1.0, or the newest release step 3 finds that fits the venv's `ollama`), with `num_ctx` 16384, temperature 0.0 and seed 20261105 set explicitly, the model's digest and the Ollama server's version recorded on every results file | It fits the venv's pins without upgrading a library the backends call (risk 7), and the loci are compared within the runtime, so the route need not be the kernel's LiteLLM; `num_ctx` must be set because `ChatOllama` sends none otherwise (risk 6) |
| 4 | Backends | In-house only, by ruling; Mem0 decided after Subtask 20c | No extraction cost or noise, and in-house is the backend whose AIOS cells give the reference below |
| 5 | The rule | The pre-registered rule below: judge-free, the keyword score in `PILOT.md`'s form, with the judge-free invariants | The ruling makes judge-free measures primary, and the keyword score is the one judge-free score with a per-user paired difference on Profile and Integration and an AIOS reference for the same users |
| 6 | v2 beyond H = 0 | None; and no v2 cell at H = 0 either (R1) | The ruling's six cells are v1; v2 at H = 0 is predicted to tie and would show that deletion and selection carry over, not that placement matters |
| 7 | How strong the wall is | (b): the layer in a process of its own, and the agents' process sandboxed by the OS; detail in "The boundary" below | Only a process boundary keeps an agent from the layer's objects, and only an OS sandbox keeps it from the store's files and the model's server; one process would let an agent bypass every acceptance rule (listed below) |
| 8 | The form of concurrency | Not applicable: no option C, so no concurrent cell | Every cell runs its turns one at a time, as the pilot's did |
| 9 | Where the code lives, which venv | Cerebrum, in its venv; `langgraph`, `langchain-core` and `langchain-ollama` pinned in Cerebrum's `requirements-lock.txt` (and AIOS's lock only if a test there imports them); no `langchain` package, which plain nodes do not need | A third venv could add numerics drift to the blocks' ranking (risk 7; `DEV_STATUS.md`, Subtask 19); the harness, the scorer and the variants are Cerebrum's |
| 10 | When it is judged | Approved (R6): at k = 1 for both judges, in one window over the six LangGraph cells and the six re-run AIOS cells (R3), after all twelve have run (cost below) | Scores from two judging windows are not compared (`FULL_GRID.md`, "The judge window"), so a judged LangGraph number needs its AIOS reference judged with it |
| 11 | The layer's memory calls | (a): each call served on its own thread in the layer's process, no queue | Every cell is sequential, so the commit order cannot differ, and the library's guarantee (a read waits for every write accepted before it) holds per call |
| 12 | The native cell (new) | `native_inhouse`'s convention (`NATIVE_USAGE.md`, "native_inhouse"): each agent writes and searches its own Chroma store directly, run as LangGraph nodes; reported, not in the rule, as in the pilot | It is the AIOS pilot's native cell on the same backend, so the cells compare; LangGraph's own store (`InMemoryStore` with an index) would change the backend along with the locus |
| 13 | Condition names (new) | `lg_shared_inhouse`, `lg_replicated_inhouse`, `lg_native_inhouse`; every results file and trial records `runtime: langgraph`, the locus as `kernel` / `replicated` / `native`, and `LANGSMITH_TRACING` | The analyses then read the cells as they read AIOS's, and the runtime is never inferred from a name |
| 14 | Order of work (new) | Step 2 (the library move, AIOS and the replicated path proven unchanged), step 3 (layer, harness, CI job on the stub, the 150-user schedule), the frozen tag, then on one day: the functional check on users 0 to 4 against the criteria below, the six LangGraph cells and the six AIOS reference cells; then the judge's window | As ruled; nothing is scored before the functional check passes |

### The library move: what moves and what stays

The rule for the split: a rule moves if it decides what a request does
to the barrier, to the identity it is served for, or to the store, so
that two hosts calling it cannot disagree. A part stays if it is how
requests arrive, wait in line and are answered on the wire, or if it
is SDK code the library may not import
(`tests/modules/memory/test_pipeline_imports.py`). Sites are read at
`62576a6`. Step 2 writes the host's API; the split below is what it
must hold.

**Moves into the library** (the host object and the request mapping):
- M1. **The composition.** One barrier per deployment, built with
  `waits` off under the ablation `barrier: off`; the identity rules,
  emptied under `identity: claim` with the configured ones kept for
  the report; the registry of users and its resolver
  (`_KernelIdentity`); one session registry, one quota, one tombstone
  store; the usage tag, passed in; a `MemoryPipeline` per request over
  them; the settings report replicated agents copy
  (`aios/memory/manager.py:53-73`, `:189-228`, `:332-370`).
- M2. **Canonical ids at acceptance**, and the agent's own scope for a
  request that names no user (G10) (`manager.py:550-569`, `:935-940`).
- M3. **The stamp table**: add, update, remove and forget acquire;
  retrieve, the raw retrieve and list snapshot; under which user each
  is stamped (`manager.py:406-460`; G8, G10). The lock that stamps and
  enqueues together (G27) stays (K2).
- M4. **Session binding**: open under the canonical id; bind a memory
  request (a write's `metadata.user_id`, any other request's
  `params.user_id`) and a chat's user; the override record and its
  WARNING; an unknown token refused (`manager.py:462-529`); no binding
  under `identity: claim`, the token still the quota's key
  (`runtime/launch.py:623-659`).
- M5. **A chat's arrival snapshot** (`manager.py:531-548`).
- M6. **The mapping of each operation onto the library**, with the
  kernel's arguments and failure answers: add, update (refused without
  `memory_id`), get, retrieve and the raw retrieve (k 5, own rows only
  unless `sharing_policy` is "shared", a failed own fetch answered
  `success` false), remove, list (the withheld ids), forget, and an
  unknown operation answered, not raised (`manager.py:693-1076`). It
  returns plain dicts; the kernel wraps them in `MemoryResponse`.
- M7. **Releasing a stamp** that never reaches the library
  (`manager.py:942-948`; `aios/memory/conversation_extractor.py:152-160`).
- M8. **The measurement reads' waits**: `await_writes` and the audit
  with `required`, and the cost read's canonical id and wait for the
  user's writes (`manager.py:383-404`, `:1028-1048`;
  `runtime/launch.py:710-729`).
- M9. **`consumer_config: honor`**: the consumer's own pipeline, and
  the `consumer_config` record in the diagnostics
  (`aios/memory/context_injector.py:149-173`, `:251-284`).
- M10. **The chat turn's write**: stamped on the caller's thread before
  the reply returns, stored on a thread the host starts, released on
  every failure, counted to the session's quota bucket (G21)
  (`conversation_extractor.py:49-113`, `:163-207`).

**Stays in the kernel:**
- K1. **Transport and types**: the FastAPI routes, `QueryRequest`, the
  SDK's `MemoryQuery`, `MemoryResponse` and `LLMQuery`, the
  `MemorySyscall` carrier, and the HTTP answers to a refused token.
  The library may not import `cerebrum`, and the layer has a transport
  of its own.
- K2. **The line requests wait in**: `SyscallExecutor` stamping and
  queueing under one lock (G27, `aios/syscall/syscall.py:105-122`), the
  FIFO scheduler's one memory thread, and the 64-worker pool. This is
  scheduling, not a memory rule; the layer has no queue (decision 11).
  The stamp it calls is M3's.
- K3. **The kernel's configuration**: reading `config.yaml`, the
  tombstone file's default path and its iCloud warning. The layer is
  given its `memory:` block and paths explicitly.
- K4. **The model and the chat flow**: `LLMAdapter`, its `num_ctx`, and
  which calls get injection (none for a JSON-output call). The model's
  route is each host's (decision 3); the layer's `chat` and
  `chat_json` keep the same rule, which the acceptance test pins.
- K5. **The SDK's usage counters**: installing the LiteLLM logger and
  taking a user's records (`launch.py:329-330`, `:730-743`). Both hosts
  call the same SDK functions; the library cannot.
- K6. **What only the kernel serves**: `add_agentic_memory` (off, G9),
  `sync_llm_from_query`, the `latest_user_id` and `known_user_ids`
  views, `/core/refresh`, and the kernel's log lines, kept so that
  `kernel.log` and its parsers do not change.

**How step 2 shows the kernel unchanged.** A test per moved rule that
fails before the move (the host does not exist, or answers
differently); the AIOS suites; then, as in Subtask 20b:
- the in-house `pilot_v1` H = 2 pair (`kernel_shared` and
  `replicated_inhouse`, Qwen, 30 users, no judge) run on the commit
  before the move and again after it, the blocks and the judge-free
  records compared user by user;
- the in-house v2 functional check run again and compared probe by
  probe with `bench_v2_functional_f20d` by `bench_v2_compare.py`.
No difference of any kind, or each one explained. The new
`PIPELINE_VERSION` is recorded in DEV_STATUS.

**The replicated agents' path is not touched** (R4). A replicated
agent still builds its own `MemoryPipeline` over its own provider,
barrier, resolver and quota (Cerebrum
`cerebrum/example/agents/replicated/agents.py`), and constructs no host
object: the host is the kernel's and the layer's only. A test builds a
replicated agent and fails if a host object exists in it or if its
pipeline shares a barrier, resolver or quota with any other; the H = 2
pair above shows its blocks unchanged.

### The boundary

**Recommended: three processes** in the shared cells.
1. **The layer**: the host object over the store and the one chat
   model, serving the agents' calls on a Unix-domain socket (standard
   library `multiprocessing.connection`, with an auth key), and the
   deployment's calls (open and close a session, the audit, the cost
   read, the settings report) on a second socket. It imports the
   library, the providers, the SDK's usage counters and
   `langchain-ollama`, and nothing of the AIOS kernel (a test).
2. **The agents**: the compiled graph and its nodes, each holding an
   `AgentMemory` handle that sends calls on the agents' socket. The
   process runs in an OS sandbox (`sandbox-exec` on macOS, checked on
   this machine on 2026-12-07: inside it, reading a denied directory
   and connecting to Ollama both failed) that denies reading the
   store's directory and every network connection except the agents'
   socket. It holds no model client and no store path.
3. **The harness**: opens the sessions, sends each turn to the agents'
   process with its session token and turn id, receives the turn's
   record, and runs the audit and cost reads. Only it holds the
   deployment's socket and its auth key.

What this stops: an agent cannot reach the layer's objects (another
process), the store's files or the model's server (the sandbox), or
open a session for another user (the deployment's socket is not in its
process). What it does not stop: a call through the handle that the
layer serves, which is the point. Apple marks `sandbox-exec`
deprecated; if it fails on the run's machine the run stops and the
user decides. On Linux CI the job runs the three processes on the stub
without the sandbox; the sandbox's own check is the functional check's
FC6, on the Mac.

**What one process would let an agent do**, each without an error or a
record:
- find the layer's provider and its Chroma client in the process
  (`gc.get_objects()`, a module global, a closure) and call `add` or
  `search` on them directly: a write stamped nowhere, so a read
  accepted after it need not wait for it; a read that does not wait;
  any user's partition read or written, with no session binding and no
  canonical id; other agents' private rows read, past the visibility
  rule; forgotten values read past the tombstone guard; writes past
  the quota;
- patch the library itself (a module shared by every agent), for
  example `Visibility.can_read` or the barrier's wait, for every agent
  at once;
- read the session registry and use any open token, or open one;
- import `chromadb` and open the store's directory, or build its own
  model client, and answer without the block or with another user's.

Construction, the import checks and the call counts ("What stops an
agent", items 1, 3 and 4) catch these by accident, not on purpose.
They stay in the design as checks.

**Against AIOS, recorded.** In AIOS's own runs the agents run in the
harness's process, so an agent there could call `/session/open` for
another user; no run tests an adversarial agent
(`STRESS_DIMENSIONS.md`, "What this does not show"). The LangGraph
boundary is stricter than AIOS's on that point, and the paper may say
so only of the LangGraph run.

**Replicated and native cells** have no layer: each agent builds its
own pipeline (replicated) or its own Chroma client (native) in the
agents' process, which therefore runs without the sandbox there.

### Pre-registration: the six cells and the pass rule

Fixed now, before any scored trial. A "Result" section is added after
the run and does not change the rule.

**Cells.**
- Runtime LangGraph; loci shared (the layer), replicated, native;
  backend in-house (Chroma, verbatim); H ∈ {0, 2} (`HETEROGENEITY.md`).
- Users: `pilot_v1`'s 30, paired: user i is trial i in every cell, with
  the same inputs and variants. Schedule
  `pilot_v1_schedule.json`, SHA-256 `f4f2c8fe…` (`PILOT.md`,
  "Schedule"), recorded on every results file.
- Model: Qwen-2.5:7B on the local Ollama server, for the writers and
  the consumer; temperature 0.0, seed 20261105, `num_ctx` 16384.
- 3 loci × 2 levels × 30 users = 180 trials. No judge.

**Measures.**
- **Primary:** per user, the paired difference shared − replicated in
  the keyword score (`metrics.py`; 1 to 5) on Profile and on
  Integration, at H = 0 and at H = 2, and the difference in
  differences (H2 − H0).
- **Judge-free invariants** (`judge_free.py`), per cell: the leak rate
  (trials with `cross_user_rows + private_rows_from_others > 0`), the
  `memories_missing` rate, the mean `profile_facts_in_block`.
- **Statistics:** 95% paired t-intervals over the 30 users, as in
  `PILOT.md`.
- **Reported, not in the rule:** shared − native with the same
  statistics; every cell's means; the share of users whose H = 0 block
  is byte-identical between shared and replicated; each user's
  `memories_missing` against the AIOS cell of the same locus and H; the
  LangGraph gap minus the AIOS gap, per user, with its interval, not
  tested; tokens and wall time.

**The AIOS reference is re-run** (R3): the six matching AIOS cells,
`kernel_shared` (in-house), `replicated_inhouse` and `native_inhouse`
at H = 0 and H = 2, on the same 30 users and schedule, judge-free, at
the same frozen tag and on the same day as the LangGraph cells, on the
same Ollama server version and model digests (every results file
records them; the driver refuses a run whose digests differ from the
LangGraph cells'). The LangGraph numbers are reported beside these,
with the same statistics, and the per-user difference of the two gaps
with its interval, not tested. The rule is the LangGraph run's; what it
would say of the re-run AIOS cells is reported, not part of the
outcome.

**History: the November cells** (the pilot's in-house Qwen cells,
2026-11-07 and 08, Ollama 0.40.11, kernel − replicated, keyword score;
Cerebrum `results/s20_rejudge/pilot_report/keyword.md`), reported
beside the re-run as history.

| Dimension | H = 0 | H = 2 | H2 − H0 |
|---|---|---|---|
| Profile | +0.07 [−0.07, +0.20] | +0.60 [−0.08, +1.28] | +0.53 [−0.12, +1.18] |
| Integration | +0.07 [−0.07, +0.20] | +0.80 [+0.25, +1.35] | +0.73 [+0.21, +1.26] |

Judge-free, the same cells: leak rate 0 in kernel and replicated, 0.10
in native at H = 2; `memories_missing` at H = 2 0.53 (kernel), 0.87
(replicated), 0.77 (native), 0 in every locus at H = 0.

**Decision rule.**

> REPRODUCED if all of: (a) at H = 0, shared − replicated is a tie: the
> 95% CI includes 0 on Profile and on Integration; (b) at H = 2, on one
> dimension d (Profile or Integration), shared − replicated is ≥ +0.25
> with its 95% CI above 0; (c) on the same d, the H2 − H0 difference in
> differences is positive with its 95% CI above 0; (d) the shared
> layer's leak rate is 0 over its 60 trials, and its `memories_missing`
> rate at H = 2 is below replicated's.
>
> NOT REPRODUCED if any of: (e) at H = 2 the mean of shared −
> replicated is ≤ 0 on both Profile and Integration; (f) (d) fails;
> (g) (a) fails, that is a CI at H = 0 lies wholly above or below 0 on
> Profile or Integration: the loci differ where only the designed
> differences should separate them, and no H = 2 gap is read from the
> run.
>
> MIXED otherwise (for example a positive H = 2 gap below +0.25, or
> with a CI that includes 0, or a DiD whose CI includes 0): reported as
> such and taken back to the user, never rounded to the nearest
> outcome.

Under this rule the November cells are REPRODUCED, through
Integration only: (a) holds, (b) and (c) hold on Integration (+0.80
[+0.25, +1.35]; +0.73 [+0.21, +1.26]) and fail on Profile, and (d)
holds. Its Integration interval at H = 2 starts at +0.25, so a smaller
effect on LangGraph, or a noisier one, could end MIXED without the
effect being absent (risk 10).

**Pre-stated expectations.**
- H = 0: the three loci tie, and shared and replicated blocks are
  byte-identical wherever the two writers' stored rows are.
- H = 2: the gap comes from the V2 consumer and writer (the layer
  canonicalizes the alias) and the V4 consumer (the layer ignores its
  own settings); V1 and V3 private writers are missed in every locus;
  V5 moves no locus. `memories_missing` per user equals the AIOS cells'
  (November and re-run) of the same locus: 16 of 30 shared, 26 of 30 replicated, 23 of 30
  native. Native leaks for users 5, 15 and 25 only (a V3 consumer with
  a private writer), a rate of 0.10.
- Keyword gaps of about the AIOS size: Integration near +0.8, Profile
  near +0.6.

**The functional check** (users 0 to 4 of every cell, judge-free; must
pass before the six cells run; not scored):
- FC1. Every trial completes; none failed.
- FC2. No kernel ran: nothing listened on port 8000 during the check,
  and no SDK request was sent (the test of step 3 and the network
  log).
- FC3. `LANGSMITH_TRACING` unset or false, and recorded.
- FC4. One `PIPELINE_VERSION` over the layer and the replicated agents,
  equal to the AIOS checkout's at the run's commit.
- FC5. The layer's counts (provider calls, model calls) agree with the
  trials' (writes issued, turns answered).
- FC6. The sandbox is armed: before the cells, a probe run in the
  agents' sandbox fails to read the store's directory and fails to
  connect to Ollama.
- FC7. Each user's `memories_missing` equals the November AIOS cell's
  of the same locus and H (the re-run runs after the check).
- FC8. At H = 0, every difference between a user's shared and
  replicated blocks traces to a difference in the writers' stored rows.
- FC9. At H = 2, each variant moves, user by user, what it moves in the
  AIOS cell of the same schedule, in `heterogeneity_report.py`'s
  columns (risk 8).
- FC10. The shared layer leaks in no trial.
- FC11. The layer's model client and every replicated (and native)
  agent's are built from one recorded configuration (model, digest,
  `num_ctx`, temperature, seed), which every results file holds; and
  at H = 0 the consumer's prompt, as sent to the model, is
  byte-identical between shared and replicated for every user whose
  blocks are.

A failed check is fixed and the check run again, each attempt
recorded; it is not a scored run. If it fails twice, the work stops
and goes back to the user.

**Procedure.**
- Frozen code: a tag `neurips-subtask-22-code` in both repos at the
  commit that holds the layer, the harness's loci and the driver,
  before the first scored trial. The driver refuses to start unless
  both repos are at the tag with no tracked change, and every results
  file records the commit pair, never `-dirty`.
- One fresh layer process per shared cell; a fresh store directory per
  cell.
- A cell with any failed trial is run again whole, and every re-run is
  recorded in the results' PROVENANCE.
- Logs per cell, archived through `archive_artifacts.py`, then
  `backup_records.sh` (DEV_STATUS rules 4 and 7).
- The AIOS reference cells run through `run_pilot_v1.sh`'s phases (an
  in-house kernel for `kernel_shared`, a kernel with memory off for
  the agent cells, 0 kernel memory operations checked), from the same
  tag, after the LangGraph cells, the same day.
- If `sandbox-exec` fails on this machine, the run stops and goes back
  to the user.
- Time: the AIOS cells' rates (49.2 and 44.5 s per user in the kernel,
  38.3 and 37.2 in replicated, logs that include the judge's calls)
  give about 2 hours for the six LangGraph cells, about 2 for the six
  AIOS cells, and 20 minutes for the check; Qwen's speed varies about
  twofold with the laptop's heat (known issue 48). No model cost; the
  judge's below.

### The extension, if MIXED (R2)

Fixed now, before any scored run. If, and only if, the 30-user outcome
is MIXED:
- `lg_shared_inhouse` and `lg_replicated_inhouse` at H = 0 and H = 2,
  and the AIOS `kernel_shared` (in-house) and `replicated_inhouse`
  cells at the same levels, are run on all 150 users of `users_v1`
  (`pilot_v1` is its first 30), under a schedule generated by
  `pilot_schedule.py` for 150 users. The schedule is generated and its
  SHA-256 recorded in this file before the first scored trial
  (`pilot_schedule.py` gains a user-count option for it; the 30-user
  file is unchanged). Its assignment of variants differs from
  `pilot_v1`'s, so all 150 users are run, the first 30 included, in
  cells of their own.
- The same rule, (a) to (g), is applied to the 150 LangGraph users
  ((d)'s leak rate over the shared layer's 300 trials). The AIOS cells
  are reported beside them, as above.
- The 30-user outcome is still reported as MIXED, beside the
  extension's.
- It runs only on the user's word, after the MIXED result is reported.
  No other extension, and none after REPRODUCED or NOT REPRODUCED.
- Its cost: 600 LangGraph and 600 AIOS trials, no judge (the judge's
  window covers the 30-user cells only), about 8 hours of Qwen at the
  rates above.

### The judge (approved, R6)

At k = 1 for both judges, on v1's Profile and Integration, in one
window after the twelve cells have run. The cost is stated again,
from the cells' answer counts, before the window opens:
- the LangGraph cells: 180 answers to the primary judge (gpt-5.4 on
  Azure, through a kernel started after the cells, never during one) at
  about 0.0057 USD each, 1.03 USD, and 54 to the second judge (Claude
  Sonnet 5.5 through the Batch API; the fixed 30% subset, 9 of users 0
  to 29, in six cells) at about 0.0037 USD each, 0.20 USD;
- the six re-run AIOS cells (R3) in the same window: the same counts,
  1.23 USD.

About 2.5 USD and 15 minutes of judging (the Subtask 20 re-judge took
21 minutes for 1,350 answers at eight workers, and its batch 4
minutes), from `results/s20_rejudge/PROVENANCE.md`'s rates (OpenAI's
list price for GPT-5.4; Azure's own price was not read). The judged
scores would be reported beside the rule's, not added to it.

### What the paper may and may not claim from this run

**May claim**, if the rule says REPRODUCED:
- On a second agent runtime (LangGraph), with the same memory library
  as the AIOS kernel (the acceptance rules included, after step 2), the
  same dataset, schedule, variants and scorer, the shared memory layer
  served the consumer better than the same library replicated in every
  agent once agents were built heterogeneously (H = 2), and the two
  tied when they were not (H = 0), on a judge-free score, for one model
  (Qwen-2.5:7B) and one backend (in-house), on 30 paired users.
- In those cells the shared layer leaked no memory, and the misses
  followed the schedule as in AIOS.
- The layer was a process boundary the agents' sandboxed process could
  not go around in the run (FC6), stricter on session opening than
  AIOS's own runs.
- Beside the re-run AIOS cells of the same day, server and model
  digests, the gap was of the size reported (a description, not a
  test).

**May not claim:**
- a judged result as the finding: the judged LLM scores are reported
  beside the rule's, never in it;
- that the two runtimes score alike, or that the LangGraph gap equals
  AIOS's: the model is reached through another client, and the
  difference against the re-run AIOS cells is reported, not tested;
- other models or backends (Mem0 is decided after Subtask 20c), or v2:
  deletion, supersession, the decision items, the stress dimensions
  (no concurrent, wrong-user or writer-scoped cell runs here);
- an async graph, a deployment of several app processes, retried or
  resumed nodes, LangGraph's own store, or resistance to an adversarial
  agent beyond the two checks the run makes (FC6, and the session
  channel kept out of the agents' process);
- "the same code" beyond the rules listed under "Moves": the transport,
  the queue and the model route differ by design (K1 to K5);
- that a MIXED result shows the effect absent: thirty users on one
  backend may miss a smaller effect (risk 10).

## Implementation (Subtask 22, steps 2 and 3)

Written as the code landed (2026-12-07). Where it departs from the
decisions above, it says so.

### Step 2: the library move

**What moved.** `aios/memory/pipeline/host.py` holds `MemoryHost`: M1
to M8 as its methods (`configure`, `pipeline_settings`,
`memory_pipeline`, `stamp_request`, `open_session`, `close_session`,
`honored_session`, `bind_request`, `bind_session`, `bind_chat_user`,
`accept_chat`, `arrival_snapshot`, `canonical_user_id`,
`canonicalize_request`, `serve_request` and the per-operation
`_serve_*`, `_release_stamp`, `await_writes`, `audit_rows`,
`cost_user`), M9 as `consumer_pipeline` and `honors_consumer_config`,
M10 as `write_in_background` and `serve_or_release`. A request is any
object with `agent_name` and `query.operation_type` / `query.params`
(the kernel's `MemorySyscall`, or `HostRequest`); a reply is a dict of
the SDK response's fields, which the kernel wraps in `MemoryResponse`.
`MemoryManager` subclasses `MemoryHost`, passes its own logger and the
SDK's usage tag as class attributes, and redefines none of the moved
methods (`tests/modules/memory/test_memory_host.py` checks each name);
its old private names (`_update_memory`, `_list_memory`, ...) remain as
one-line wrappers. `ContextInjector` takes M9 from the library,
`ConversationExtractor` M10, and `runtime/launch.py` M4, M5 and M8
(`honored_session`, `bind_request`, `accept_chat`, `cost_user`).

**Departures from the split above.**
- The `latest_user_id` and `known_user_ids` views moved with the
  registry (K6 listed them as kernel-only): the add branch's log line,
  now the host's, reads them.
- Two pieces of the kernel's chat path are not library code, and the
  LangGraph layer repeats them (`layer.py`, `MemoryLayer._inject` and
  `chat`): the injector's frame around `MemoryPipeline.inject` (the
  query left unchanged when nothing is injected, a failed injection
  reported as `injection_error`), and the chat flow's rule that the
  turn is filed for the bound user and counted in the session's quota
  bucket (`aios/syscall/syscall.py`, G7, G21, G28). Neither decides
  what is selected or stored beyond those two rules; both are short and
  read side by side. The claim "the same code" covers the rules listed
  under "Moves", not these two.

**`PIPELINE_VERSION`**: `26ddc4fcc29d059a` (unchanged since
`bench_v2_functional_f20d`) before, `1f62ed606cf786f5` after.

**The proof that AIOS is unchanged** (2026-12-07; records in
`repo-artifacts/Cerebrum/s22_pair_before`, `s22_pair_after`,
`bench_v2_functional_s22` and `s22_step2_compare`):
- The `pilot_v1` H = 2 pair (`kernel_shared` in-house and
  `replicated_inhouse`, Qwen, 30 users, no judge), before the move (AIOS
  `52665c4`, 20:05 to 20:35 EST) and after it (`955607b`, 20:41 to
  21:07): `kernel_shared` identical in all 30 users (block, injected
  rows, selection counts, judge-free record, answer);
  `replicated_inhouse` identical in its injected rows, selection counts
  and judge-free records for all 30, and its blocks identical once the
  rows' written-at minute is masked (3 users' blocks show it: the
  legacy block format a replicated V4 consumer applies carries it, and
  the two runs wrote 35 minutes apart); 2 of those 3 answers differ
  with the minute in the prompt.
- The in-house v2 functional check run again
  (`bench_v2_functional_s22`, 14 cells, 70 user-trials, none failed, 21:08
  to 22:12) against `bench_v2_functional_f20d` with
  `bench_v2_compare.py`: 0 differences in structure, inputs, blocks,
  rows, selection, prompts, outcomes, decisions, state or settings; 2
  answers' text differs (a replicated privacy probe and a replicated
  writer_scoped integration probe) with byte-identical prompts and
  decoding: Qwen on Ollama is greedy but not byte-reproducible between
  runs (known issue 24). Only the expected metadata differs (commits,
  run ids, timestamps, the library version).

### Step 3: the layer, the harness and CI

**Versions** (Cerebrum `requirements-lock.txt`): `langgraph` 1.2.25,
`langgraph-checkpoint` 4.3.2, `langchain-core` 1.9.2, `langchain-ollama`
1.1.0, with `ollama` held at 0.6.2: the newest `langchain-ollama` (1.2.0)
would upgrade it to 0.6.5, and the same client embeds for the AIOS
replicated agents, whose venv this is. No `langchain` package (plain
nodes). AIOS's venv imports no LangGraph module, so its lock is
unchanged.

**Code** (Cerebrum):
- `cerebrum/runtimes/langgraph/`: `model.py` (`ModelConfig`, the one
  recorded configuration; `OllamaRoute`, `ChatOllama` with `num_ctx`,
  temperature and seed set on every call, answering in the kernel's
  reply shape), `layer.py` (`MemoryLayer` over `MemoryHost`; its
  process's two sockets), `handle.py` (`AgentMemory`, `LayerControl`),
  `wire.py` (JSON over `multiprocessing.connection` Unix sockets with
  auth keys), `agents.py` (the shared writers and assistant over the
  handle; the replicated and native agents as subclasses of the AIOS
  ones with a model client of their own), `graph.py` (one `StateGraph`,
  a node per agent, a scripted router, `TurnContext` with the session
  token and the turn id, no checkpointer, no store), `runner.py` (the
  agents' process; every SDK request refused), `sandbox.py`
  (`sandbox-exec` profile and the FC6 probe).
- `benchmarks/shared_memory/langgraph_cell.py` and
  `MethodPipeline._run_langgraph`: the conditions `lg_shared_inhouse`,
  `lg_replicated_inhouse`, `lg_native_inhouse`; a trial's results carry
  a `runtime` record (the model configuration, the layer's call counts,
  the consumer's model request, what each writer stored), and the
  results file's `run_settings.runtime` the sandbox's probe and
  `LANGSMITH_TRACING`; `config_snapshot` is the layer's settings report.
- `benchmarks/shared_memory/second_runtime.py`: the rule and FC1 to
  FC11.
- Moved, not changed: the writers' prompts and response formats
  (`writer_formats.py`) and the reply parser
  (`cerebrum/utils/json_reply.py`); the agent-managed assistants' model
  call behind `_chat` (by default the same `llm_chat`).

**Code** (AIOS): `scripts/langgraph_settings.py` (the settings file
from the kernel's block after the AIOS cells' switches),
`scripts/run_second_runtime.sh` (the step 4 driver),
`scripts/run_pilot_v1_graphiti.sh` (`BACKEND=inhouse`, `JUDGE=none`,
`TAG`), and CI's `langgraph` backend job (Tier 1, on the stub, no
kernel: `tests/ci/test_langgraph_e2e.py`, with Cerebrum's LangGraph
tests), which runs the agents' process unsandboxed on Linux and records
so.

**Departures from the spec.**
- The model route: the kernel reaches Qwen through LiteLLM's Ollama
  route; `ChatOllama` uses Ollama's `/api/chat`. The prompts the two
  runtimes send differ in form; within LangGraph every locus sends the
  same (FC11).
- A trial's turns are three graph runs in the agents' process; the
  harness (the deployment) opens the session, sends the turns over the
  process's standard streams, and reads the cost and the counts from
  the layer's deployment socket.
- Benchmark v1 only: a v2 session input is refused by the LangGraph
  writers.

**The extension's schedule** (R2): `users_v1_schedule.json`,
`pilot_schedule.py --users 150`, the 30-user design in five blocks from
the same seed; SHA-256
`856337be36b0a3eb461b9a6d6f67b7afb7839336de9382b600400670283c3b8d`.
The 30-user file is unchanged (`f4f2c8fe…`).

### Review (rule 6)

One adversarial review of steps 2 and 3, before the frozen tag (16
findings). It found no behaviour change from the move (the moved code
differs from `manager.py`'s only in the logger reference, the same
object, and in replies wrapped by `MemoryResponse(**reply)` with the
same fields), and it reproduced the November cells' numbers with
`second_runtime.rule`. Fixed, each with a test that failed before:
- a cell run again after a failure reused the failed attempt's store
  and users: each attempt now has its own store and run id, and the
  AIOS reference cells a prefix new for every launch;
- FC7 and FC9 passed with nothing compared when the November reference
  was missing, and the rule read a missing cell as n = 0: the analysis
  now refuses an incomplete tree (`Incomplete`: a missing cell or user,
  or a failed trial), and FC7 and FC9 fail without a complete
  reference;
- FC9 compared four columns: it now reads `heterogeneity_report.rows`
  for both trees, equal on the columns the schedule and the settings
  decide (`missing`, the two leak counts, `block_format`,
  `threshold_used`, `top_k_own`, the agents with an aspect not
  applied, any raw-payload row), the same sign on each delta from the
  user's own H = 0 trial (`d_missing`, `d_facts`, `d_raw`,
  `d_after_threshold`, `d_after_cap`); the token delta, which follows
  the extracted text's length, is reported. This is FC9's operational
  reading, fixed before the functional check runs;
- FC5 counted a V2 alias's calls under the alias, and could read the
  counts before the background turn was counted: calls count to the
  canonical id, and the counts drain the turns first;
- the layer's background turn was released under the id as claimed,
  not as stamped: it is released under the stamped (canonical) id;
- the agents' socket served a call without a session: a deployed layer
  refuses it;
- FC6 counted any failure as the sandbox armed: it now needs both
  denials to be `PermissionError` and the model's server to answer
  outside the sandbox;
- FC4 read the harness's library version for the shared cells: it reads
  the layer process's own report;
- the replicated and native cells' backend usage of a V2 alias's ids
  was read from the harness's accumulator, not the agents' process's;
- the shared agents let an exception fail the trial where AIOS's kernel
  agents answer it as their result: they now do the same;
- the layer's store lacked the kernel's `chroma_inhouse` keys other
  than the path;
- native output written to file descriptor 1 could corrupt the agents'
  process's protocol stream;
- not reported though pre-registered: tokens, wall time (with the note
  that it is not comparable between LangGraph loci), shared − native's
  DiD, the leak rate per H.

Weakened, not fixed:
- **The boundary.** An agent in the agents' process can still make a
  call under another agent's name: the layer cannot tell the
  benchmark's three agents apart inside one process, as the AIOS kernel
  cannot tell them apart in the harness's. What the sandbox and the
  session requirement give is narrower than "The boundary" first said:
  no store, no model, no deployment socket, and no other user than the
  one whose trial is running. On CI's Linux runners there is no
  sandbox.
- **FC2** is the cell's refusal to start while a kernel answers, the
  driver's port check before each cell, and every SDK request raising
  in the agents' process; a refusal that an agent's code swallowed
  would show only as a missing reply.
- **The extension** (R2) has no driver yet: both drivers run
  `pilot_v1`. One is written only if the outcome is MIXED and the user
  says to run it.

**Verification** (rule 6's second pass), of the fixes above: ten
verified; errors found, so this is followed by a third pass, the last.
Its findings, fixed each with a test that fails without the fix:
- four fixes had no test though the list above said each had one
  (FC4's reading of the layer's version, the agents' process's backend
  usage, the reported measures, the AIOS prefix per launch): each has
  one now;
- the shared writer's caught error dropped the extraction's report, so
  FC5 would have expected no model call: the report is kept, and the
  writer's catch has a test of its own;
- a closed or unknown session's token still reached the model through
  `chat_json`: every agent call now needs an open session;
- an agent's caught exception is its answer (`Error: ...`), in the
  shared locus as in AIOS's kernel assistant, and such a trial would
  have counted as completed: the analysis now reads it as a failed
  trial, so its cell is incomplete and is run again whole;
- FC7 counted a failed November trial as covering its user: it no
  longer does.

**The third pass** (the last): no wrong value or bug; one claim wider
than the code: a shared writer's caught error (the layer raising after
a valid extraction) was not read as a failed trial, and a trial would
have been scored with that writer's row missing. The analysis now
reads the writers' outputs in the trial's runtime record too (with a
test). Not tested: the reset of a writer's last extraction between
runs. An errored November trial would still count in FC7 and FC9; the
November tree has none.

**Mutation testing** (once, on the final code; records in
`repo-artifacts/AIOS/mutation22/`): 95 hand-made mutants over the new
and moved code, 51 killed; of the 44 survivors, 36 touched behaviour no
test pinned. None was a bug in the code. Pinned since, each with a
test the mutant fails: the SDK refused even when the agents load its
API modules after the refusal (R01); the shared locus's variants
applied (R05); an exact zero tie at H = 0 (D03); a gap of exactly
+0.25 (D05); a private row from another agent as a leak (D10); extra
users (D01); FC4 without native versions (D15); FC9 at H = 2 only
(D17); FC11's different prompt (D18); a writer's error text in the
runtime record (P04); the retry's decoding (A09); token usage by kind
(O04); the replicated consumer's request (A08); the cell's refusal
while a kernel answers (C01); no turn without `auto_extract` (Y06); a
turn in its session's quota bucket (Y07); a failed injection reported
(Y10); the shared writer's other branches (A02, A03, A05); the
sandbox's write and hidden-path denials (X02, X04); the shared
latency and injection status (P02, P03); `path_for` (Q01); the stamp
before the background thread starts (H05); a bound write's
`params.user_id` (H13); a chat's alias (H14); a resumed driver's
skips (S02); the settings' context window and ablation block (L01,
L02); the stub's empty values and non-object input (W01, W02).
Equivalent: H25, O05, R02, G01, P01. Acceptable: Y11 (no v1 call sends
a session), R03 (a discarded trial's extra call), G02. Unpinned: Y13
(the cost read's record kinds; in-house has no backend LLM calls),
C03 (the cell's refusal of an unarmed sandbox; FC6 reads the probe),
C04 (closing the session after a trial).

## Result (Subtask 22, step 4)

The rule above is unchanged; this section reports the run. Code at the
frozen tag `neurips-subtask-22-code` (AIOS `bbb305f`, Cerebrum
`ae7c244`), Ollama 0.40.16, one server version and one set of model
digests over all 12 results files (the driver's check).

**The functional check** passed FC1 to FC11 on its first attempt
(2026-12-07, 22:59 to 23:10 EST; `repo-artifacts/Cerebrum/s22_functional/`).

**The six LangGraph cells and the six re-run AIOS cells** ran
2026-12-07 23:10 to 2026-12-08 02:02 EST, 360 trials, none failed and
none run again (`repo-artifacts/Cerebrum/s22_cells/`; the report is
`report.md` and `report.json` there).

**Outcome: REPRODUCED**, on both dimensions. Keyword score, shared −
replicated, LangGraph, mean [95% CI], n = 30 paired users:

| Dimension | H = 0 | H = 2 | H2 − H0 |
|---|---|---|---|
| Profile | +0.00 [+0.00, +0.00] | +0.53 [+0.05, +1.02] | +0.53 [+0.05, +1.02] |
| Integration | +0.00 [+0.00, +0.00] | +0.73 [+0.27, +1.19] | +0.73 [+0.27, +1.19] |

(a) holds (every user's H = 0 score is equal in the two loci, so the
interval is a point); (b) and (c) hold on Profile and on Integration;
(d) holds: the shared layer leaked in none of its 60 trials, and its
`memories_missing` rate at H = 2 is 0.53 against replicated's 0.87.
The Profile interval starts at +0.05: that dimension passes by a
small margin, and the outcome rests on Integration as much as it did
in AIOS.

**Beside it** (reported, not part of the outcome):
- The AIOS cells re-run the same day, kernel − replicated: H = 0
  +0.07 [−0.07, +0.20] on both; H = 2 Profile +0.57 [−0.12, +1.26],
  Integration +0.77 [+0.21, +1.33]; DiD Profile +0.50 [−0.16, +1.16],
  Integration +0.70 [+0.16, +1.24]. The rule would say REPRODUCED,
  through Integration only, as of the November cells (history: H = 2
  Integration +0.80 [+0.25, +1.35]).
- The LangGraph gap minus the AIOS gap, per user: H = 0 −0.07
  [−0.20, +0.07], H = 2 −0.03 [−0.48, +0.41] (Profile) and −0.03
  [−0.49, +0.42] (Integration). Not tested.
- Shared − native (LangGraph): H = 2 Profile +0.77 [+0.29, +1.24],
  Integration +0.87 [+0.42, +1.31]; H = 0 +0.23 [−0.38, +0.85] on
  both; DiD intervals include 0.
- H = 0 blocks byte-identical between shared and replicated: 30 of 30.
- Every user's `memories_missing` equals the re-run AIOS cell's and
  the November cell's of the same locus and H, in all six cells (16,
  26 and 23 of 30 at H = 2 in shared, replicated and native; none at
  H = 0), as pre-stated. Native leaked for users 5, 15 and 25 at
  H = 2 only (0.10), as pre-stated; replicated and shared never.
- Cell means (keyword; LangGraph, then re-run AIOS): at H = 0 shared
  2.97 / 3.07, replicated 2.97 / 3.00, native 2.73 / 3.20 on both
  dimensions; at H = 2 Profile shared 3.07 / 3.07, replicated 2.53 /
  2.50, native 2.30 / 2.60, Integration shared 2.60 / 2.63, replicated
  1.87 / 1.87, native 1.73 / 2.00. With the same block tokens in every
  matching cell, LangGraph's consumer prompts were 21 tokens shorter
  (the prompt's framing outside the block; not traced further) and its
  answers shorter at H = 0 (54 to 64 fewer completion tokens); at
  H = 2 equal in native and replicated (within 2) and 38 fewer in
  shared. Not tested.
- Wall time per trial 15 to 19 s on LangGraph, 15 to 22 s on the
  re-run AIOS cells (not comparable between loci; Qwen's speed varies
  with the laptop's heat, known issue 48).

**Run notes.** The driver's archive step was refused at the end: the
AIOS reference driver it calls inherited `ARCHIVE` and archived its
own half to the top of the run's archive first. The run itself was
not affected. Fixed (AIOS `877133a`, with a test); that copy, the same
bytes as `aios/` in the results, was set aside, and the whole run was
archived once. The analysis's judged scores dropped a judge of a
subset whole (a user without its record raised): it now scores a
judge over the users it scored (Cerebrum `0ab39ac`, with a test); no
keyword number and no part of the rule reads it.

**The judge's window** (R6; reported beside the rule, never in it;
`repo-artifacts/Cerebrum/s22_judge/`, its PROVENANCE): k = 1, after
the cells, through a kernel started for it; 2026-12-08 02:14 to 02:27
EST; about 2.42 USD (gpt-5.4 2.01 for 360 answers; Claude Sonnet 5.5
0.41 for 108, one Message Batch), against the 2.45 stated before it.
No answer failed. LLM score, shared − replicated (LangGraph) and
kernel − replicated (AIOS re-run):

| Judge, runtime, dimension | H = 0 | H = 2 | H2 − H0 |
|---|---|---|---|
| gpt-5.4, LangGraph, Profile (n = 30) | +0.03 [−0.15, +0.22] | +0.70 [+0.22, +1.18] | +0.67 [+0.14, +1.19] |
| gpt-5.4, LangGraph, Integration (n = 30) | +0.00 [−0.17, +0.17] | +0.77 [+0.33, +1.20] | +0.77 [+0.29, +1.24] |
| gpt-5.4, AIOS, Profile (n = 30) | −0.07 [−0.34, +0.21] | +0.73 [+0.16, +1.30] | +0.80 [+0.14, +1.46] |
| gpt-5.4, AIOS, Integration (n = 30) | −0.07 [−0.26, +0.13] | +0.77 [+0.20, +1.34] | +0.83 [+0.20, +1.46] |
| Sonnet 5.5, LangGraph, Profile (n = 9) | −0.11 [−0.37, +0.15] | +0.22 [−0.12, +0.56] | +0.33 [−0.05, +0.72] |
| Sonnet 5.5, LangGraph, Integration (n = 9) | −0.11 [−0.37, +0.15] | +0.56 [−0.00, +1.11] | +0.67 [+0.12, +1.21] |
| Sonnet 5.5, AIOS, Profile (n = 9) | +0.00 [+0.00, +0.00] | −0.22 [−0.73, +0.29] | −0.22 [−0.73, +0.29] |
| Sonnet 5.5, AIOS, Integration (n = 9) | +0.11 [−0.15, +0.37] | +0.33 [−0.44, +1.10] | +0.22 [−0.62, +1.06] |

The primary judge agrees with the keyword score in direction and size
on both runtimes. The second judge scores the grid's fixed subset, 9
users (4, 5, 15, 16, 20, 25, 26, 27, 28); on the same 9, gpt-5.4 gives
LangGraph +0.11 (Profile) and +0.33 (Integration) at H = 2 and AIOS
−0.33 and −0.22, so the subset's gaps are small under either judge:
the subset, not a disagreement between the judges, makes them small.
Nine users decide nothing here; the numbers are reported because R6
asked for both judges.

**What the paper may claim** is the list under "What the paper may and
may not claim from this run", "May claim", without change: the rule
says REPRODUCED, on Profile and Integration (AIOS's own cells pass on
Integration only). Within that list, the gap's size beside the re-run
AIOS cells is a description: the per-user difference of the two gaps
is −0.03 at H = 2 with an interval about ±0.45 wide, which does not
show the runtimes alike (not tested; "May not claim").
