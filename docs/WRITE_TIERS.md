# Write-Path Tiers (Subtask 12)

Before this subtask the novelty (write) gate had two outcomes: admit a
write when `max_sim < T`, otherwise drop it and keep nothing. A dropped
write left no trace except the episode log, and "almost novel enough" was
treated the same as "exact duplicate".

This subtask adds three tiers and a label for what each write changes.
It is **mechanism only**: later subtasks learn where the boundaries go.

| tier | condition | where the text lives |
|------|-----------|----------------------|
| **active** | `max_sim < T` (as before) | Mem0, no `tier` metadata |
| **probation** | `T <= max_sim < min(T + band, exact_duplicate_sim)`, band > 0, static/learner mode | Mem0, metadata `tier="probation"` |
| **shadow** | rejected, or expired from probation | learner sidecar `shadow_memories` only |

With the default config (`probation_band: 0.0`) no gate decision, stored
memory, prompt or injected content changes. Both golden tests pass
unchanged. The shadow store only records what was already being rejected.

## 1. Config

```yaml
memory:
  write_tiers:
    fact_typing: true            # label writes with fact_type
    shadow: true                 # keep rejected writes in the sidecar
    probation_band: 0.0          # 0.0 = probation off
    exact_duplicate_sim: 0.999   # at or above this is always rejected
    probation_max_injections: 3  # injections without a "used" label
    probation_max_trials: 10     # user's trials without being kept or injected
    shadow_cap_per_user: 500     # oldest shadow rows dropped first
```

Present in both `config.yaml` and `config.yaml.example`. Validated at
kernel startup by `WriteTiersConfig.from_config`
(`aios/memory/learner/write_tiers.py`): `probation_band >= 0`,
`exact_duplicate_sim` in `(0, 1.01]`, the three counts positive integers,
the two switches booleans, no unknown keys. Every problem is reported in
one `WriteTiersConfigError` naming the keys. A missing block gives the
defaults.

## 2. Fact typing (observation only)

`aios/memory/learner/fact_types.py` is a pure module:

```python
type_write(memory_type, text, nearest_text) -> (fact_type, fields_changed)
```

- **`profile` / `task_context`** (JSON objects): both texts are parsed
  and compared field by field. `fields_changed` is the sorted list of
  keys whose normalized values differ — strings trimmed and casefolded,
  lists compared as sets of normalized items, a key present on one side
  only counts as changed.

  | fact_type | when |
  |-----------|------|
  | `<type>:new` | no nearest memory |
  | `<type>:unchanged` | nothing changed |
  | `<type>:<field>` | exactly one field changed |
  | `<type>:multi` | more than one field changed |

- **`conversation`**, any other memory type, or text that is not a JSON
  object: `fact_type = memory_type`, `fields_changed = []`.

**Nearest text.** When the novelty probe ran, the nearest probe candidate
*of the same memory type* (so a profile write is never compared with a
conversation). Otherwise (none / native modes) the most recent admitted
write of that memory type for that user, from a bounded in-process cache
(2048 entries) filled on admits. No extra provider call is made.

**Keys are not aliased.** Saved profile writes use both `user_name` and
`name` for the same field. A write that differs from its nearest only in
that spelling is typed `profile:multi`; `key_alias_mismatch` reports it.

Write events carry `fact_type`, `fields_changed` and `nearest_memory_id`.
Nothing reads them back into a decision.

### Offline report over saved logs

`python scripts/fact_type_report.py logs/episodes/s11_*.jsonl
logs/episodes/smoke_*.jsonl` types every write that carries
`memory_text`, using the previous same-type write as nearest. Over the 12
saved runs (97 writes):

| run | writes | conversation | profile new / unchanged / multi | task_context new / multi |
|-----|--------|--------------|---------------------------------|--------------------------|
| s11_gatesoff | 15 | 5 | 1 / 3 / 1 | 1 / 4 |
| s11_gatesoff2 | 15 | 5 | 1 / 3 / 1 | 1 / 4 |
| s11_tuned | 15 | 5 | 1 / 1 / 3 | 1 / 4 |
| each 2-interaction smoke run (8 runs) | 6 | 2 | 1 / 1 / 0 | 1 / 1 |
| smoke_none_20261001_161531 | 4 | 1 | 1 / 1 / 0 | 1 / 0 |

