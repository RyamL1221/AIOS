# Memory Provider Contract

What every memory backend implements, so that in-house, Mem0, Graphiti
and A-MEM plug into the kernel the same way. The kernel owns selection:
visibility, the user partition, dedupe, the relevance threshold and the
count cap all run in `MemoryManager.retrieve_for_agent`
(`docs/RETRIEVAL_PATH.md`). A provider stores and finds; it never decides
what an agent may see.

Code: `MemoryProvider` in `aios/memory/providers/base.py`. Tests:
`tests/modules/memory/test_provider_contract.py`, run against every
conforming provider.

## Methods

Every method takes the user scope explicitly. `None` means the
provider's default scope (`default_user_id`, usually `"default"`).

| Method | Returns | Rules |
|---|---|---|
| `add(note)` | memory id | Store `note.content` with `note_metadata(note)` (verbatim, except Mem0 with `infer`, which stores the facts it extracts). Raise `ProviderError` on failure. `note.metadata["user_id"]` is the scope. |
| `search(query_text, user_id, top_k)` | `list[Candidate]` | Up to `top_k` of the user's memories, closest first. Scored when `scored_search`. No visibility filter, no threshold. |
| `list(user_id, top_k)` | `list[Candidate]` | Up to `top_k` of the user's memories in storage order, `score=None`. |
| `get(memory_id, user_id)` | `Candidate` or `None` | One memory in the user's scope. |
| `update(memory_id, user_id, content, metadata)` | `bool` | Replace content when not `None`; merge `metadata` over the stored metadata; never remove a required key. `False` if missing. |
| `delete(memory_id, user_id)` | `bool` | `False` if missing. |
| `capabilities()` | `dict` | See below. |
| `update_metadata(memory_id, user_id, metadata)` | `bool` | Optional (Subtask 15). Merge `metadata` over the stored metadata and keep the content and its embedding: a supersession mark. The default goes through `update` with the content unchanged; in-house and Mem0 write the metadata alone, with no embedding call (Mem0: the full stored payload with the marks, through its vector store). `False` if missing. |
| `scrub_history(user_id, forms, deleted_ids, kept_ids)` | `dict` | Optional (Subtask 15). Remove forgotten forms from what the backend keeps besides its rows; returns `{messages, history}` counts, and `detached`, the rows it deleted besides its counts (`{memory_id, owner_agent}`; Graphiti: the facts attached to an entity a form names), which the library reports as deleted (reason `entity`, or the reason the row names: A-MEM's are `derived`, the notes whose derived text carries a form) or swept. The default keeps nothing and returns zeros. Mem0 deletes the user's stored messages that carry a form, in every agent's scope, and clears the text of the history records of `deleted_ids` and of `kept_ids`' records that carry one (`docs/DELETION_AND_SUPERSESSION.md`, Decision 3). |

`Candidate` is `(memory_id, content, metadata, score)`. `score` is a
similarity, higher is closer, or `None`. The kernel turns candidates into
rows with `Candidate.to_row()`; rows also repeat `keywords`, `tags`,
`category` and `timestamp` at the top level, as before the contract,
because SDK search returns them and the injected memory block prints
`timestamp`.

## Capabilities

| Key | Meaning |
|---|---|
| `scored_search` | `search` returns a float score on every row. |
| `semantic_search` | `search` ranks by meaning, not shared words. |
| `internal_llm` | The backend has its own LLM, whether or not the kernel uses it. |
| `native_sdk` | The backend is a third-party memory SDK. |

The contract tests check honesty: `scored_search` true means every
`search` row has a float score in [-1, 1], in descending order.

## Commit timing

`synchronous_commit` (class attribute, default `False`): `True` when a
write is durable once `add` returns. The write barrier is skipped for
such providers, since a wait would only add latency. The in-memory
provider sets it; Mem0, the Chroma in-house provider, Graphiti and
A-MEM do not.

## Required metadata

Every stored item carries `owner_agent`, `user_id`, `memory_type`,
`sharing_policy` and `created_at`. The library fills them before `add`
(`MemoryPipeline.write`, for the kernel and the replicated agents
alike): `owner_agent` is the writing agent (a different owner the write
names is replaced and logged, since Subtask 20b, G1), `user_id`
defaults to the writing agent, `sharing_policy` to `"private"`,
`memory_type` to `""` and `created_at` to the UTC time. A provider must
return all five from `get`, `list` and `search`; Mem0 replaces
`created_at` with its own time. The rules fail closed: a row whose
`owner_agent` is missing, empty or not a string is visible to nobody,
shared or not (Subtask 20b, G1; before, an ownerless row marked shared
was read by every agent), and one without the scope's `user_id` fails
the user partition, in a selection, a listing and a read, update or
delete by id (Subtask 20b, G5).

An update may not change `owner_agent`, `user_id` or `created_at`; the
kernel strips them from update metadata.

## No visibility in providers

The visibility rule (`aios/memory/visibility.py`, `apply_sharing_filter`)
is applied by the kernel only. No provider imports it; a contract test
checks that agent B's private memory comes back from `search`, and that
`retrieve_for_agent` removes it for agent A. `retrieve_memory_raw` goes
through `retrieve_for_agent` too.

## Embedding model

`memory.embedding` (`provider`, `model`, `dimension`, `ollama_base_url`)
pins one model for every backend: `aios/memory/embedding.py`. Mem0's
embedder config is built from it (`mem0.embedder` is ignored with a
warning), and the Chroma provider embeds with the same Ollama call Mem0
makes (`Client.embed`). A vector of the wrong length fails the write. The
block is reported by `/memory/config`, so every results file records it
in `config_snapshot`. Default: `ollama` / `nomic-embed-text` / 768.
Changing the model needs fresh stores; the Chroma provider refuses a
collection created with a different model.

## Threshold

With scored search, `relevance_threshold` applies for the first time:
rows scoring below it are dropped before the sort and cap. The default is
0.0, which ranks and drops nothing, so `kernel_shared` selects what it
selected before scores existed. The Subtask 19 ablation varies it.
Diagnostics report `scores_present` and `threshold_used` (`None` when no
row was scored).

## Providers

| Provider | Config name | Conforms | scored | semantic | internal LLM | native SDK |
|---|---|---|---|---|---|---|
| `ChromaInHouseProvider` | `in-house` | yes | yes | yes | no | no |
| `Mem0Provider` | `mem0` | yes | yes | yes | yes | yes |
| `InHouseProvider` (dict, tests only) | `in-memory` | yes | yes | no | no | no |
| `GraphitiProvider` | `graphiti` | yes | no | yes | yes | yes |
| `AMemProvider` | `amem` | yes | yes | yes | yes | yes |

### In-house (Chroma)

`aios/memory/providers/chroma_inhouse.py`. One persistent Chroma
collection per user (`memory.chroma_inhouse.path`, default
`.aios_state/chroma_inhouse`), named with the user id and a hash of it,
in cosine space, so the score is `1 - distance`. Content is stored
verbatim; there is no extraction and no LLM. Scalar metadata is stored as
Chroma metadata so `where` filters work, and the whole dict as JSON so
lists round-trip.

### Mem0

Kernel mode keeps one Mem0 store per user. Since Subtask 9
(`memory.mem0.infer: true`) Mem0 extracts facts from each write with its
internal LLM, pinned to `memory.backend_llm` (Azure gpt-4o through
LiteLLM), exactly as the native and replicated agents' Mem0 does: the
writer is passed as `agent_id`, and a conversation turn goes in as a user
and an assistant message. One write can become several fact rows, each
with the full metadata (Mem0 copies the metadata dict to every fact;
`tests/modules/memory/test_mem0_infer.py`, and a 5-user live check with
`scripts/check_fact_metadata.py`); `add` returns the first fact's id,
or `""` when Mem0 extracted nothing. The assistant model no longer
replaces this LLM (`sync_llm_from_query` is a no-op). `infer: false`
stores verbatim, as before.
`list` is `get_all`. `search` queries the user's Chroma collection through
Mem0's own vector store and embedder, and converts the raw distance to a
cosine similarity (`1 - d/2`: Mem0's collections use Chroma's default
squared L2, and the pinned model returns unit vectors).

It does not use Mem0's `search()`. Mem0 2.0's Chroma adapter (2.0.0,
and the pinned 2.0.2) puts the raw distance in the `score` field, and
`score_and_rank` treats that as a similarity, sorts it high to low and
keeps the top k. As installed, the fused score is the distance alone:
Chroma has no keyword search, so no BM25, and without Mem0's `[nlp]`
extra no entity boost (`NATIVE_USAGE.md`, "Install"). The fused score
is clamped at 1.0, so every row at
cosine 0.5 or below (distance 1 or more) ties at 1.0 and keeps Chroma's
nearest-first order, and the rows above 0.5, the relevant ones, follow
from the least similar up. `threshold` (default 0.1) drops the closest
matches, whose distance is below it (cosine above 0.95). Measured on a
real store with the pinned model: the most relevant of four memories
ranked last, at 0.647, and two unrelated ones ranked first, at 1.0.
With k or more rows at cosine 0.5 or below, the top-k cut drops every
row above it: in the benchmark v2 functional check, 1,024 of the 1,030
rows native Mem0 injected scored exactly 1.0, and the other 6 (cosine
0.50 to 0.53) came after them in their blocks.

Why the kernel used `get_all` until Subtask 5: on 2026-06-28 commit
`7793943` set Mem0's search `threshold` to 0.0 after retrieval counts fell
as the store grew (`results/paper_mem0_default_30_await_fix/ANALYSIS.md` in that commit, since removed: 2
results at 8 stored memories, 0 in 14 of 30 trials); the analysis blamed
`score_and_rank`. The same day `3ceea6c` switched retrieval to `get_all`
and changed the tests to match, and also set `infer=False`, because with
`infer=True` Mem0's fact extraction deduplicated writes and stored
nothing while `add()` reported success. Neither commit tested
`threshold=0.0` on its own, and the write loss alone explains a retrieved
count that falls as the store grows. With the inverted score above, a
search could not have been trusted either way.

Native mode (Subtask 6) is Mem0 used as shipped, so it calls Mem0's own
`search()` and keeps its scores, bugs included.

### Graphiti

Since Subtask 16, replacing the Zep Cloud provider (`zep.py`, removed:
Zep stored text only, so the required metadata was lost and its rows
failed the user partition and the visibility rule). Graphiti, Zep's
open-source temporal knowledge graph on Neo4j, extracts facts from every
write with `memory.backend_llm`; a row is one fact as one write claims
it, with that write's metadata from a sidecar on its episode. `search`
is Graphiti's own `search()`, unscored, so `scored_search` is false.
The design, what deleting an episode leaves and the forget's scrub are
in `GRAPHITI_BACKEND.md`. The contract tests run it on the local Neo4j
with a scripted LLM that makes each write one fact worded as the write,
as Mem0's run with extraction off.

### A-MEM

Since Subtask 17. A-MEM (WujiangXu/A-mem-sys, pinned by commit) keeps
each write as a note in the user's store, an `AgenticMemorySystem` of
the process with its own Chroma collection; its LLM
(`memory.backend_llm`) generates the note's keywords, context and tags
and rewrites its neighbours' tags and context ("evolution"). The content
is stored verbatim, a row is a note, and our metadata is the note's
`category` (as JSON), which nothing in A-MEM writes after the write.
`search` is A-MEM's `search()` (the README's first search, and the
native condition's), in its order, each hit with a similarity from its
squared L2 distance (`1 - d/2`); `scored_search` is true.
`scrub_history` deletes the notes whose derived text carries a form and
reports them as `detached` with the reason `derived`. The design is in
`AMEM_BACKEND.md`. The contract tests run A-MEM's own code with a
scripted LLM on the pinned embedder.

## Adding a provider

Subclass `MemoryProvider`, implement every abstract method, register it
in `ProviderFactory.PROVIDERS`, add its config block to `config.yaml`
and `config.yaml.example`, and add it to the `provider` fixture of
`test_provider_contract.py`. Add its name to `PERSONALIZATION_PROVIDERS`
in `runtime/launch.py`, so the kernel gives it the context injector and
the conversation extractor: since Subtask 17 a test
(`tests/environment/test_kernel_log_secrets.py`) requires every provider
the factory offers but `in-memory` there.
