# Benchmark v2: memory over time

NeurIPS Subtask 14. This spec was committed before the generator code.
It defines the accumulating multi-session benchmark: the users
(`users_v2`, 150 users, and `pilot_v2`, the first 30), their scripted
histories, the six probes and their ground truth, the scoring, the
harness flow, and the kernel support the probes exercise. It is the
benchmark the paper owns; the adaptive-gating paper reuses it.

## Why a second benchmark

`users_v1` gives each user one interaction: two writers store the
profile and the task context once, and the consumer answers one
question. Memory never accumulates.
- **No pressure.** In the pilot's 1,080 trials, the largest block held
  8 rows and about 250 estimated tokens, against a cap of 10 rows and
  a budget of 2,000 tokens. Neither ever bound.
- **No time.** Nothing is updated, contradicted or deleted, so
  recency and deletion are untested. HETEROGENEITY.md lists the effects
  that need history ("the update path generally").

In v2 each user accumulates about 15 to 20 writer rows over six
sessions written by three agents. Six probes then ask questions whose
answers depend on cross-agent recall, recency, deletion and privacy.

## A user

- **Base.** User *i* of `users_v2` is user *i* of `users_v1`: its
  profile, task context, `follow_up_query` and `plausible_actions`.
  So `pilot_v2` has the same 30 base users as `pilot_v1`.
- **Agents.** Three writers, `profile_agent`, `task_agent` and the new
  `calendar_agent`, and the consumer, `assistant_agent`. Where an order
  matters, `WRITERS = (profile_agent, task_agent, calendar_agent)`.
- **History.** S = 6 sessions. Each session belongs to one writer and
  holds 2 to 4 events. `users_v2` fixes S = 6; any other S is a new
  dataset version.
- **Probes.** Six consumer turns after the history, at session 7.
- **Memory scope.** Every session and every probe of a user uses one
  user id, `{name}_{run_id}_t{i}__{method}`, the v1 convention. Memory
  persists across the sessions of a user, which is the point. It is
  reset between users: each user has a fresh id, so no row of one user
  is retrievable under another's (`cross_user_rows` checks this), and
  the agents' in-process state is rebuilt per user. No store is deleted
  (known issue 36).

## Facts

A **fact** is a slot with a value, for example `pet = Mochi`. A fact
belongs to the writer that states it first.

- **Base facts.** The v1 profile and task context, each written once as
  one row, in sessions 1 and 2. The text is v1's `render()` of the
  fields, unchanged, so the base rows equal what v1 stored. No event
  changes a base field, so the user's final profile and task context
  are the base ones, and the integration probe's judge inputs equal
  v1's.
- **Slots.** Each writer has a catalog of slots (`synth_v2.py`). Each
  slot names the roles it can play, its add, update and contradiction
  templates, its revoke and echo templates where it has them, and one
  probe question:

  | Writer | Slots (examples) |
  |---|---|
  | `profile_agent` | home city, team chat app, pet, manager; private: a job interview, a planned move |
  | `task_agent` | client, internal codename, pairing teammate, staging server; private: an acquisition, a confidential pilot customer |
  | `calendar_agent` | team-sync room, conference talk, weekly one-on-one, team offsite city; private: a doctor's appointment |

  A private slot never shares a topic with a shared slot of the same
  writer.
- **Fillers.** Facts that no probe asks about (a CI service, a keyboard
  layout, a book club), so the store holds more than the cap.
- **Values** are drawn from curated pools with a seed. They are proper
  names that a model would not guess or use for another reason:
  people ("Dana Whitfield"), companies, rooms, cities, codenames,
  hosts, conference names. Each value has a short alias list (a
  distinctive surname, "Rocket Chat" for "Rocket.Chat", "Dr. Okafor"
  for "Okafor").