- **16 of 33 profile writes (48%) are `profile:unchanged`** — the profile
  agent re-writes an identical profile about every other turn (Known
  issue 8, addressed in Subtask 13).
- **5 profile writes differ from their predecessor only in the
  `user_name` / `name` key** (1 in each gates-off run, 3 in s11_tuned),
  all typed `profile:multi`.
- No single-field type (`profile:<field>`, `task_context:<field>`)
  occurs in these logs: task-context updates always change several
  fields at once.

## 3. Shadow store

`LearnerStore` schema **v2** adds the table `shadow_memories`
`(namespace, shadow_id, run_id, trial_id, user_id, llm_core, memory_type,
fact_type, text, max_sim, threshold, nearest_memory_id, reason,
created_at)`. `reason` is `rejected` or `probation_expired`. v2 also adds
the probation lifecycle columns to `memory_stats` (`tier`, `user_id`,
`idle_trials`, `probation_payload`). An existing v1 sidecar is upgraded
in place on open; the migration test runs against a real v1 file
(`tests/modules/memory/_fixtures/learner_store_v1.sqlite`) and checks its
rows survive.

- Every novelty-gate reject gets a `shadow_id` on its write event, and
  the write-tier subscriber stores the row, when `write_tiers.shadow` is
  true and the subscriber is registered (kernel startup).
- Shadow rows are never in Mem0, never retrieved, never injected.
- Per-user cap `shadow_cap_per_user`; the oldest rows are dropped first.
- Miss attribution: a `write_gate` match sets `matched_memory_id` to
  `shadow:<shadow_id>` when the rejected write has one (null for logs
  from before this subtask).
- `python scripts/learner_store.py summarize --namespace <ns>` shows
  shadow counts by reason and memory type, and the tier counts.

## 4. Probation tier

Off by default. With `probation_band > 0` **under the static policy**
(and the future learner mode), a write the novelty gate would reject is
admitted with metadata `tier="probation"` when

```
T <= max_sim < min(T + probation_band, exact_duplicate_sim)
```

`max_sim >= exact_duplicate_sim` is always rejected. Policies without a
novelty probe (none, native) never produce probation. A probation memory
is retrieved and injected exactly like an active one.

**Lifecycle** (`WriteTierSubscriber`, an episode-log subscriber — off the
request path, never raises; state in `memory_stats`, so it survives a
restart):

| trigger | action | `tier` event |
|---------|--------|--------------|
| first `usage` label `used: true` | metadata `tier="active"` | `{memory_id, action: "promote", reason: "used"}` |
| `probation_max_injections` injections with no `used` label | deleted from Mem0, shadow row `probation_expired` | `{memory_id, shadow_id, action: "expire", reason: "max_injections"}` |
| `probation_max_trials` of the user's trials (closed by `reward`) without being kept or injected | same | `... reason: "max_trials"` |

**Idle trials.** A trial is idle for a probation memory unless the
memory was **kept by the similarity gate** (its id is in the retrieval
event's `kept_ids`) or **injected**. Being kept or injected resets the
count to 0. Merely appearing as a retrieval *candidate* does not: the
Mem0 provider returns the user's stored memories as candidates on every
trial, so under a strict similarity threshold a probation memory was a
candidate every trial, never kept, never injected, never labeled — and,
as first specified ("trials without being retrieved"), could neither be
promoted nor expire. The probation smoke run showed exactly that (7
probation memories, 12 candidate appearances, 0 kept, 0 injected).
`test_candidate_every_trial_but_never_kept_expires` reproduces that
shape and fails on the first version. The `memory_stats.retrieved`
counter still counts candidate appearances. A trial during which the
memory was written does not count as idle. If the delete fails, the memory stays on
probation and is retried on the next event — a memory still in the store
is never shadowed.

`scripts/episodes.py` prints a "Write tiers" section (per-trial probation
writes, promotions, expiries). `scripts/check_episodes.py` gained the
`write_tiers` invariant: every write carries `fact_type`; gated rejects
carry a `shadow_id` when shadow is on; tier events have a valid action;
promoted and expired ids were admitted as probation and changed tier
once. The `store_count` invariant allows the count to drop by the number
of expiries.

### 4.1 Promotion keeps the rest of the metadata

Promotion calls `Mem0Provider.set_user_memory_metadata(memory_id,
user_id, {"tier": "active"})`. Mem0 keeps the memory text (`data`),
`user_id`, `memory_type`, `owner_agent`, `sharing_policy` and its own
hash / timestamps in the **same** Chroma metadata dict, so an update that
replaced the dict would make the memory unreadable.

`tests/modules/memory/test_promotion_metadata.py` checks this against a
real Mem0 + ChromaDB store in a temporary directory (no kernel; needs a
local Ollama for the embedder, skipped otherwise): add a probation
memory, promote it, then compare the raw Chroma record.

- **ChromaDB 1.5.8 merges** metadata on `collection.update`, so the
  original one-key update did not lose anything: `data`, `user_id`,
  `memory_type`, `owner_agent`, `sharing_policy` and the embedding are
  identical before and after, `tier` is `active`, and the memory is still
  returned by `retrieve_memory` and counted by `count_user_memories`.
  That test passed against the original code.
- **What the test did catch:** `collection.update` silently ignores an
  id that is not in the collection, so the original code returned `True`
  for a memory that does not exist (a promotion reported as done when
  nothing was changed). `test_unknown_memory_id_is_not_reported_as_promoted`
  fails against the original code.
- **Fix:** the method now reads the existing metadata first, returns
  `False` when the id is absent, and writes the merged dict. The result
  no longer depends on whether the installed ChromaDB merges or replaces.

### 4.2 Probation is not applied under LinUCB

**Decision:** under `gate_policy.mode: linucb`, a `probation_band > 0`
logs one startup WARNING and no write is ever admitted on probation.
Probation runs under `static` and the future `learner` mode
(`PROBATION_POLICY_MODES` in `write_tiers.py`).

**Why.** Tracing a near-miss through `LinUCBPolicy` with probation
applied:

1. `_decide_novelty` selects an arm, finds `max_sim >= threshold`, and
   returns a decision with `admit=False`, `forced=False`,
   `decisive=False` (decisive requires an admit).
2. The manager then overrides the reject and admits on probation. So
   `on_write_outcome(admitted=False)` is **not** called: the arm gets no
   confidence-scaled reject reward, and the reject's `max_sim` never
   enters that arm's reject history (the history that reward is ranked
   against).
3. The write succeeds, so the same decision is recorded in
   `_pending_reward_decisions` under the new memory id — the ledger of
   *admits*. When a trial reward later credits that memory, `update`
   sees `decisive=False`, zeroes this decision's reward (P2-C), and still
   counts it in the equal split — so the arm receives a zero-reward
   update for an admit it did not choose, and the trial's other decisions
   are diluted.
4. The write-side trace would label it `forced=True` (`max_sim >=
   threshold`), which means "bootstrap fail-open" everywhere else.

So the bandit would be told that an arm which rejected had admitted, and
would lose the reject signal it was owed. That is not consistent with the
credit rules in `GATE_POLICY_INTERFACE.md`, and making it consistent
means defining what reward a probation outcome is worth — a learning
design question, not a mechanism one. Static mode has no reward loop, so
nothing there depends on the reject staying a reject.

**Tests** (`ProbationUnderLinUCBTest` in `test_write_tiers.py`): with a
LinUCB arm pinned to 0.68 and `max_sim = 0.8` inside a 0.2 band, the
write is rejected, gets a shadow id, the policy sees exactly one reject
outcome, and nothing is recorded as an admit; the same write under static
goes to probation; the WARNING is logged once for linucb + band and not
for any other combination. The first test fails if `linucb` is added to
`PROBATION_POLICY_MODES`.