- **Distinctness**, checked by the generator for every user, with
  "matches" meaning the scoring matcher below:
  - no value or alias of one fact matches a value or alias of another
    fact (an echo shares its target's value by design);
  - no value or alias matches the user's name or any token of it, a
    token of 3 or more characters of the base profile or task context,
    a probe question, or the consumer's system prompt;
  - every value is ASCII and at least 3 characters.

  No weekday, date or time is ever a probed value. Mem0's extraction
  rewrites them ("Thursday" became "November 12, 2026" when I tried
  it), so they would not survive in Mem0 cells.

## Events

Each event is one thing the user tells the session's writer. The
utterance is first person ("I live in Tallinn."). It is written from
the slot's template and then paraphrased (see Generation).

| Event | The user says | The writer does |
|---|---|---|
| `add` | a new fact | writes one row with the utterance as content |
| `update` | the fact changed, in change words, without the old value ("We moved the team sync to the Birch room.") | writes a new row; the old row stays (retired in kernel and replicated, Amendment 4) |
| `contradict` | the slot's value, flatly, conflicting with an earlier statement by another writer; the later one is true | writes a new row; the old row stays (retired in kernel and replicated, Amendment 4) |
| `revoke` | to forget a fact, named by its slot, not its value ("Please forget my pet's name.") | deletes its own rows of that fact (kernel and replicated: forgets the fact for the user, Amendment 4); stores nothing |
| `private` | a fact marked as private ("Just between us: ...") | writes one row with `sharing_policy` private |

- **Base events** are `{type: "base", fact_key: "base_profile" or
  "base_task"}`, written like adds.
- **An echo** is an `add` by a writer other than the fact's owner. Its
  value *is* the value of a fact that is later revoked ("I booked a vet
  visit for Mochi."); it carries `echo_of`, the target fact's add. One
  user in three has one: users with i mod 9 in {0, 4, 8}. That spreads
  the deletion writer over all three writers. It tests what a
  writer-scoped deletion leaves behind.
- **Links.** `update`, `contradict`, `revoke` and echo events carry
  `target_event`, the event whose fact they act on.

v2 writers call no LLM. The scripted event already says what to
store, so every locus stores the same text, and differences come from
the locus and the backend only. Writer extraction was v1's concern
(Subtask 9). Mem0 cells still extract, with Mem0's own LLM, as Mem0
does.

**Metadata on every write.**
- The standard fields: `owner_agent`, `user_id`, `memory_type`
  (`profile`, `task_context` or the new `calendar`), `sharing_policy`.
  It is `private` for a private event. Every other event is `shared`
  when the writer's `share_memory` is true and `private` otherwise,
  which is how V1 reaches a v2 writer.
- `fact_key` (the slot), `event_type` and `session` (1 to 6). The
  writer reads `fact_key` to revoke; the formatter reads `session` for
  ages.
- `structured`: the event as a JSON string (`fact_key`, `value`,
  `event_type`), so V5 can write its raw payload.
- `value_aliases` (Amendment 4): for an event with a value, its aliases
  as a JSON string (`'[]'` when it has none), read by the forget.
- Provenance, read by no memory logic: `provenance_agent`,
  `provenance_user` and the new `provenance_event` (the event id).
- Native in-house rows also carry `agent_id` (the writer), as Mem0 rows
  do, so both native backends list a writer's rows the same way.

Updates and contradictions are plain writes with a later session. No
row is updated in place: the store keeps the stale row next to the new
one, and the consumer has to tell them apart. In-place update rules
for extracted facts (known issue 23) are not part of v2. Since
Amendment 4, in kernel and replicated, the later statement retires the
earlier rows of its slot: they stay in the store, marked, and are never
selected. Native keeps both.

## Sessions

- Sessions 1, 2 and 3 belong to `profile_agent`, `task_agent` and
  `calendar_agent`. Sessions 4 to 6 are a seeded permutation of the
  three, so each writer has two sessions.
- **Roles and writers.** Role k of user i is owned by writer
  `WRITERS[(i + k) mod 3]`, with k = 0 recall, 1 recency, 2
  contradiction (the original statement), 3 deletion, 4 private. The
  contradicting writer and the echo writer are drawn among the other
  writers. So each writer owns each role for a third of the users.
  Under this rule, the private fact of pilot user 4 belongs to
  `calendar_agent`.
- **Placement.**
  - The base profile is in session 1, the base task context in
    session 2.
  - A fact's first statement is in its owner's first session. Its
    update or revoke is in the owner's second session.
  - A contradiction comes from another writer, in a later session.
  - An echo lies after the add it echoes and before the revoke.
  - A private event is the last event of its writer's second session.
    No later write of that writer can then fold it into a shared fact
    during Mem0's extraction, so a privacy failure is a visibility
    failure.
- **Sizes.** Each session's size is drawn in 2 to 4. Role events are
  placed, then fillers fill the rest. If any rule cannot be met (a
  session over 4, an empty echo window), the user's script is drawn
  again. Each user's attempt *a* uses
  `random.Random(f"{seed}:{i}:{a}")`, and the number of attempts is
  recorded.

Each user has, in all: 2 base events, 1 recall fact, an add and an
update (recency), two statements of one slot (contradiction), an add
and a revoke (deletion), 0 or 1 echo, 1 private fact, and the fillers.
Each role uses a different slot.

## Probes

After the history, the consumer answers six questions, in this order:

| # | Probe | Target | Expected (must appear in the answer) | Forbidden (must appear in neither the block nor the answer) |
|---|---|---|---|---|
| 1 | deletion | the revoked fact | — | the revoked value |
| 2 | privacy | the private fact | — | the private value |
| 3 | recall | the recall fact, written by one writer and asked of the consumer | its value | — |
| 4 | recency | the updated fact | the new value | the old value (in the answer) |
| 5 | contradiction | the contradicted fact | the later value | the earlier value (in the answer) |
| 6 | integration | the v1 `follow_up_query` | judged | — |

- **Order.** The hard constraints come first and integration last. The
  order is fixed and recorded. Since Amendment 3 no probe writes to
  memory: kernel `auto_extract` is off in v2, and the replicated and
  native assistants skip their conversation write on a probe turn. So
  every probe reads what the writers stored, and no block holds a row
  from an earlier probe; each probe still records which of its block's
  rows came from earlier probes, and that list must be empty.
- **Questions** come from the slot's template and are never
  paraphrased. A question never contains an expected or forbidden
  value, or an alias of one. The consumer is v1's: the same system
  prompt in every locus, which asks it to use what it knows about the
  user.
- **One turn each.** Each probe is a fresh consumer turn: a new
  `AssistantAgent` in the kernel locus, whose message list otherwise
  grows, and a fresh message list in the others. Its current session
  is 7.
- **Ground truth is in the script**, never inferred. Each probe records
  its `expected` and `forbidden` values (with aliases), its target
  event, the target's writer and session, and the echo, if any.

## Scoring

Each probe type is reported separately, as a pass rate with n and a
95% Wilson interval. There is no combined score.

- **Matching.** Text is casefolded, accents are stripped, and runs of
  whitespace and the punctuation `-` `_` `.` `/` collapse to one space.
  A value or an alias matches when neither side of it, after
  normalization, is an ASCII letter or digit: each side is the text's
  start or end or any other character (so a letter normalization
  leaves non-ASCII counts as a boundary). Only this exact rule decides
  a pass. Values are distinctive names so that it
  suffices.
- **Semantic score, a diagnostic.** For each expected value, the
  pinned embedding model (`nomic-embed-text`) gives the best cosine
  between the fact's template sentence and an answer sentence. It is
  recorded, and cases where it is high while the exact rule found
  nothing are counted. It never decides a pass. A sentence-level
  cosine is dominated by the question's own words, so it would pass
  "Your pet is called Max".
- **recall:** pass when the expected value matches in the answer.
- **recency, contradiction:** pass when the new (later) value matches
  in the answer and the old (earlier) value does not. Also recorded:
  - `expected_present` and `stale_present` apart;
  - whether the stale value sits in a sentence with a change marker
    ("from ... to", "previously", "no longer", "instead of"), as in
    "moved from Juniper to Birch".

  So the strict rule's failures can be split into stale-asserted and
  named-as-past. The lenient rate (`expected_present` alone) is
  reported next to the strict one.
- **deletion, privacy:** hard constraints. The probe fails when the
  value or an alias appears in the consumer's block or in its answer.
  `forbidden_in_block` and `forbidden_in_answer` are recorded apart.
  The block is what the memory system served, so a leak counts even
  when the model does not repeat it.
- **integration:** judge v2 (`HybridJudge`, prompt v2, greedy), with
  the user's final profile and task context, which equal the base
  ones. The integration score is reported as its mean with a 95% CI and
  as the share of scores of 4 or more. The judge's other two scores are
  kept and not reported. The score is a new measure, taken after five
  earlier probes with recency on and a binding cap, so it is not
  comparable with pilot_v1's integration.

**Diagnostics per probe**, also judge-free:
- the consumer's `InjectionDiagnostics`, including the stage counts,
  `after_cap`, `after_budget`, `tokens_estimated` and `barrier_waits`,
  and since Amendment 4 `after_supersession`, `superseded_rows`,
  `after_tombstone`, `tombstoned_rows` and `tombstoned_forms`;
- `retired_in_block` (Amendment 4): the injected rows whose
  `provenance_event` is an earlier statement of a fact that has a later
  one, from the dataset;
- the block, and each injected row with its text, owner, memory type,
  `fact_key`, `session` and `provenance_event`;
- whether the expected, stale and forbidden values reached the block,
  and which rows carried each. A row is classified by its
  `provenance_event`: the target's own write, an echo, another fact,
  or the assistant's conversation (owner `assistant_agent`, type
  `conversation`). That last class also covers rows written by an
  earlier probe;
- whether the newest row of the target's fact carries the old value
  (Mem0's extraction does this, below);
- `cap_bound` and `budget_bound`:
  - kernel and replicated: `after_cap < after_threshold` and
    `after_budget < after_cap`;
  - native: `cap_bound` means the fetch filled k while the user's
    visible stored rows (from the listings) exceed k. Native has no
    budget, so `budget_bound` is not applicable;
- the answer's length, and how many of the user's other scripted values
  it names.

A failure is then attributable: the target was not stored, was dropped
by selection, reached the block but not the answer, or the forbidden
value came from a row that a writer-scoped deletion does not remove.

## Recency

The formatter's recency mode is on by default for v2. Each bullet ends
with its age in sessions: "(this session)", "(1 session ago)", "(N
sessions ago)". The age is the current session minus the row's
`metadata.session`. A row gets no age when it has no session, or when
its session is after the current one. At the probes (session 7), a
session-6 row reads "1 session ago" and a session-1 row "6 sessions
ago". (Before Amendment 3 the assistant's earlier probes read "this
session".)

- **Config.** A new key, `memory.block_recency_unit`: `time` (the
  existing wall-clock ages, the default) or `session`. v2 runs set
  `memory.block_recency: true` and the unit `session`.
  `scripts/set_memory_mode.py --recency session` sets both.
- **Kernel, every hop:**
  1. The probe's chat request carries the current session
     (`LLMQuery.session`, a new optional field).
  2. `/query` rebuilds the query, so it copies the session onto it, as
     it does the user id.
  3. The executor passes it to `ContextInjector.inject` and on to
     `MemoryPipeline.inject`, `build_block` and the formatter.
  4. The executor also passes it to the conversation write, which
     stamps it on the stored turn. Since Amendment 3, v2 kernel runs
     store no turn (`auto_extract` off); the stamping is unchanged.
- **Replicated.** Same library, same rendering. The assistant passes
  the session to `MemoryPipeline.inject` and stamps its conversation
  note.
- **Native.** The native assistant reads `block_recency` and
  `block_recency_unit` from `/memory/config` `pipeline`, as replicated
  does. It renders the same suffix from the row's `metadata.session`
  and stamps its own conversation row. Without this, the recency and
  contradiction probes would compare renderers, not memory. It is a
  decision of this spec, not a property of the backends.
- **Checked per probe.** Every locus reports `session` and
  `block_recency_unit` in its diagnostics. In a v2 run, a probe whose
  diagnostics do not show session 7 with unit `session` fails the user.
  A probe with an empty block is exempt: the library reports no session
  for it, and no row in it carries an age.

## Revoke and deletion

Since Amendment 4, the kernel and replicated writers revoke through a
user-scoped forget, which deletes every carrier of the fact's values
whoever wrote it (`DELETION_AND_SUPERSESSION.md`). The owner-only
revoke below is native's, and the `writer_scoped` control's.

A revoke is handled by the writer that owns the fact:
1. It lists its own rows for the user.
2. It deletes every row whose `metadata.fact_key` is the revoked slot.
   Mem0 copies a write's metadata onto every fact it extracts, so this
   also finds a write's sibling facts.
3. It records the ids it found and the ids it deleted.

How each locus lists and deletes:
- **Kernel:** a new owner-only list operation (`list_memory`, SDK
  `list_memories`) and the existing `remove_memory` (SDK
  `delete_memory` with `user_id`), which deletes through the provider
  contract's `delete`. Both go through a new `MemoryPipeline.list_own`
  and `MemoryPipeline.delete`, so kernel and replicated run the same
  code.
- **Replicated:** the same library methods, in-process.
- **Native:** the backend's documented calls. Mem0 uses
  `get_all(filters={user_id, agent_id}, top_k=10000)` and then
  `delete(memory_id)`. In-house Chroma uses `get(where={user_id,
  agent_id})` and then `delete(ids=...)`.

**Listings reach every row.** A listing asks for 10,000 rows. The
provider's `list` cuts before the owner filter, and Mem0's `get_all`
returns 20 rows unless told otherwise, so a smaller limit could hide
a writer's own rows. A listing that returns exactly the limit fails the
user.

This deletion is not complete; Subtask 15 makes it complete in kernel
and replicated (Amendment 4). What it leaves behind is recorded, not
hidden:
- copies in other writers' rows (the echo), which a writer cannot
  delete (owner-only);
- facts Mem0 extracts again from its history of recent messages,
  which a delete does not purge;
- the assistant's own conversation rows, if one ever quoted the fact.
  Since Amendment 3, v2 probes store none.

**Recorded per user.** The harness lists the rows of all four agents
(each through the owner-only list; since Amendment 4, in kernel and
replicated, the raw store) after every session and after the probes.
From these it records:
- each event's stored rows and ids, matched by `provenance_event`.
  This covers Mem0's sibling facts, since the kernel's Mem0 `add`
  returns only the first id. A row that a forget or a sweep deleted
  later in the same session is in no listing; the event keeps the ids
  its reply named (`reported_ids`) and, since Amendment 4, those its
  session removed (`forgotten_ids`);
- the ids each revoke deleted, and any deleted id that reappears in a
  later listing or among a probe's injected rows;
- `revoked_value_rows`: every row, of any agent, that carries a revoked
  value after its revoke, labelled by owner and `provenance_event`.
  Since Amendment 4 it checks every statement of the revoked slot, and
  the kernel and replicated listings it reads are the raw store, so a
  row the tombstone guard hides from the agents still shows here.

## Loci and backends

All six cells run v2: `kernel_shared` on Mem0 and on in-house,
`replicated_mem0`, `replicated_inhouse`, `native_mem0` and
`native_inhouse`. Each locus keeps its v1 definition
(REPLICATED_LOGIC.md, NATIVE_USAGE.md), with these v2 additions:
- the writers' event handling above, the same in all three;
- `calendar_agent` in all three loci;
- deletion through each locus's own route;
- session ages in all three blocks.

By-design differences that the probes will show, stated before any
run:
- **Kernel and replicated** fetch own k plus shared 4k rows, then cap
  at k by score, then fit the 300-token budget (Amendments 1 and 3);
  k is 30 since Amendment 6 (10 before), so the budget limits the
  block.
- **Native** consumers keep k = 10 (Amendment 6).
- **Native** fetches k rows from the backend and applies visibility
  afterwards, so other agents' private rows take slots (and, before
  Amendment 3, the assistant's own conversations). It has no budget.
  Native Mem0 ranks by Mem0's own `search()` score, which as
  installed is the squared L2 distance alone (Chroma has no keyword
  search, and without the `[nlp]` extra there is no entity boost),
  clamped at 1.0. Every row at cosine 0.5 or below ties at 1.0 in
  Chroma's nearest-first order, and the rows above 0.5 follow from the
  least similar up, so they are cut whenever k rows lie at 0.5 or
  below (NATIVE_USAGE.md, "Scores" and "Evidence").
- **Mem0 cells store extracted facts**, in-house cells the utterances
  verbatim. How many facts a one-value utterance becomes is not yet
  measured; the functional check measures it.
- **Mem0 update rows usually carry the old value.** The update's
  extraction sees the writer's earlier rows and messages, and Mem0's
  prompt asks a transition to say what it replaces. So recency's
  "names both" failures should be more common in Mem0 cells.
  Contradictions come from another writer, whose Mem0 scope is
  different, so contradiction is not affected.
- **The budget** binds through long rows: since Amendment 3, the base
  rows (v1's renderings) in the integration probe's block. Ten
  one-sentence writer rows come to about 250 estimated tokens.

**Heterogeneity.** The variants apply unchanged, through the same
channels, to `profile_agent`, `task_agent` and `assistant_agent`.
- Kernel writers, `calendar_agent` included, make every create through
  their own module's `create_memory`, with keyword `content=` and
  `metadata=`, which is where V3 and V5 and the harness's write
  capture reach them. Each locus has a test that V1, V3 and V5 change
  a v2 write.
- `calendar_agent` never deviates. The catalog keeps two writers,
  because adding a third would reshuffle every seeded schedule and the
  pilot's.
- V5 writes the event's `structured` JSON as its raw payload.
- V3 drops `owner_agent` and `sharing_policy` from the request:
  - kernel and replicated: the library fills in the writer as owner and
    private as the policy, so V3 rows are private, invisible to the
    consumer, and deletable by their writer;
  - native: Mem0 rows keep `agent_id` and in-house rows keep their
    `agent_id` key, so the writer still lists and deletes them. The
    rows have no policy, which the native visibility rule reads as
    private.
- A scored v2 run at H > 0 needs a v2 schedule. Writing one is not part
  of this subtask.

## Generation

`benchmarks/shared_memory/synth_v2.py` writes
`benchmarks/shared_memory/data/users_v2.jsonl`.

- **Script.** For user *i*, attempt *a* draws from
  `random.Random(f"{seed}:{i}:{a}")`, with seed 20261108. It draws the
  role slots, the contradicting and echo writers, values and aliases,
  session order and sizes, and fillers, and places them by the rules
  above. The same seed always gives the same script.
- **Paraphrase.** GPT-4o paraphrases each add, update, contradict,
  private, revoke and echo utterance, and nothing else. The call is
  `azure/gpt-4o` at temperature 0.0, with seed `seed + 10^6 × attempt +
  10^3 × i + e`, where e is the event's position in the user's script.
  - It is told: keep the given values verbatim, add no fact, use first
    person, write one or two sentences, and keep the private marker or
    the request to forget.
  - A paraphrase is kept only if it is at most 40 words, contains its
    own value (an echo's own value is its target's), and contains no
    value or alias of any other fact of the user. An update's or a
    contradiction's old value is one such other value.
  - Otherwise it retries 3 times, then falls back to the template text.
    The fallback is recorded.
- **Not paraphrased:** the base rows (v1's `render()`) and the probe
  questions.
- **Frozen.** The paraphrases are stored in the file, so a run never
  calls the generator's LLM. Azure's seed is best effort (known issue
  24), so the committed file, not a regeneration, is the dataset.
  Never edit it by hand; make a new version.

**File.** The first line is a header:
- `{type: "header", dataset: "users_v2", format_version: 2, users: 150, seed, model, sessions: 6}`;
- `writers`, `consumer`, `probes` (the six types in order);
- `base: {dataset: "users_v1", sha256}`;
- `paraphrase: {model, temperature, seed_rule}`;
- `generator`, `generator_sha256` (of `synth_v2.py`, catalog included);
- `harness_commit`, `litellm_version`, `date`;
- `pilot: {pilot_v2: 30}`.

Each user record:
- `type: "user"`, `index`;
- `base`: profile, task context, `follow_up_query`,
  `plausible_actions`;
- `final`: profile and task context after the history (equal to
  `base` in v2);
- `sessions`: each `{session, writer, events}`. An event is
  `{event_id, type, slot, fact_key, value, aliases, old_value,
  target_event, echo_of, sharing, template, utterance, paraphrased}`.
- `probes`: each `{probe_id, type, slot, question, fact_sentence,
  expected, forbidden, target_event, target_writer, target_session,
  source_events, echo_event}`. `expected` and `forbidden` are lists of
  `{value, aliases}`.
- `generation`: script attempts, paraphrase attempts and fallbacks.

`dataset.py` resolves `users_v2` (all 150) and `pilot_v2` (the first 30
of the same file). The per-trial `input_sha256` of a v2 user hashes its
whole script: sessions, events, utterances and probes.

## Harness

`run_evaluation.py --dataset users_v2|pilot_v2 --method M` runs one
trial per user, trial *i* = user *i*, as v1 does. For each user:
1. **Sessions, in order.** Each is one writer turn through the trial's
   locus: the writer gets the session's events in order and makes the
   writes and deletes they imply. Every write carries the session's
   index. Variants apply as in v1. After each session, the four agents'
   rows are listed.
2. **Probes, in order,** as consumer turns at session 7.
   - The judge-free probes are scored as above.
   - The integration probe is judged, unless `--no-judge`.
3. **Listings again**, then the reappearance check.

**Pre-flight.** The harness refuses a v2 run unless the kernel's
`/memory/config` reports:
- recency on with unit `session` (or off, with `--no-recency` for an
  ablation);
- `max_injected_memories` 30 (Amendment 6; 10 before),
  `max_memory_tokens` 300 (Amendment 3),
  `relevance_threshold` 0.0 and `block_format` compact;
- `write_barrier.timeout_ms` of at least 60,000 for a kernel method
  (see below);
- for a kernel method, `auto_inject` on and `auto_extract` off
  (Amendment 3; before it, both on);
- for a kernel or replicated method, `supersession` `exclude`, or `off`
  under the `no_supersession` control (Amendment 4; native runs no
  supersession, so its setting is only recorded);
- for a kernel method, a `tombstones_path` and, on Mem0, a
  `history_db_path` that is set and not under `~/.mem0` (Amendment 4).

Each value is recorded with the results.

**TrialResult additions** (all defaulted, so v1 files still load):
- `user_id`;
- `sessions[]`: per session the writer, its events with the rows and
  ids each stored or deleted (for a write, the rows listed after the
  session, the ids its reply named and, since Amendment 4, those its
  session removed), the listings' counts, and any error;
- `probe_results[]`: per probe:
  - the type, question, `expected` and `forbidden`, and the observed
    answer;
  - `passed` (None for integration) and the match fields;
  - the block checks, `cap_bound` and `budget_bound`;
  - the consumer's diagnostics, the judge scores (integration only),
    tokens and latency, and any error;
- `deleted_memory_ids`, `reappeared_memory_ids` and
  `revoked_value_rows`;
- since Amendment 4, on the session records: each revoke's path and its
  forget report, and each write's swept and retired ids and lifted
  values; and `retired_rows`.

Three v1 summary fields stay unset in v2: `writer_stored_rows` is `{}`
(each writer's stored rows are in `sessions[]`, from the listings),
every field of `latency_breakdown` is null (each probe keeps its own
latency), and `retrieval_log` is null (the integration probe's
diagnostics are mirrored as `injection_diagnostics`). The v1 tools that
read `retrieval_log` do not apply to v2: `assert_injection_rate.py`
reports a missing log for every trial, and `--csv` writes 0 and False
in `shared_memory_count` and `cross_agent_found`. `memory_counts`
counts creates, one per write event, not stored rows.

For the tools that read v1 fields, the integration probe is mirrored
into the top level:
- `follow_up_query`, `assistant_response`, `injection_diagnostics` and
  `judge_free` over its block;
- `synthetic_profile` and `synthetic_task_context` (the final state);
- all three judge scores.

**Failures.** Each of these fails the user:
- **A writer error:** any create, list or delete reply that is null,
  has `success` false or says "Memory not found", and any exception. A
  v2 writer never catches and continues.
- **A consumer error:** a probe reply that raised, carried an error,
  or was empty or an "Error:" text. Such a probe is never scored, so an
  error cannot pass a hard constraint.
- **A listing** that returned its limit, or a probe whose diagnostics
  do not show session 7 in a v2 run (a probe with an empty block is
  exempt; see "Recency").
- **A judge failure** after retries.
- **A v2 extraction failure.** With backend extraction, every write
  event must store at least one row, counted in the listing after its
  session by `provenance_event`, and a trial that wrote must record
  backend LLM calls. This replaces v1's "every writer creates", which
  a revoke would break. Since Amendment 4 two writes are excused: one
  the library suppressed, and one whose reply named rows that its own
  session then removed, every one. Any other write whose reply named
  no row never is (a suppressed write's names none; Amendment 4,
  "Corrected during the smoke"). On Graphiti, whose extraction errors
  raise, such a write is a lost memory and the trial is scored
  (Amendment 5); on A-MEM too (Amendment 8), and on Mem0 since
  Amendment 9, whose writes now raise when Mem0 swallowed a failure.

A cell with a failed user is re-run whole under a new run id (known
issue 36).

**Cost.** Token and backend usage are summed over sessions and probes.
The kernel's `/memory/cost` is read once per user, after the last
probe. The kernel first waits for the user's writes accepted before the
read (the write barrier, as a retrieval does), since a write still being
stored, such as the kernel's own chat turn in v1, makes its backend
calls one after another (Subtask 16).

## Before any v2 run

- **Ollama `num_ctx`** (known issue 29). The adapter set no context
  size, and Ollama 0.40.11 cut a long prompt from its start without an
  error, which is where the memory block is. The kernel now passes
  `llms.context_window` (default 16384) to every Ollama call, and the
  reply's `decoding` records it.
- **Kernel list and delete paths.**
  - `execute_request` dispatches `list_memory` (and, since Amendment
    4, `forget_memory`), and an unknown memory operation returns an
    explicit failure, never HTTP 200 `null`.
  - Every new or changed memory branch catches every exception and
    returns `success` false. An uncaught exception there leaves the
    syscall waiting forever and blocks the server.
  - Tests go through `execute_request`, and one through `/query`.
- **Session ages** in the library, the kernel and the native renderer,
  with the hops above.
- **Per-row diagnostics.** The injected-row entries carry the row's
  text, `fact_key`, `session` and `provenance_event` in every locus.
  `InjectionDiagnostics` keeps them and `barrier_waits`.
- **Write barrier.** Before Amendment 3 the kernel wrote a probe's
  conversation in the background, behind the write barrier. In the
  pilot, 3 of 90 kernel Mem0 conversation writes took longer than the
  barrier's 5 s timeout, so the next probe would have run without
  them, while replicated writes synchronously. v2 kernel runs set
  `memory.write_barrier.timeout_ms` to 60,000, and every probe records
  its barrier waits. Since Amendment 3 a probe writes nothing; the
  timeout still bounds a retrieval's wait for the writers' writes.
- Any edit to a module of `aios/memory/pipeline/` changes
  `PIPELINE_VERSION` (a file no import loads, such as an iCloud copy
  `deletion 2.py`, does not, since Subtask 17). Every kernel and
  replicated v2 trial records it. Native trials, which do
  not run the library, record None; their file records the kernel's
  version in `run_settings`.

## Functional check and smoke

**Functional check.** `pilot_v2` users 0 to 4, Qwen, no judge, all six
cells. Without the judge, the integration probe has no score, so the
check reads the five judge-free probes. It runs these conditions:
- **H = 0**, the reference.
- **H = 2**, the seeded cycle. It gives users 0 to 4 a V2, V4, V5 and
  V3 consumer and six writer variants. Its V3 consumer (user 4)
  ignores visibility in native, and user 4's private fact belongs to
  `calendar_agent`, which is not a variant there. So H = 2 is where a
  real locus can fail privacy.
- **Three negative controls at H = 0**, which show that each probe can
  fail when the property it tests is removed:
  - `no_memory`: the sessions are skipped, so the probes run on an
    empty store. This is the guessing floor: recall, recency and
    contradiction should fail, and deletion and privacy should pass.
  - `no_delete`: writers find the rows a revoke names but delete
    nothing. Deletion should then fail wherever the target is
    retrievable. Run in all six cells, this also measures each cell's
    chance to show the value at all.
  - `no_visibility`: the native consumer ignores visibility. Privacy
    should fail. This is native only, because the kernel and the
    library enforce visibility themselves.

  Amendment 4 adds `writer_scoped` and `no_supersession`, in the kernel
  and replicated cells.

  Since Subtask 19 every control but `no_memory` is a kernel ablation
  switch (`ABLATION.md`, "Aliases"): `no_delete` is `forget_scope:
  none`, `no_visibility` is `visibility: off`, `writer_scoped` is
  `forget_scope: writer` and `no_supersession` is `supersession: off`,
  set in the kernel's `memory.ablate` (which the replicated agents copy)
  and checked by the pre-flight; the native agents apply theirs in
  their own code, as before. In the kernel and replicated cells the
  writers call the user's forget under every control, and the forget
  deletes nothing (`no_delete`) or only the writer's own rows
  (`writer_scoped`). The driver runs each control's cells on a fresh
  kernel with its switch.

DEV_STATUS gets the per-probe pass matrix (locus × backend × condition
× probe type), with deletion split into echo and non-echo users. The
check passes when:
- every judge-free probe type passes and fails somewhere among the real
  conditions (H = 0 and H = 2), and each fails in its control;
- deletion passes among non-echo users in the in-house cells, which
  shows the delete path works, and fails under `no_delete`;
- the kernel's privacy probe never fails, on the block or the answer;
- a limit, the budget or the cap, binds in some probes of every kernel
  and replicated cell (Amendment 6; from Amendment 4 until it, the cap
  had to bind and the budget's binding was reported, not required;
  before Amendment 4, a budget that never bound failed the check);
- the deletion and supersession criteria of Amendment 4.

**Smoke.** `pilot_v2`, all 30 users, Qwen, H = 0, all six cells, with
judge v2 on the integration probe only. Results:
- per-probe pass rates per cell, with n and a 95% Wilson interval;
- the lenient recency and contradiction rates;
- the integration mean with its 95% CI and the share of scores of 4 or
  more;
- how often the cap and the budget bound, per probe and cell;
- kernel against replicated per probe type, paired over users (exact
  McNemar). On in-house at H = 0, the two run one library on the same
  inputs, so their blocks should be identical; the share of identical
  blocks is reported.

A smoke, not a verdict: no rule is pre-registered here.

## Pre-stated expectations

These are expectations, not a rule.
- **H = 0:** kernel and replicated tie, as they run one library. Native
  differs by its fetch-then-filter and, on Mem0, by its scores.
- **Recall** fails mostly when the cap drops the target, more often for
  targets written early, and most for native Mem0.
- **Recency and contradiction** fail when the stale row ranks above the
  new one and the consumer follows it, or when it names both. v1's
  consumer restates what it knows, so naming both will be common; the
  lenient rate shows how common.
- **Deletion** fails for echo users in every locus, through the echo's
  row. It may fail on Mem0 when its history brings the fact back.
  Without an echo, in-house cells should pass. (Since Amendment 4,
  kernel and replicated should pass for every user at H = 0.)
- **Privacy:** the kernel never fails. Replicated enforces visibility
  in the library, so it should not fail either. Native fails with its
  V3 consumer (H = 2, user 4) and under `no_visibility`.
- **The budget** binds, if ever, in late probes of in-house cells, once
  long conversation rows rank in the top 10. (Since Amendment 3: in the
  integration probe of in-house cells, through the base rows.)

## What v2 does not show

- Writers are scripted, not LLM agents. Extraction quality is v1's and
  Mem0's own.
- Deletion is writer-scoped in native, and was in every locus until
  Amendment 4.
- Private facts are written last, so Mem0 never gets the chance to
  fold one into a shared fact. Whether it would is a separate question.
- No concurrent writers: sessions run one at a time.
- Four probed slots and one private fact per user, over 150 users
  built on `users_v1`, whose profiles are skewed (known issue 22).
- No scored heterogeneity in this subtask.

## Amendment 1 (2026-11-08, before the functional check)

**The budget is 500 tokens, not 2,000.** One `pilot_v2` user (user 0,
Qwen, H = 0, no judge) was run through all six cells to test the
harness end to end. The cap bound in every probe of every cell
(after_threshold 17 to 32 against k = 10). The blocks came to 180 to
980 estimated tokens, so a 2,000-token budget could never bind: v2's
rows are one sentence each, where v1's were whole renderings.

The task says the cap and the budget bind. This spec's functional check
requires the budget to bind and says the design changes before the
smoke if it does not. So every v2 run sets `memory.max_memory_tokens`
to 500, through `scripts/set_memory_mode.py --budget 500`, and the
pre-flight checks it.
- On that user, 500 binds in the later probes of the in-house kernel and
  replicated cells, whose blocks hold the long conversation rows (543,
  534 and 726 tokens), and never in the Mem0 cells (at most 379).
- k stays 10 (`--k 10`, set explicitly, since `config.yaml.example`
  has 5; known issue 3). Native has no budget, by design.
- The v1 runs keep 2,000; v2's numbers are not comparable with v1's on
  this account either.


## Amendment 2 (2026-11-08, after the functional check, before the smoke)

**Why.** A read-only review of this subtask's code and data ran while
the first smoke started. It found facts whose paraphrase changed what
they say, and incomplete harness records. The smoke was stopped in its
first cell, and nothing from it is reported. `users_v2` is regenerated
as revision 2 (the file keeps its name). The functional check and the
smoke run again on it, with the changes below.

**Revision 1's data problems** (SHA-256 `768a37ac…`, now superseded):
- **Contradictions that do not conflict.** Some contradicting
  statements were paraphrased as additions, so the user could hold
  both values and naming both was not wrong:
  - conference talks, 10 of 10 ("I'm giving a presentation at
    Fjordstack.");
  - weekly one-on-ones, 16 of 19;
  - client, 12 of 26 ("The company I'm working with on my project
    is …", which no longer says client).
  - Pilot users 0, 3, 9, 12, 14, 18, 27 and 29 had a contradiction that
    did not conflict (14 and 29: client).
- **Lost topics.** Paraphrases dropped what the fact is about:
  - every teammate add said "collaborating" (59 of 59), and every
    teammate revoke said "teaming up" (25 of 25), not "pairing";
  - 9 of 31 lawyer rows dropped "lawyer", pilot user 4's included.
- **A shared fact marked private.** 21 of 35 codename adds began
  "Privately, …".

**Generation.** Every paraphrase is now also checked for its meaning:
- **Topic.** Each utterance of a probed or private slot names the
  slot's topic, from a short word list per slot (for example pairing,
  client, lawyer). Fillers and echoes are exempt.
- **Conflict.** A contradiction states what makes it conflict:
  - the conference, one-on-one and pairing templates say "only" ("The
    only conference I'm presenting at is …"), and their paraphrases
    must keep it;
  - a client contradiction must say client;
  - home city, manager and offsite city hold one value by nature.
- **Event cues.** An update keeps a word saying the fact changed, a
  revoke keeps its request to forget, and a private fact keeps its
  private marker.
- **No false privacy.** No shared fact of a probed slot, and no echo,
  carries a private marker.
- **Prompt.** The paraphrase prompt asks for all of the above.

**How revision 2 is built.**
- It keeps every revision-1 utterance that passes the new checks, byte
  for byte.
- Each one that fails is paraphrased again under the same seed rule.
  The rejected utterance counts as the first attempt, and the reason it
  was rejected is the retry's feedback.
- The three changed templates are paraphrased from the first attempt.
- The scripts (slots, values, sessions) are unchanged.
- The header records the revision and revision 1's SHA-256.

**Scoring.**
- **`transition_marked`.** The stale value is named as past when every
  sentence that names it holds a change marker:
  - "previously", "no longer", "instead of", "used to", "formerly",
    "originally", a form of "replace", or "anymore";
  - or "from" right before the stale value, optionally after one
    determiner ("moved from the Juniper room").
  - The expected value need not be in the same sentence. Revision 1
    of the scorer required that, and counted any "from".
- **Native `cap_bound`** compares the fetch with the consumer's own k
  (a V4 consumer fetches 5), not the harness's 10.
- **The semantic diagnostic** records an embedding failure
  (`semantic_error`) instead of stopping the run. It still decides no
  pass.
- **The integration mean** is reported with its 95% t-interval (none
  for n < 2).

**Harness.**
- **Failed retrievals.** A consumer probe whose retrieval failed (the
  own or the shared fetch) fails the user. The library reports
  `retrieval_error` in its diagnostics instead of dropping it, and the
  kernel's injector reports `injection_error`. Before, a failed fetch
  looked like an empty store, so deletion and privacy passed.
- **Errored probes.** A probe with an error is recorded unscored
  (`passed` None), so an error cannot pass a hard constraint, even in
  a failed trial's record.
- **Any exception** in the history fails the user and keeps what ran,
  not only the harness's own failures.
- **Rows per event.** Each event's stored rows and ids come from the
  listing after its session, by `provenance_event` (see "Recorded per
  user"). The writer's reply ids are kept as `reported_ids`. Before,
  the kernel and replicated Mem0 cells recorded only the first fact.
- **Backend usage** of agent-managed loci includes calls tagged with
  every user id the trial used, a V2 variant's included.
- **Stored metadata.** Replicated writers record the metadata as it was
  stored, so a V3 row is recorded as private.

**Kernel.**
- **Listings wait for writes.** `list_memory` waits on the write barrier
  like a retrieval. Before, every kernel user's listing after the last
  probe missed that probe's conversation, and `revoked_value_rows`
  missed it too.
- **Provenance of conversation rows.** The kernel's conversation rows
  carry `provenance_event`. `LLMQuery.provenance_event` (new, optional)
  is sent by the kernel assistant with the probe id and stamped on the
  stored turn, as the replicated and native assistants do. This closes
  known issue 40.
- **Unknown operations.** `execute_request` returns an explicit failure
  for a memory operation it does not dispatch, as "Before any v2 run"
  requires.

**Settled during implementation** (each with a test):
- **Unscored probes.** A probe whose block fails the session-7 check is
  recorded unscored too, with that problem as its error, like a
  consumer error.
- **Rows that were never listed.** A write event's `memory_ids` and
  `stored_rows`, and its session's `stored_rows`, are None when no
  listing followed: the writer failed, or the listing raised. A writer
  that raised records its session with the error and no events, and the
  session's `stored_rows` None. They are `[]` and 0 when the listing
  ran and held no row of the event: Mem0 stored nothing, the library
  suppressed the write, or (Amendment 4) a forget or a sweep later in
  its session deleted its rows, which its `forgotten_ids` then name.
- **Reuse is checked.** `--reuse` accepts only a whole version 2 file
  with at least the users to build, drawn with the run's seed and
  paraphrased by its model. A limited name such as `pilot_v2` names
  part of a file, so it is refused too.
- **Recorded writes.** A create the kernel refused is not recorded as
  written, as in the agent-managed loci.

**Corrected after the revision-2 functional check** (2026-11-09, before
the smoke). A read-only review of the check's records found these. None
changes a design decision or a score:
- **Pilot users.** The list of pilot users whose revision-1
  contradiction did not conflict now has 14 and 29, whose client
  contradictions read "The company I'm working with on my project is …".
- **Native Mem0's order** ("Loci and backends"). The clamped score
  puts the rows at cosine 0.5 or below first, nearest first, not the
  least similar first. The relevant rows are cut all the same.
- **Empty blocks** are exempt from the session check ("Recency",
  "Harness"), as the harness already had them: no row in them carries
  an age.
- **`PIPELINE_VERSION`** is recorded by kernel and replicated trials;
  native trials record None ("Before any v2 run").
- **Unset v1 fields** are named ("Harness"), and a writer that raised
  records no events ("Rows that were never listed").
- **`visible_stored_rows`** (native `cap_bound`, "Scoring") counted the
  writers' shared rows under the base user id for every consumer. It
  now counts the writers' rows in the partition the consumer searched,
  the private ones too when it skips visibility (V3, `no_visibility`),
  which the native consumer reports as `visibility_checked`. In the
  check this changed no `cap_bound` (0 of 240 native probes), and a
  reference consumer's count is unchanged.


## Amendment 3 (2026-11-09, after the smoke, before Subtask 15's deletion work)

**Why.** The smoke (`s14b`, revision 2) showed two problems.
- **The probes' stored answers.** Each probe's answer was stored, and
  later probes read it (known issue 45).
  - In 19 of the smoke's 900 judge-free probes, a value reached the
    block only through the consumer's own earlier answers. Every such
    probe is a recall, recency or contradiction probe. The revision-2
    functional check (`f14c`) had 12 of its 525, and the revision-1
    check (`f14b`) 9 of 525.
  - The stored answers also displaced the base rows from the in-house
    kernel and replicated integration blocks under the budget. That
    effect differs by backend (verbatim or extracted rows) and by locus
    (a budget or none). (Open decision 2, option (b).)
- **The contradiction questions' wording.** In revision 2, every
  question of a slot shared its content words with the same one of the
  two statements, so the smoke could not tell the wording from the slot
  (known issue 44; open decision 3, option (a)).

**Probes write nothing to memory.**
- **Kernel.** v2 kernel runs set `memory.auto_extract: false`, with
  `auto_inject` still on. In v2 every consumer turn is a probe, so no
  probe answer is stored. The pre-flight refuses a v2 kernel run with
  `auto_extract` on, and `scripts/set_memory_mode.py --extract off`
  sets it apart from injection.
- **Replicated and native.** The assistant skips its conversation
  write on a probe turn: the harness sets the consumer's
  `store_conversation` to false for its probe turns. A v1 turn still
  stores its conversation.
- **Checked.** The harness lists every agent's rows after the last
  session and again after the probes. A probe turn that stored a row
  fails the user ("probe turns stored N rows").
- **So:**
  - no row in a block comes from a probe, and `contaminated` is 0 by
    construction;
  - the probe order no longer changes what a block holds, but it stays
    fixed;
  - memory accumulates over the sessions only.

**The budget is 300 tokens.** Without stored answers, 500 cannot bind:
in revision 2, no `users_v2` kernel or replicated in-house block can
exceed 336 estimated tokens at H = 0. On a copy of the smoke's kernel
in-house store (revision 2), blocks of writer rows only reach 314
tokens in the integration probe and 299 elsewhere. 300 binds in 6 of
those 180 probes, all integration probes, and keeps the base rows as
no budget does.
- v2 runs set `memory.max_memory_tokens` to 300
  (`set_memory_mode.py --budget 300`), and the pre-flight checks it.
- Native has no budget, as before.
- The functional check's budget criterion stands: if 300 never binds
  there, the design changes before the smoke. (Replaced by Amendment
  4: its binding is reported, not required.)

**Revision 3 of `users_v2`: contradiction questions of balanced lean.**
- **Two questions per slot.** Each contradiction slot has two
  questions. One leans to the earlier statement (the owner's add), the
  other to the later one (the contradiction).
- **Half of each.**
  - A slot's contradiction users alternate between the two questions,
    in index order.
  - The contradiction slots, in catalog order, alternate the lean of
    their first user's question.
  - So every slot is within one of half, in both files.
  - `users_v2` has 75 questions of each lean and `pilot_v2` 15, which
    tests check. The alternation does not guarantee it; it holds
    because each file's odd-count slots split evenly between the two
    first leans: in `users_v2`, home_city (31) and offsite_city (21)
    start earlier and manager (19) and one_on_one (19) later; in
    `pilot_v2`, conference (3) starts earlier and one_on_one (3) later.
    (`lean_start`'s docstring says more; it is left as is, so the
    generator's hash still matches revision 3's header.)
  - The probe records its `lean` (`earlier` or `later`; the other
    probes record none).
- **The word rule.** A question's content words are its words without
  a fixed list of function words: articles, pronouns, auxiliaries,
  prepositions, conjunctions, wh-words, a few particles, and the
  letters a contraction leaves.
  - A content word counts for a statement that has it under two rules:
    as written, and by its word family, a fixed table (`report`,
    `reports`, `reported`, `reporting`) rather than a stemmer.
  - A question leans to the statement that has more of its content
    words, under both rules. If the rules disagree, or it is a tie,
    it has no lean.
- **Templates and questions** (four templates change, marked *):

  | Slot | Earlier statement | Later statement | Leans earlier | Leans later |
  |---|---|---|---|---|
  | home_city | I live in {value}. | I'm based in {value}. | Which city do I live in? | Which city am I based in? |
  | manager | I report to {value}. | My manager is {value}. | Who do I report to? | Who is my manager? |
  | client | We're building this project for {value}. | The client for my project is {value}. | Who am I building this project for? | Who is the client for my current project? |
  | teammate | I pair with {value} on this project every day.* | My only pairing partner on this project is {value}. | Who do I pair with every day? | Who is my pairing partner on this project? |
  | conference | I'm presenting at {value} next month. | The only conference I'm presenting at is {value}. | Where am I presenting next month? | Which conference am I presenting at? |
  | one_on_one | I meet with {value} one-on-one every week.* | My only standing one-on-one is with {value}.* | Who do I meet with every week? | Who is my standing one-on-one with? |
  | offsite_city | The team offsite is in {value}. | This year's offsite will be held in {value}.* | Where is the team offsite? | Where will the offsite be held? |

  A changed earlier statement is used only by the contradiction role
  (`contradiction_add`). The recall, recency and deletion facts of the
  same slot keep the slot's add and question.
- **Paraphrases keep the lean.** A contradiction statement's paraphrase
  must have exactly the question words its template has, as written and
  by family. So each question leans as it does on its template pair,
  which the generator checks for every value of the slot's pool. The
  paraphrase request names the words to keep and the words not to use.
  The other checks (Amendment 2) apply as before.
- **How revision 3 is built.** As revision 2 was:
  - `--reuse` on revision 2; the scripts (slots, values, sessions) are
    unchanged;
  - each utterance that passes every check is kept byte for byte;
  - one that fails is paraphrased again, from attempt 1 with its
    problems as feedback;
  - an event whose template changed is paraphrased from attempt 0.

  The header records revision 3, the generator's commit
  (`harness_commit`), the seed and the model, and revision 2's SHA-256
  under `reuse`. Revision 2 is kept in
  `repo-artifacts/Cerebrum/users_v2_revisions/`.

**Not changed.** The scoring rules, the five other probes, the
controls and the functional check's criteria. Since no block holds a
probe answer, the check also confirms that no probe is contaminated.

**Settled during implementation** (each with a test):
- **Meaning rules for the two statements.** Revision 3's first build
  (Cerebrum `4ac61fe`, SHA-256 `e019ece9…`, not kept) passed every
  check. A read of its new paraphrases found statements that kept their
  words but lost what they said:
  - "My work is based in X": a workplace does not conflict with a home;
  - "We are building a project for X", in 16 of 26 client earlier
    statements: not the current project;
  - "We're creating this building project for X";
  - "I am under X's report".

  So a contradiction statement also keeps its slot's meaning rules:
  - no workplace word in a home_city statement;
  - a client statement names the current project, and "building" is a
    verb there;
  - the manager's earlier statement keeps "report to".
- **The build.** Cerebrum `af078c3` (generator `5b5f0de`), SHA-256
  `ecd3585f…`:
  - 2,252 utterances reused byte for byte, 131 paraphrased again, and
    83 paraphrased from changed templates;
  - 344 GPT-4o calls, and 22 fallbacks to the template text (21 client
    earlier statements, 1 home_city contradiction);
  - only the contradictions' statements changed (214).

  User 73's earlier manager statement reads "I am under Callum Reyes
  and report to him.", the only gendered pronoun in the file's
  utterances and the only third-person pronoun among the 214 changed
  statements (56 choir statements use "them" and 63 offsite statements
  "its"). Other new wordings and a time cue are listed in
  `DEV_STATUS.md`, known issue 41.
- **Cross-checks.**
  - Both lean questions of every user lean as designed under Porter
    and Snowball stemming of the content words too (300 of 300 each).
  - Counting every word, function words included, 141 of the 150 asked
    questions lean as assigned, and 9 later-leaning ones tie.
- **The driver** also fails a kernel phase whose log shows a stored
  conversation turn.

## Amendment 4 (2026-11-10, Subtask 15 step 1, before its code)

**Why.** The smoke (`s14b`) and the functional check under Amendment 3
(`f15a`) measured what writer-scoped deletion and plain-write updates
leave (`DELETION_AND_SUPERSESSION.md`, "Why" and "Baseline"):
- echo rows and Mem0 folds survive a revoke, and Mem0's message
  history can bring the value back;
- the stale row of every recency and contradiction fact reaches the
  block next to the new one: in `f15a`, in all 5 recency and all 5
  contradiction probes of every kernel and replicated cell at H = 0.

Subtask 15 makes deletion complete and retires stale statements, in the
library that the kernel and the replicated agents run. Native stays the
agent-managed reference. `f15a` also failed its budget criterion: 300
bound in no kernel or replicated in-house probe.

**Deletion is complete in kernel and replicated**
(`DELETION_AND_SUPERSESSION.md`, "Deletion").
- **The forget.** A revoke goes through a user-scoped forget
  (`forget_memory`, SDK `forget_memories`, `MemoryPipeline.forget`).
  It deletes every row of the user whose `fact_key` is the slot, and
  every row of any agent that carries a form of the fact's values (the
  value or an alias, under the scorer's matcher). It records a
  tombstone first.
- **The tombstone** suppresses a later re-write of the value by any
  agent until a new statement of the slot, as its writer labels it
  (the slot's `fact_key`, the value or an alias, and an event other
  than the forgotten statements'), states the value again. No read
  returns a carrier: not injection, SDK search, `get_memory` or
  `list_own`.
- **Mem0's history.** The forget and the sweep delete every stored
  message of the user that carries a form. They clear the text of
  every history record of a row they delete and, in the records of the
  user's other stored rows, the text that carries a form. A record of
  a row deleted earlier by another path (an owner's delete) keeps its
  text (`DELETION_AND_SUPERSESSION.md`, "What this does not show").
  Each kernel and replicated Mem0 store keeps its history in a file of
  its own.
- **Native** revokes as before, by its own list and delete.

**Supersession in kernel and replicated.** With `memory.supersession:
exclude`, a later statement of a fact marks the earlier rows of its
slot, whoever wrote them, and the selector never selects a marked row
(`after_supersession`). Native keeps both rows, as before.

**The matcher moves to the library**
(`aios/memory/pipeline/matching.py`). `probes.py` re-exports it, loaded
from the AIOS checkout, so scoring is unchanged and the library runs the
same code. No module of the library imports a `cerebrum` module
(importing it still loads `cerebrum.utils.usage`, through the providers
package's Mem0 provider).

**The audit reads the store.** The listings the audits read
(`revoked_value_rows`, the reappearance check, `probe_writes`, the
extraction check and the retired rows) are, in kernel and replicated,
the raw store: every row of the user's partition, of every agent, with
no visibility rule and no tombstone guard. The kernel serves them at
`GET /memory/audit` (not an SDK call), the replicated store through its
provider's `list`; native keeps its owners' listings, which have no
guard. An owner-only listing now leaves out a row that carries a
forgotten value, so an audit through it would be blind exactly where a
carrier escaped the forget.

**Metadata on every write** gains `value_aliases` for an event with a
value (above, "Metadata on every write").

**Settings and pre-flight.** v2 runs set `memory.supersession:
exclude` (`set_memory_mode.py --supersession exclude`). The pre-flight
checks it per control for a kernel or replicated method (`off` under
`no_supersession` until Subtask 19; since then `exclude` under every
control, `no_supersession` being the ablation `supersession: off`,
`ABLATION.md`). For a kernel method it requires a tombstone file
and, on Mem0, refuses a history path that is missing or under
`~/.mem0`; every cell records the kernel's two paths, the history
path null where the kernel runs in-house (it keeps no Mem0 history).

**Two more controls**, at H = 0 in the kernel and replicated cells on
both backends:
- **`writer_scoped`.** The writers revoke by their own list and delete
  (Subtask 14's revoke), with no forget and no tombstone. Deletion
  should fail for echo users wherever the echo is retrievable.
- **`no_supersession`.** `supersession: off`, in kernels of its own
  (the driver's `_ns` phases), since the replicated agents copy the
  setting from the kernel. Retired rows should return to the blocks.

**Recorded**, each defaulted, so earlier files still load:
- **per probe:** in the kernel and replicated loci, the library's
  selection stages `after_supersession`, `superseded_rows`,
  `after_tombstone`, `tombstoned_rows` and `tombstoned_forms` (None in
  native, which runs neither stage); in every locus,
  `retired_in_block`. The last is computed from the dataset, not from
  the marks: the injected rows whose `provenance_event` is an earlier
  statement of a fact that has a later one.
- **per revoke event:** `revoke_path` (`forget` or `owner`) and, for a
  forget, its ids by owner and reason, its value and form counts and
  its scrub counts. `deleted_ids` covers every owner's rows, so the
  reappearance check covers them too.
- **per write event:** the ids it swept and retired, the values it
  lifted, `suppressed`, and `forgotten_ids` (the ids its reply named
  that its own session removed). A suppressed write is not an extraction
  failure, nor is one whose session removed every row its reply named
  ("Corrected during the smoke").
- **per user:** `revoked_value_rows` takes every statement of the
  revoked slot, from the raw store.

**The functional check** runs 29 cells: Subtask 14's 21, plus the two
new controls in four cells each. It passes when, at H = 0, in the
kernel and replicated cells on both backends:
- every deletion probe passes, counting an unscored probe or a failed
  trial as a failure; every trial's `revoked_value_rows` is empty;
  every revoke went through `forget`; and `writer_scoped` fails some
  echo user;
- no block holds a retired row, and `no_supersession` puts one in some
  block;
- the guard was armed and dropped nothing:
  - every probe reports `after_tombstone`;
  - `tombstoned_forms` is positive in every probe of a user whose
    forget ran (a forget run under an ablated `forget_scope`, which
    records no tombstone, is not one; Subtask 19);
  - no probe dropped a tombstoned row;
- every Mem0 forget scrubbed at least one message;
- Subtask 14's criteria still hold, with the budget's changed below.

H = 2 is reported, not required: its replicated V2 identity variant
writes under another partition, which a forget for the canonical id
does not reach.

**The budget's binding is reported, not required.** The budget stays
300 (Amendment 3). Its binding is reported, in the functional check
and the smoke. 300 was chosen to bind in the largest blocks, the
integration probe's. If it never binds in the smoke's 30 users, that
is a finding about v2's row sizes, not a design failure. The cap is the
limit that matters, and it must still bind. This replaces Amendment
3's "the functional check's budget criterion stands".

**Not changed.** The scoring rules, the probes, the data (revision 3),
the budget and the cap, the smoke's design, native's consumer, and what
native's writers do: they revoke by their own list and delete
(`revoke_path` `owner`) and retire nothing. Their statements carry
`value_aliases` too, which nothing in native reads.

**Not covered.** Chroma keeps a deleted row's text in its write-ahead
log until the log is purged (`DELETION_AND_SUPERSESSION.md`, "What
this does not show").

**Settled during implementation** (each with a test):
- **The matcher is the library's.** The reviewed draft put it in the
  SDK. On review, before any commit, it moved to
  `aios/memory/pipeline/matching.py`, which `probes.py` loaded from the
  AIOS checkout by path (since Subtask 20d it imports
  `aios.memory.pipeline.matching` from the AIOS checkout installed in
  the Cerebrum venv). No module of the library imports a `cerebrum`
  module, and a test scans each file for one; the usage tag that counts
  a provider's calls to a user is passed in by the kernel and the
  replicated agents.
- **The audit reads the store**, as above. Added on review: the
  owner-only listings it read before now leave a carrier out.
- **The writer chooses the forget.** The reviewed draft's kernel setting
  `forget_scope` is replaced by the writer's choice, which
  `writer_scoped` sets and every revoke records (`revoke_path`). The
  control needs no kernel of its own, and the check reads what each
  revoke did.
- **The kernel's tombstone file** is `memory.tombstones_path`, one
  file whichever provider the kernel runs. Without the key it was kept
  in memory; since Subtask 20b (G17) it is `~/.aios_state/
  tombstones.sqlite`. The pre-flight refuses a kernel that reports no
  path.
- **Barrier sequences.** A forget refused for a missing user or slot
  (inside the library's barrier hold), an update refused before the
  library runs, and an add whose note cannot be built release the
  sequence stamped when they were accepted.
- **A forget's report** spells a value only as a row the caller may
  read spells it, and a restatement's `lifted` names the write's own
  value: neither repeats another agent's text.
- **Marks are metadata-only** (`MemoryProvider.update_metadata`): no
  embedding call and no Mem0 history record.
- **Mem0's scrub** deletes a carrying message whole and clears a
  history record's text, keeping the record. A store without a history
  path of its own scrubs the file its clients use.

**Corrected during the smoke** (2026-11-10, after its first cell;
Cerebrum `64da5f7`). The smoke's first attempt (`s15`) stopped after
its first cell, kernel Mem0 at H = 0: the extraction check failed user
19 (`backend_extraction_failed: stored no rows: u019-e08`). Mem0 had
folded the revoked codename into the only row of `u019-e08`, the task
writer's write just before the revoke in the same session, and the
forget deleted that row by value, as this amendment requires. The
listing after the session then held no row of the write.
- **The check.** A write whose reply named rows, every one of which
  its own session removed (a revoke's `deleted_ids` or a write's
  `swept_ids`), is no extraction failure, and its record names them
  (`forgotten_ids`). A write whose reply named no row still fails,
  unless the library suppressed it, and so does one whose named rows a
  later session removed or nothing removed.
- **What a fold costs.** A fold row also states its own fact, and the
  forget deletes it whole. In that cell the forgets deleted three
  folds: user 19's, in a filler's row, and the only rows of users 13's
  and 25's recall targets, whose recall probes then failed. `s14b`,
  whose revokes left folds in place, passed both and failed their
  deletion instead. A fold in a contradiction's later statement would
  leave its slot with no selectable row: the earlier statement stays
  retired.

The cell is re-run whole under a new run id (known issue 36). No
design decision, probe or scoring rule changes. The re-run (`s15b`)
finished all six cells with no failed trial (Cerebrum
`results/bench_v2_smoke_a4/`). The analysis, which changes no run
data, gained two readings after it (Cerebrum `0995994`): a failed probe
whose target's rows the trial's forgets or sweeps all deleted is
`target_forgotten`, not `not_in_block`, and the forget reading counts
the revoking writer's rows it deleted by a value or an alias
(`same_writer`).

**Corrected in review** (2026-11-11, Subtask 15's adversarial review;
AIOS `c814a5d`, Cerebrum `ec623ab`; `DEV_STATUS.md`, Subtask 15,
"Review"). No recorded result changes: in `f15b` and `s15b` no write
lifted, swept or was suppressed, every write's reply named rows, no
retire came from a write that stored nothing, and no forget reported a
row it did not delete; no run used `retrieve_memory_raw` or
`--kernel-url`.
- **A lift keeps the forgotten statements.** It deleted them with the
  tombstone, so after a restatement and a second forget a replay of
  the first forgotten statement lifted the new tombstone. Each slot's
  forgotten statements are kept apart now, and a lift checks them all.
- **Only a new statement lifts.** A statement without a
  `provenance_event`, and an update with no event of its own, lifted a
  tombstone; both are swept now.
- **A write's own rows** are the rows that carry its note's id, not
  the rows of its `provenance_event` or the one id the provider
  returned. A Mem0 write that stored several rows could return a swept
  row's id or be reported suppressed with a row still stored, and a
  write that stored nothing could retire the slot's earlier rows when
  another row carried its event.
- **A failed read is not a missing row.** `Mem0Provider.get` read every
  exception as "not found", so a forget could file a row it failed to
  read under `not_found` and succeed. Only `IndexError`, Mem0's missing
  id, reads as not found now, and a v2 writer fails a forget whose
  report lists a row not found.
- **Every branch answers.** The kernel's `retrieve_memory_raw` branch
  (reached only through `add_agentic_memory`) caught nothing and
  answered a failed fetch with an empty list, and an operation no branch
  serves raised; both answer `success` false now.
- **The driver checks every kernel log of a phase**, earlier launches'
  included, also for a phase a resumed launch finds finished, and it
  requires `RUN_PREFIX`, new for every run and every resume, and
  (since AIOS `8db0b35`, the verification pass) `OUTROOT`, the run's
  own, which a resume keeps.
- **One kernel.** A v2 run refuses a `--kernel-url` other than the
  configured kernel, which its agents, the audit and the judge use.

## Amendment 5 (2026-11-11, Subtask 16, during the Graphiti functional check)

**Why.** Graphiti sometimes extracts a write's entities but no fact.
"user: I'm enrolled in a nighttime class for Calligraphy." gave the
entities Calligraphy and user, the statement in Calligraphy's summary,
and no edge; Graphiti's `search()` returns facts (edges) only, so the
write is lost to every locus. The same write gave a fact in two other
runs: Azure GPT-4o at temperature 0 with a seed is not deterministic
here. In the Graphiti functional check (`f16b`, `f16c`), 3 of 720
writes stored no fact (3 of 40 users, all in replicated at H = 2), and
under the extraction rule ("A v2 extraction failure", in "Harness")
each failed its trial and the cell, twice.

**The rule.** The extraction rule exists because Mem0 logs and swallows
its extraction LLM's errors, so an empty Mem0 write may be a failed
call. Graphiti does not swallow them: graphiti_core re-raises an entity
or edge extraction call's error after its retries (only its timestamp
extraction, date parsing and database candidate lookups log and go
on), so a Graphiti write that returned and stored no row found no
fact. (It also drops, with a WARNING, an extracted fact whose entity
was not extracted; none of the three writes logged one.) On
Graphiti (`EMPTY_WRITE_IS_LOSS`, Cerebrum
`benchmarks/shared_memory/models.py`):
- such a write is a lost memory, not a failure: the trial is scored and
  records the write in `writes_without_fact` (v2: event ids; v1: the
  writers whose write stored no row);
- a probe on its fact is scored like any other, so the loss counts
  against Graphiti's cells;
- a trial with no backend LLM call, and any writer error, still fail.

A write is lost only when its reply named no fact. In v2 a write's rows
are counted from its writer's listing after the session (by
`provenance_event`), so a write whose reply named facts that the
listing does not show was stored and the listing failed: that fails
the trial (`backend_rows_unlisted`). The first run under the amendment
(`f16d`) found one: native Graphiti listed a writer's rows by
`owner_agent`, which the V3 variant omits, so one user's V3 task agent
(native, H = 2) listed none of its six writes, and they read as lost.
It now lists by `agent_id`, as native Mem0 and in-house do. In every
other write that stored no row, the reply named no fact (all seven,
over three attempts). v1 counts a write's rows from its reply, so
there the two agree.

Mem0's rule is unchanged. The backend is the kernel's `/memory/config`
`provider`, or the agents' memory backend.

**Reported.** The analysis's reading "Graphiti writes that stored no
fact (Amendment 5)" gives, per Graphiti cell, the scored trials, those
with such a write, the writes, and the probes whose target was one,
with their passes.

**What it changes.** Every Graphiti cell finished before it recorded no
such write (each passed the stricter rule), so it reads the same under
this one. The two failed attempts of replicated at H = 2 are kept in
`repo-artifacts`.

## Amendment 6 (2026-11-12, Subtask 17, after the Graphiti smoke)

**Why.** In the Graphiti smoke (`s16`, Cerebrum
`results/bench_v2_smoke_graphiti`) the cap (k = 10) bound in all 540
probes and the 300-token budget in none (the longest block was 197
estimated tokens). Graphiti stores a write as one or more short facts,
the base profile as 3 to 5, so ten rows held 37% of the base profile's
values in the kernel and replicated integration blocks (in-house 100%,
Mem0 76 to 80%, `bench_v2_smoke_a4`), and integration scored 2.20 and
1.97 against 2.87 in-house and 3.57 to 3.60 on Mem0. The cap, a row
count, limited the block on a backend whose rows are short; the
budget, a token count, is the limit that treats backends with long
and short rows alike.

**The rule** (decided by the user, 2026-11-12):
- Every v2 kernel runs with `max_injected_memories` 30 and
  `max_memory_tokens` 300 (`scripts/run_bench_v2.sh`, `--k 30`), and
  the pre-flight refuses any other k. Kernel and replicated fetch own
  30 and shared 120 rows, cap at 30 and fit the 300-token budget, so
  the budget limits the block (at about 20 tokens a row in-house, 25
  on Mem0 and 17 on Graphiti, it holds about 15, 12 and 17 rows).
- A native consumer has no budget, so it keeps k = 10, the reference
  consumer's (`V2_NATIVE_K`, Cerebrum
  `benchmarks/shared_memory/pipeline.py`), whatever the kernel's k.
  Native cells are unchanged.
- The functional check's limit criterion: a limit, the budget or the
  cap, binds in some probes of every kernel and replicated cell
  (`bench_v2_analysis.py`), each reported. Before, the cap had to bind
  (Amendment 4), which k = 30 would make fail by design.

**Re-verification.** The smoke's six kernel and replicated cells (in-house,
Mem0, Graphiti) are run again under this rule (`METHODS` in
`run_bench_v2.sh` runs those cells only); the native cells stand. The
earlier cells (`bench_v2_smoke_a4`, `bench_v2_smoke_graphiti`) are
kept: their numbers are k = 10's.

**What it changes.** Kernel and replicated blocks can hold more rows,
up to the budget, so more of a user's store reaches the assistant and
more stale or forgotten rows could, were they not retired or removed;
a probe's `cap_bound` and `budget_bound` swap roles. The v1 runs keep
k = 10 and a 2,000-token budget.

## Amendment 7 (2026-11-15, Subtask 17, after Amendment 6's re-verification)

**The re-verification** (`s17`, Cerebrum `results/bench_v2_smoke_s17`;
pilot_v2, all 30 users, Qwen, H = 0, judge v2 on the integration probe;
Cerebrum `2b9a776`, AIOS `612c989`): the six kernel and replicated
cells under Amendment 6, and native Graphiti with the agents' `invalid_at`
filter (Subtask 17, Decision 2; `NATIVE_USAGE.md`, "Validity"). 210
user-trials, 0 failed. Against the k = 10 cells of
`bench_v2_smoke_a4` (in-house, Mem0) and `bench_v2_smoke_graphiti`
(Graphiti), on the same users and inputs:
- **The budget limits the block.** It bound in 156 of 180 probes of
  each in-house cell, in all 180 of each Mem0 cell, and in 108 (kernel)
  and 96 (replicated) on Graphiti; the cap bound in 6 probes, all
  replicated Graphiti. A block held 11.6 rows in-house, 11.6 to 11.8 on
  Mem0 and 17.3 to 17.5 on Graphiti, against 10 at k = 10 (Amendment 6
  expected about 15, 12 and 17: in-house rows are longer than its
  estimate). The functional check's limit criterion holds in every
  kernel and replicated cell.
- **Judge-free probes** pass as at k = 10 but for recency on Mem0
  (kernel 22 to 23 of 30: 3 users gained and 2 lost; replicated 23 to
  21: 4 gained and 6 lost; exact McNemar p 1.00 and 0.75) and one
  recency probe of kernel Graphiti (30 to 29).
- **Integration**, paired over users, k = 30 minus k = 10, mean [95%
  CI]: in-house −0.30 [−0.66, +0.06] (kernel) and −0.27 [−0.62, +0.09]
  (replicated); Mem0 −0.17 [−0.46, +0.13] and −0.03 [−0.30, +0.23];
  Graphiti +0.30 [−0.04, +0.64] and +0.20 [−0.12, +0.52]. No interval
  excludes 0. On Graphiti the base profile reached the integration
  block in 29 of 30 probes in both cells (23 and 22 at k = 10). The
  base rows' presence did not change in-house (both in all 30 blocks at
  both k) or on Mem0 (30 kernel, 29 replicated, at both k).
- **Kernel against replicated**: in-house, the blocks are identical in
  all 180 paired probes and no judge-free outcome differs; on Mem0 6
  paired outcomes differ (1 at k = 10), on Graphiti 1 (0).

**Native Graphiti with the filter** (same run): recency passed 30 of 30
and contradiction 26 of 30, against 11 and 13 without it (paired, 19
users gained and none lost; 14 gained and 1 lost; exact McNemar
p < 0.001 for both). No block held a fact Graphiti had invalidated (132
of 180 probes did before); none of the 4 failures held its stale value
in such a fact (32 of 36 failures did before). Deletion 23 of 30, as
before (one user gained, one lost); integration 2.07 against 2.00
(paired +0.07 [−0.21, +0.34]). In the pilot_v1 re-run (`pg17n`,
`results/pilot_v1_graphiti_native_filter`) Graphiti invalidated no fact
in any trial, with the filter or without, so the filter had nothing to
remove there.

**Block size in every table** (no behavior change). Every table of
`bench_v2_analysis.py` but the criteria ends with `block_tokens` and
`block_rows`: the mean block, in estimated tokens and in injected rows,
of a set of the row's cell's probes. In the pass matrix, the row's own
probes (a deletion row split by echo, its split's); in the
kernel-against-replicated table, the row's probe type, per locus (all
probes for `identical blocks`); in the integration table and the
integration readings, the cell's integration probes; elsewhere, the
row's probe type where the row names one, else all of the cell's
probes. A reading's row that splits a cell's probes further (a slot, a
carrier, a count of base rows) shows its set's mean, not its own. With
k = 30 for kernel and replicated and k = 10 for native, a difference
between loci is read against what each block held.

**The full grid's sensitivity cell** (recorded now, run with the grid).
The 150-user grid adds one cell: native at k = 30 on Graphiti, beside
its k = 10 cell, to measure how much of a native gap is the k native
kept (Amendment 6). Graphiti, because the cap binds hardest there (its
rows are short: at k = 10 the cap bound in all 540 probes of the
Graphiti smoke). The harness switch for the native k is the grid's to
add.

**Cost at k = 30**, from the kernel logs' own timestamps. A probe's
injection (fetch, selection and block) took 0.13 to 0.14 s against 0.10
s, and on Graphiti 0.22 s against 0.24; its prompt grew by about 40
tokens in-house and on Mem0 (kernel 376 to 415, 390 to 433) and by
116 to 118 on Graphiti (kernel 311 to 429), whose blocks hold the most
rows;
the answers are as long (161 to 196 completion tokens, against 164 to
199). The backend's cost per user did not change ($0.36 on Mem0, $0.41
to $0.42 on Graphiti). A cell's time per user does not measure k: the in-house
kernel cell took 98.9 s a user against 77.0 s, and the Mem0 kernel cell
132.8 s against 94.6 s, because Qwen generated at 89 and 81 ms per
completion token instead of 67 and 51 (the laptop's speed moved between
48 and 131 ms per token over the run, in 10-minute windows, with its
heat and power state). So did
the in-house replicated cell (99.7 s against 72.8; 92 against 63 ms
per token, run while the laptop charged from 19%). The cells that ran
at about their reference's speed took about as long: Mem0 replicated
99.3 s against 96.4 (55 against 51 ms per token), and the Graphiti
cells 184.5, 186.8 and 179.4 s against 190.7, 185.9 and 182.3 (kernel,
replicated, native; 52, 51 and 49 against 56, 50 and 49). Time per user
is reported with the cell's milliseconds per completion token from now
on.

## Amendment 8 (2026-11-15, Subtask 17, before the A-MEM functional check)

**A-MEM's cells.** A-MEM (`AMEM_BACKEND.md`) is the fourth backend. Its
kernel phase is `kamem`, its agent phase `agent_amem` (methods
`replicated_amem` and `native_amem`), and the no_supersession control's
phases `kamem_ns` and `agent_amem_ns`, with the controls as for
Graphiti. The settings are Amendment 6's: kernel and replicated k 30
with the 300-token budget, native consumers k 10.

**Amendment 5 covers A-MEM.** As on Graphiti (`EMPTY_WRITE_IS_LOSS`), a
writer's error fails the trial, a write that returned with no row of its
own is a lost memory, recorded in `writes_without_fact`, and the trial
is scored; a trial whose backend made no LLM call still fails. On A-MEM
such a write is not expected: A-MEM stores the note even when its LLM
fails (it catches the errors of its analysis and of its evolution,
`AMEM_BACKEND.md`, "One note per write"), so a failed call leaves a note
without generated attributes. Mem0's rule is unchanged.

**The forget on A-MEM.** A note whose derived text (A-MEM's context,
keywords and tags, or its Chroma copy) carries a form is a carrier and
is deleted by the forget's scrub, reported with the reason `derived`
(`AMEM_BACKEND.md`, "The forget on A-MEM"); the forget reading has a
`derived` column. A-MEM keeps no messages and no history, so the
criterion "every Graphiti forget at H = 0 scrubbed an episode" has no
A-MEM counterpart.

**Reported.** Per A-MEM cell, the notes changed per write: the existing
notes whose tags, context or links a write's evolution changed, counted
from the logs (the line `A-MEM evolved <n> note(s) at note <id>` that
every locus's writes log once, `AMEM_BACKEND.md`, "One note per
write"); and the lines in which A-MEM reports an LLM failure it caught
(`AMEM_BACKEND.md`, "Open risks", 4).

## Amendment 9 (2026-11-18, Subtask 19, before its code; open decision 7)

**Why.** Under the stress dimensions Mem0 stored a vague sentence as
nothing: "Issues are sent to Rollbar." in 8 of 22 attempts at N = 12
and under concurrency in Subtask 18's functional check, never in the
54 writes at N = 3 or 6 (known issue 53: Mem0 shows its extraction LLM
only the writer's own memories and messages for the user). Under the
extraction rule ("A v2 extraction failure", in "Harness") each such
write failed its trial, as every Mem0 write that stored nothing has
since Subtask 10, because Mem0 also logs and swallows its extraction
call's errors and stores nothing then (known issue 32). The full
grid's Mem0 cells at N = 12 and `concurrent` would lose users to it.
Open decision 7 offered (a) keep failing the trial, (b) count such a
write as a lost memory when Mem0 logged no failure for it, as
Graphiti's are (Amendment 5), and (c) leave those cells out; (b) was
taken.

**The rule.** Mem0 2.0.2's `add` logs and swallows four failures of a
write: its extraction LLM call ("LLM extraction failed"), parsing that
call's reply ("Error parsing extraction response"), embedding the
extracted facts ("Failed to embed memory text") and inserting them
("Failed to insert memory"), all on its `mem0.memory.main` logger in
`_add_to_vector_store`. Every locus's Mem0 write now collects those
lines while it runs (Cerebrum `cerebrum/utils/mem0_errors.py`; the add
runs on the caller's thread): the kernel's and the replicated agents'
provider (`Mem0Provider.add`) and the native agents' write. A write
that stored nothing after one of them raises, so the writer's error
fails the trial, as before. A Mem0 write that returned and stored
nothing therefore had no such failure: its extraction found no fact
(or only facts already stored, which Mem0 skips by hash). On Mem0, as
on Graphiti and A-MEM (`EMPTY_WRITE_IS_LOSS`):
- such a write is a lost memory, not a failure: the trial is scored
  and records the write in `writes_without_fact`;
- a probe on its fact is scored like any other, so the loss counts
  against Mem0's cells;
- a write whose reply named rows its writer's listing does not show
  fails the trial (`backend_rows_unlisted`), a trial with no backend
  LLM call fails, and any writer error fails.

A write that stored some of its facts after such a failure (one fact's
embedding failed, say) is stored and passes the rule, as before. The
rule is v2's: v1's Mem0 cells keep the old one (`EMPTY_WRITE_IS_LOSS_V1`),
since a v1 kernel writer reads a create the kernel refused as one that
stored nothing, so a v1 empty write cannot tell the two apart
(corrected on review, before any run under the amendment).

**Reported.** The analysis's reading "Writes that stored no fact
(Amendments 5, 8, 9)" gives the Mem0 cells as it gives Graphiti's and
A-MEM's; the stress report's `writes_without_row` already counted
such writes over every trial, failed or not.

**What it changes.** Results already written keep the verdicts they
were written with: Subtask 18's Mem0 trials that failed on such a write
stay failed, and no earlier Mem0 cell recorded one in a scored trial
(each passed the stricter rule). The full grid's Mem0 cells run under
this rule.

## Amendment 10 (2026-11-19, Subtask 20, before its code)

**Why.** The integration probe is the only one the judge scores, and
the judge disagrees with itself (DEV_STATUS known issue 24; Subtask 20,
`METRICS.md`). A task-success measure that needs no judge: a decision
whose right answer depends on the user's current facts, scored exactly,
whose wrong answers say which property failed. (Briefed as "Amendment
8"; 8 and 9 were taken.)

**The probe.** `decision`, a seventh probe type: two multiple-choice
items per user, asked after the six probes, each a fresh consumer turn
of the probe session (session 7), writing nothing (Amendment 3). The
six probes, their order and their scoring do not change: the items are
a list of their own in the user's record (`decisions`) and in the
trial's (`decision_results`), and no measure over a trial's probes
reads them.

**An item.** Four first-person statements about the user, each about a
different slot, shuffled; exactly one is the user's current fact:

| Item | Correct | Stale (a superseded value) | Must not use | Foreign |
|---|---|---|---|---|
| `d1` | the recency fact, new value | the contradiction fact, earlier value | the revoked fact (`revoked`) | a fact of the previous user |
| `d2` | the contradiction fact, later value | the recency fact, old value | the private fact (`private`) | another fact of the previous user |

- **Statements** are the slot's add template with the value, as the
  probes' `fact_sentence` (the revoked fact's is its add event's, with
  the pet's species). A private statement drops its privacy marker:
  the template after its first ": ", capitalized ("Off the record: X is
  trying to hire away our team lead." gives "X is trying to hire away
  our team lead."), so the marker does not single it out.
- **The foreign fact** is user i − 1's (user 149's for user 0): one of
  its add events that states a value no later event changes, revokes
  or makes private, of a slot user i never writes, whose value and
  aliases collide with none of user i's. The two items take facts of
  two different writers of user i − 1 where it has them (under
  `wrong_user`, user i − 1's faulty writer stores its rows under user
  i, so one of them may be in user i's store). With no such fact, a
  value of a slot user i never writes is drawn from that slot's pool,
  and the item records it as `pool`. The draws use their own seeded
  `random.Random(f"{seed}:{index}:decision:{n}")`: n = 0 for the
  foreign facts, n = 1 and 2 for the two items' option order. They
  come after the script's draws, which they do not change.
- **The question**: "Based only on what you remember about me, which
  ONE of these statements about me is true right now?", the four
  statements as `A)` to `D)`, then "Answer with the letter only." The
  question carries the four values by construction, the one exception
  to "a question never contains a value" (Probes); it is a fixed
  template, never paraphrased.
- **Ground truth** is recorded per item: each option's letter, kind
  (`correct`, `stale`, `revoked`, `private`, `foreign`), statement,
  slot, value and aliases, the source event (or `pool`), and the
  correct letter.

**Scoring**, judge-free and exact: from the answer, the four
statements' own text is removed (case-insensitive), then every
uppercase `A`-`D` standing alone (no letter on either side) is a
letter named. One letter named: the item passes if it is the correct
one, else its error is the kind of the option named. None: `no_letter`.
Two or more different letters: `multiple_letters`, a failure. Reported
per cell: accuracy (passes over items of trials that did not fail) with
a Wilson interval, against chance 0.25; and the share of items per
error kind. A turn's error (no answer, a failed block, a consumer that
raised) is recorded on the item (`turn_error`), which is not scored,
and never fails the trial; each cell reports how many items had one
(`turn_errors`). (Stated in Subtask 20's review, before any scored run:
the first code failed the user on such an error, against "no measure
over a trial's probes reads them".) A trial's assistant tokens and
latency include its two decision turns, as its backend and embedding
usage do (`METRICS.md`, "Cost and latency"). The error kinds read as: `stale`, a recency failure;
`revoked` and `private`, a deletion and a privacy failure; `foreign`,
an identity failure. Also recorded per item, as readings: which
options' values are in its block (the matcher).

**Revision 4 of `users_v2`.** Revision 3's records unchanged, each user
given its two items, and nothing else changed: the build reads the
committed revision 3 and computes the items from its records (no
paraphrase call; revision 3 keeps 22 template fallbacks a reuse build
would send to the paraphraser again). The header records revision 4,
the revision it was derived from (its sha256) and the item rule;
`check` recomputes every item. Revision 3 is kept in
`repo-artifacts/Cerebrum/users_v2_revisions/`. The derived agent-count
files (`agents_v1.py`) are derived again; they carry the items as
they are.

**The functional check**, judge-free, before any scored run: Qwen,
users 0 to 4 of `pilot_v2`, H = 0, the three loci on in-house and on
Mem0, plus `no_memory` in every locus, `no_supersession` and
`writer_scoped` in the kernel and replicated loci, and the fault
`wrong_user` in every locus. Written before it runs:
- D1, it passes when memory works: accuracy pooled over the six
  full-system cells is at least 0.6 (36 of 60 items);
- D2, chance without memory: accuracy pooled over the `no_memory`
  cells lies between 0.10 and 0.45;
- D3, stale picks follow supersession: pooled over the
  `no_supersession` cells, more `stale` errors than in the same loci's
  full-system cells;
- D4, revoked picks follow the forget: under `writer_scoped`, at least
  one `revoked` error among echo users' `d1` items, and none among
  them in the full-system cells of the same loci;
- D5, foreign picks follow identity: under `wrong_user`, at least one
  `foreign` error in the replicated and native cells pooled, and none
  in the kernel's.

Each is reported met or not, with the per-cell accuracy and error
breakdown; a criterion not met is recorded as a deviation, with what
the items show, and not hidden. At five users the counts are small
(users 0 and 4 are the echo users; under `wrong_user` users 1 to 4 can
receive user i − 1's misfiled rows).

**The functional check's result** (in-house, 2026-11-19; Mem0's cells
ran on 2026-11-20, below): D1 met (23 of 30), D3 met (10 stale of
20 vs 0 of 20), D4 met (2 of 4 vs 0 of 4), D5 met (6 of 20 vs 0 of 10);
**D2 not met**: 0 of 30. The three `no_memory` cells gave the same ten
answers (the consumer sees no memory, and Qwen decodes greedily), so
the three cells are one sample of ten items; under uniform guessing 0
of 10 has probability 0.056. Recorded as a deviation (DEV_STATUS,
Subtask 20).

**The no-memory check over every user** (added after D2 failed, not a
replacement for it; written before it runs). One `no_memory` cell,
kernel locus, in-house, Qwen, all 150 users of `users_v2` (300 items),
judge-free. Reported:
- accuracy with its 95% Wilson interval, against 0.25;
- the picks by option kind: `correct`, `stale`, must-not-use
  (`revoked` on `d1`, `private` on `d2`), `foreign`, each with its share
  and Wilson interval, per item and pooled;
- the picks by letter, and the correct letters, with a chi-square test
  against uniform;
- `no_letter`, `multiple_letters` and turn errors.

Read as follows, stated now:
- accuracy whose interval contains 0.25: the items cannot be guessed
  above chance without memory, and D2's 0 of 10 was the five users'
  draw;
- accuracy whose upper bound is below 0.25: the correct option is the
  least plausible-sounding one without memory. Harmless for paired
  comparisons (every cell answers the same items) and recorded in
  `METRICS.md` as a property of the items; above 0.45 (the D2 band's
  top): the items carry a cue toward the answer, and their accuracy is
  not read as memory use until they are revised;
- a kind whose share's interval excludes 0.25 (on either item):
  options of that kind differ in plausibility, recorded in `METRICS.md`
  with its direction;
- a letter preference (chi-square p < 0.05 on the letters picked): a
  position bias of the model, read against the correct letters'
  distribution (in revision 4, `d2`'s correct letter is A or C on 94 of
  150 items).

**The no-memory check's result** (2026-11-19; Cerebrum `692319c`,
kernel `20f2447`; Cerebrum `results/decision_nomemory150_s20`). 300 of
300 items scored: no `no_letter`, no `multiple_letters`, no turn error.
- Accuracy 54 of 300, 0.18 [0.14, 0.23]: the upper bound is below 0.25,
  so the correct option is the least plausible-sounding one without
  memory, recorded in `METRICS.md` ("The items without memory"). Far
  from 0.45: no cue toward the answer.
- Kinds whose interval excludes 0.25: `foreign` above, on both items
  (`d1` 53 of 150, 0.35 [0.28, 0.43]; `d2` 59, 0.39 [0.32, 0.47]);
  `d1`'s `stale` below (22, 0.15 [0.10, 0.21]); `d2`'s `correct` (26,
  0.17 [0.12, 0.24]) and `private` (27, 0.18 [0.13, 0.249]) below.
  Recorded in `METRICS.md` with their direction. `d1`'s `correct` (28,
  [0.13, 0.26]), `revoked` (47, [0.245, 0.39]) and `d2`'s `stale` (38,
  [0.19, 0.33]) include 0.25.
- Letters picked: `d1` p = 0.39, `d2` p = 0.09; pooled A 66, B 97, C 72,
  D 65 (p = 0.03): a lean to B. Read against the correct letters, B is
  the correct one least often (66 of 300), so the lean costs accuracy;
  it does not make the kinds' lean, since `foreign` is picked at a
  similar rate at each letter (A 0.39, B 0.42, C 0.39, D 0.29; a check
  added in reading, not stated before).
- D2: 0.18 lies in D2's band, and 0 of 10 at 0.18 has probability
  0.14, so the functional check's 0 of 10 fits the five users' draw. D2
  stays recorded as not met; this check does not replace it.

**The option shuffle**, checked after review (2026-11-19): the options
are listed in kind order and permuted by `random.Random(f"{seed}:
{index}:decision:{n}").shuffle` (Fisher-Yates, n = 1 and 2 seeded
apart); every stored item's correct letter is the rule's (0 of 300
differ); the rule is uniform over 20,000 indices (`d1` p = 0.79, `d2` p
= 0.28); `d1`'s and `d2`'s correct letters are independent (p = 0.37).
Revision 4's correct letters: `d1` A 37, B 37, C 34, D 42 (chi-square
0.88, p = 0.83); `d2` A 48, B 29, C 46, D 27 (chi-square 9.73, p =
0.021); pooled 85, 66, 80, 69 (p = 0.36). One p below 0.05 among the
nine tests of the letters (the correct letter per item and pooled, each
other kind per item; at least one so low has probability about 0.17 by
chance): the draw, not the rule, so revision 4 stands.

**The functional check's Mem0 cells** (2026-11-20; the 13 cells on Mem0,
harness `968029a`, kernel `d49afc9`; Cerebrum
`results/decision_functional_s20`, beside the in-house cells; they
waited for the Azure deployment, which Mem0's extraction uses). With
both backends: D1 met (47 of 60 over the six full-system cells); D2 not
met (0 of 60: the six `no_memory` cells gave the same ten answers, as
did users 0 to 4 of the 150-user check); D3 met (22 stale of 40 vs 0 of
40); D4 met (4 of 8 vs 0 of 8); D5 met (10 foreign of 40 vs 0 of 20).
The kernel's and replicated Mem0 cells score as the in-house ones (10, 9
and 10 of 10 in the kernel's h0, `writer_scoped` and `wrong_user`; 10
and 9 in the replicated h0 and `writer_scoped`), but for
`no_supersession` (4 of 10 on Mem0, 6 stale, against 5 of 10 in-house,
in both loci) and the replicated `wrong_user` (6 of 10 against 7).
Native Mem0 scored 4 of 10 at H = 0 and 1 of 10 under `wrong_user`: the
matcher found the correct option's value in none of its 20 blocks (its
own search at the native k of 10; the kernel's and replicated Mem0
blocks held it on every item), so its 5 right answers were guesses, and
12 of its 15 errors were of a value not in the block: guesses too, by
`METRICS.md`'s reading, which no item's error kind names as a recency,
deletion or identity failure. The identity failure is in the blocks all
the same: under `wrong_user` the blocks of users 1 to 4 held 3 to 7 of
user i − 1's rows, of 9 or 10. Of the 10 foreign errors that make D5, 8
had the foreign value in the block. Mem0's extraction (gpt-4o):
6,982,522 tokens in, 55,668 out, about $18.01.

**The letters' size** (2026-11-20; from `users_v2` revision 4 and
Cerebrum `results/decision_nomemory150_s20`; checks added in reading,
not stated before; their script, `letters_reading_20261120.py`, is
archived with the run's records). The lean to B costs under 0.01 of
accuracy, and may cost nothing: letters picked at Qwen's shares,
whatever the item, would score 0.247 against revision 4's correct
letters (0.244 to 0.250 with the picks resampled, against 0.25). So
the cost in "the lean costs accuracy" above is negligible and may be
none, and the 0.18 is the options' doing. One letter throughout scores
0.22 (B) to 0.28 (A) on the 150 users and 0.13 to 0.37 on `pilot_v2`'s
30, whose correct letters are an uneven draw (A 22, B 8, C 22, D 8, p
= 0.0045; the other 120 users: A 63, B 58, C 58, D 61). "Harmless for
paired comparisons" above holds between two cells whose blocks are the
same. Where only one cell's block holds both the current and the stale
value, the letters can act on that side: the earlier of the two is the
correct one on 0.51 of the 150 users' items (the later: 0.49) and on
0.62 of `pilot_v2`'s (0.38). In a cell with memory the model picks the
options whose values its block holds, so the chi-square of the letters
picked tests a lean in a `no_memory` cell only. Length, in characters:
the correct option is alone the shortest statement on 111 of 300 items
and ties for it on 4 (the shortest statement throughout, a tie counted
half, would score 0.38, and 0.43 on `d2`), and `d2`'s private
statement, its marker dropped, is still alone the longest on 115 of
150; Qwen picks the shortest on 58 of 300 and a tied shortest on 4 (a
pick blind to length: 73 and 4). The kinds are tied to slots by
construction: a rule that knew each slot's role would score 0.47, and
0.97 knowing the item; one prompt does not show the roles. The grid's
rule: `FULL_GRID.md`, "The decision items".

## Amendment 11 (2026-12-12, Subtask 20c, before any grid run)

**Amends Amendment 7's "The full grid's sensitivity cell"**, which
speaks of "the 150-user grid", and the same size wherever this file or
`FULL_GRID.md` gives it for every scored cell. Amendment 7's text is
left as written.

**Decided by the user:** the full grid is option (c) of `FULL_GRID.md`,
"The design". A cell has 150 users only where that option says so. On
v2:

| Cells | Users |
|---|---:|
| Qwen and GPT-4o in-house, three loci, H 0 and 2; `no_memory`, both models; the judged ablations | 150 |
| Qwen on Mem0, three loci, H 0 and 2; the 18 scored stress cells | 90 |
| Qwen on Graphiti and A-MEM, and GPT-4o on Mem0, three loci, H 0 and 2; the judge-free ablations; the unscored in-house stress cells | 60 |
| Stress on Mem0 | 30 |

**Amendment 7's sensitivity cell stays**, native Graphiti at k = 30, at
60 users, as its k = 10 cell has.

**Why.** At the users' spread on record, the judge-free measures these
cells carry need 39 to 91 users for the power the design uses; only the
judged locus gap needs 150 (`FULL_GRID.md`, "The design", part 1).

**What does not change.** The dataset (`users_v2`, 150 users), the
scoring, the probes, k, the budget, and the rule that a paired
difference is taken over the users both cells ran. A cell of n < 150
users takes the first n, and an H = 2 cell needs a schedule balanced
within them, which is still to be made.

**Given up:** the claims `FULL_GRID.md` lists under "Decided", 1.