This narrows the original Step 3 wording ("a policy that runs the novelty
gate (static, linucb)").

## 5. Smoke suite

`scripts/e2e_smoke.py` gained:

- a **`shadow_store`** check on every mode: each rejected write in the
  episode log has its row in the run's shadow store;
- **`--probation-pass`**: one more run after the selected modes — static
  mode with `probation_band=0.4`, 4 interactions — with a
  **`probation_accounting`** check that every memory admitted on
  probation is accounted for (promoted, still on probation, or expired
  with a `probation_expired` shadow row), and that at least one write was
  admitted on probation;
- a scratch learner sidecar per run under the artifacts directory, so
  smoke runs never write into the dev sidecar.

**Result** (`logs/smoke/20261006_155756/report.txt`, qwen2.5:7b):
**OVERALL: PASS** — every check green on all five runs, including
`write_tiers`, `shadow_store`, `store_count_crosscheck` and
`no_kernel_leftover`; `config.yaml` restored byte-identical.

| run | novelty rejects → shadow rows | probation |
|-----|-------------------------------|-----------|
| none | 0 (no gate) | — |
| static | 3 → 3 | — |
| linucb | 3 → 3 | — |
| native | 0 (no gate) | — |
| probation (static, band 0.4, 4 interactions) | 2 → 2 | 7 admitted; 0 promoted, 7 still on probation, 0 expired |

The probation pass admits on probation and accounts for every memory,
but in 4 interactions none was promoted or expired, so the smoke suite
does not exercise those two transitions end to end; the unit tests do
(`ProbationLifecycleTest`), and live run (b) below reports what happened
over 8 interactions.

## 6. Live validation

qwen2.5:7b assistant (and 3-score judge), missing-fact judge
gpt-5.4:azure, static tuned thresholds (qwen novelty 0.6, similarity 0.9,
redundancy 0.7), 1 user × 8 interactions, `--missing-facts all`. Three
runs, 2026-10-06, driven through the smoke suite's `run_mode` (scratch
sidecar, kernel reaped, config restored). All three passed every smoke
check (episode invariants incl. `write_tiers`, `store_count` cross-check,
`shadow_store`, `miss_events_present`, kernel log clean, no kernel left
over; `probation_accounting` on (b) and (c)). Artifacts:
`logs/live/s12_{a,b,c}_*` (gitignored).

**The synthetic user differs in every run** (Known issue 7, fixed in
Subtask 13), so the runs are compared **qualitatively only**. Each run is
8 trials of one user; none of the differences below is a measured effect
size.

| | (a) band 0.0 | (b) band 0.30, max_trials 3 | (c) as (b) + qwen similarity 0.51 |
|---|---|---|---|
| writes | 24 | 24 | 24 |
| admitted active | 3 | 3 | 2 |
| admitted on probation | 0 | 10 | 4 |
| rejected → shadow rows | 21 | 11 | 18 |
| promotions | — | 0 | 1 (`used`) |
| expiries | — | 5 (all `max_trials`) | 1 (`max_trials`) |
| still on probation at end | — | 5 | 2 |
| final store size | 3 | 8 | 5 |
| memories injected per trial | 0 | 0 | 1–2 |
| misses (total) | 58 | 64 | 18 |
| — `retrieval_gate` | 49 | 57 | 10 |
| — `write_gate` | 9 | 7 | 1 |
| — `injected_unused` | 0 | 0 | 7 |
| mean 3-score reward (qwen judge) | 2.3 | 2.0 | 4.1 |

### Run (a): band 0.0

- **Fact types** (24 writes): `conversation` 8; `profile:new` 1,
  `profile:unchanged` 4, `profile:multi` 3; `task_context:new` 1,
  `task_context:multi` 7. All 3 `profile:multi` writes changed only
  `["name", "user_name"]` — the key spelling, not a value.
- **Decisions:** 3 writes were admitted (the first profile and
  task-context writes in trial 0, one conversation in trial 3); the other
  21 were rejected. The 4 `profile:unchanged` writes had `max_sim = 1.0`.
- **Shadow rows:** 21, all `reason="rejected"` — conversation 7,
  profile 7, task_context 7.
- **Misses:** 58 = `retrieval_gate` 49 + `write_gate` 9. **All 9
  `write_gate` misses carry a `shadow:<id>`** (7 `task_next_step`, 2
  `task_blocker`; all matched lexically against a rejected task-context
  write). Nothing was injected in any trial: the 0.9 similarity threshold
  kept no candidate, which is why `retrieval_gate` dominates.

### Choosing the band for (b)

17 of run (a)'s 21 rejects are not exact duplicates (`max_sim < 0.999`).
Their `max_sim`, sorted:

```
0.604 0.623 0.636 0.807 0.810 0.831 0.858 0.895 0.900 | 0.905 0.906 0.910 0.910 0.967 0.967 0.967 0.983
```

**Band = 0.30**, i.e. upper bound `T + band = 0.90`: 9 of the 17 (53%)
fall inside, and 0.90 sits in the gap between 0.8995 and 0.9051. The
half inside is all 7 conversation rejects plus 2 task-context rejects;
the half outside is 5 task-context rejects and the 3 alias-only profile
writes (0.967).

### Run (b): band 0.30, `probation_max_trials: 3`

- 10 writes went to probation (7 conversation, 3 task_context); 11 were
  rejected (5 `profile:unchanged`, 2 alias-only `profile:multi` at 0.964,
  4 task_context above 0.90).
- **0 promotions.** As in (a), nothing was injected (similarity 0.9), so
  no memory was ever labeled.
- **5 expiries, all `max_trials`** (trials 4, 5, 6, 6, 7): each memory
  had been a retrieval candidate on its idle trials (24 candidate
  appearances across the run) and was never kept. With the first idle
  rule these would have stayed on probation indefinitely. Each expiry
  deleted the memory from Mem0 and wrote a `probation_expired` shadow
  row (conversation 4, task_context 1).
- Final store 8 (3 active + 5 on probation), against 3 in (a); the
  `store_count` cross-check matched the direct count.
- Misses: 64 = `retrieval_gate` 57 + `write_gate` 7 (all 7 with shadow
  ids). Probation changed what was stored, not what reached the prompt.

### Run (c): as (b), qwen similarity threshold 0.51

- With the similarity gate at 0.51, 1–2 memories were injected on every
  trial and every injected memory was labeled used.
- 4 writes went to probation (3 conversation, 1 task_context). This
  user's conversation writes were closer to each other than in (a)/(b)
  (5 of 8 above 0.90), so fewer fell in the band.
- **1 promotion:** the conversation memory admitted on probation in
  trial 0 was injected and labeled used in trial 1 and became active
  (Mem0 metadata `tier="active"`; it was injected 6 more times after).
- **1 expiry (`max_trials`):** a conversation memory admitted in trial 3
  was never kept or injected and expired at trial 6. 2 were still on
  probation at the end (admitted in trials 6 and 7).
- Final store 5. Misses: 18 = `retrieval_gate` 10 (8 of them
  `profile_style`), `injected_unused` 7, `write_gate` 1.

### What the runs show, and what they don't

- The mechanism works end to end on a live kernel: shadow rows for every
  reject, `write_gate` misses traced to a shadow id, probation admits,
  one promotion on use, six expiries by `max_trials`, store accounting
  consistent throughout.
- **No expiry by `max_injections` occurred live** (in (c) every injected
  memory was labeled used). That path is covered by unit tests only.
- The large difference between (c) and (a)/(b) — misses 18 vs 58 / 64,
  reward 4.1 vs 2.3 / 2.0 — comes with the similarity threshold change
  (memories reach the prompt at all), on a different user. It says
  nothing about probation's own effect; (a) vs (b), which differ only in
  the band (and the user), show no visible change in misses or reward.
- With the tuned qwen similarity threshold (0.9), probation cannot
  promote anything, because nothing is injected. Whether the band helps
  can only be judged once injection happens and the dataset is fixed
  (Subtask 13).

## 7. Files

- `aios/memory/learner/fact_types.py` — `type_write`,
  `key_alias_mismatch`.
- `aios/memory/learner/write_tiers.py` — `WriteTiersConfig`,
  `WriteTierSubscriber`, `register_write_tiers`, `probation_allowed`,
  `probation_policy_warning`.
- `aios/memory/learner/store.py` — schema v2, `shadow_memories`,
  probation fields and methods.
- `aios/memory/learner/episodes.py` — write-event tier fields, the `tier`
  event.
- `aios/memory/learner/attribution.py` — `shadow:<id>` on `write_gate`
  matches; expired probation memories.
- `aios/memory/manager.py` — `_write_tier_info`, `_probation_admits`,
  `_init_write_tiers`, `set_memory_tier`, `delete_memory`.
- `aios/memory/providers/mem0.py` — `tier` metadata on add,
  `set_user_memory_metadata`, `delete_user_memory`.
- `scripts/fact_type_report.py`, `scripts/episodes.py`,
  `scripts/check_episodes.py`, `scripts/learner_store.py`,
  `scripts/e2e_smoke.py`.
- Tests: `test_fact_types.py`, `test_write_tiers.py`,
  `test_promotion_metadata.py`, `test_e2e_smoke_probation.py`.
