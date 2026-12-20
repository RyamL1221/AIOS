# The full grid

Subtask 23 runs the final evaluation, the full grid: every scored cell
at the users option (c) gives it ("Decided" below; `BENCHMARK_V2.md`,
Amendment 11). This file holds what is decided before then, and the
design the decision came from (Subtask 20c).
It is not the grid's pre-registration: Subtask 23 writes the cell
list, the rules and the analyses before any grid run, and fills in the
sections marked open.

Started 2026-11-16 (Subtask 18 housekeeping).

**No grid cell has started, and none starts yet** (the user,
2026-11-25). Two things come first:
- the grid's size and budget, decided on 2026-12-12 but for the
  extractor ("The design" below; "Size and cost" is the earlier
  estimate it starts from);
- Subtask 20b, the guarantee fixes (`GUARANTEES.md`): no grid cell runs
  on a kernel whose claimed properties are false. Its fixes change the
  library's `PIPELINE_VERSION`, so every earlier result is on the
  previous version and the grid re-runs every cell.

## The design (Subtask 20c, step 1, 2026-12-12)

Written as a proposal and decided the same day: "Decided", next, holds
the rulings. Parts 1 to 6 are the proposal as the user read it, except
where they say otherwise. Where they or the rulings change "Cells
decided so far", "Size and cost" or "The two judges" below, the rulings
hold.
Every number comes from recorded results, recomputed from the trial
files or quoted with its source; no model, kernel or judge ran. The
public prices and retirement dates were read on the web. The scripts
and their output are in `repo-artifacts/AIOS/s20c_design/`.

### Decided (the user, 2026-12-12)

**1. Option (c)** (part 3) is the full grid: 170 cells, 16,950
user-trials, about $1,130 and 10.8 days, or $1,280 and 12.4 days with
the re-run allowance. The paper gives up these claims:
- 150 users for every scored cell: only the cells part 3 (c) lists at
  150 have them;
- stress results on Mem0 beyond concurrency and a wrong-user writer,
  and those two at 30 users; stress results on Graphiti and A-MEM;
- judged scores for agent count, for GPT-4o under stress, and for
  stress on Mem0: 18 of the 60 stress cells are judged, Qwen's
  in-house ones at N = 6;
- the judged effect of the token budget and of the threshold on GPT-4o:
  Qwen only;
- v2 results for Llama, and for GPT-4o on Graphiti and A-MEM; v1
  results for Llama beyond in-house, and for GPT-4o on Graphiti;
- the H = 1 level on Graphiti, and H = 1 on v2;
- v1's judged gap on A-MEM at the grid's commit;
- latency under load.

**2. The decided rules this changes are changed:**
- users: 150 only where (c) says (`BENCHMARK_V2.md`, Amendment 11,
  which amends Amendment 7);
- the second judge scores every judged answer, not a 30% subset
  (`METRICS.md`, "Amendment, 2026-12-12"). "The second judge's subset"
  below is kept as the record of the earlier rule;
- the scored stress runs are the 18 that (c) lists;
- the `budget` and `threshold` ablations are judged on Qwen only;
- the confirmatory ablation of Graphiti and of A-MEM is `forget_scope`.

**3. Step 2 runs, in three windows.** Each is approved apart, by the
user's yes for that window, after its cost statement. A ceiling is not
an approval.

| Window | Extractor | Ceiling | Runs when |
|---|---|---:|---|
| (a) | gpt-5.4-nano | $10 | first |
| (b) | gpt-5.4-mini | $35 | nano failed |
| (c) | gpt-4o, the reference | $99 | a candidate passed every absolute line |

The total ceiling stays $144.
- **The absolute lines** need no reference: `revoked_value_rows`, the
  deletion probe, and `private_value_rows` in a shared row, each 0
  trials in every cell the line names. They are read after each cell.
  A candidate that breaks one has failed: its window stops there, and
  no reference is run for it.
- **After window (c)** the paired and relative lines decide, as part 2
  has them.
- **This order changes when the reference is paid for, not the rule**,
  but for consequence (i) below. Before it, the reference was to run
  whatever the candidates did.
- **Two consequences of the order, recorded before any run.** (i) Part 2
  had `private_value_rows` as "no more trials than gpt-4o", and let a
  line of 0 that gpt-4o itself breaks become "no more than gpt-4o".
  With no reference yet, neither can save a candidate on these three
  lines: 0 is the line. gpt-4o meets it where that can be read today.
  In the Graphiti stores of the two v2 smokes (Subtasks 16 and 17, H =
  0), no row but a private statement's own carries its value, in 0 of
  60 kernel and 0 of 60 replicated user-trials (the first 30 users,
  each twice); on Mem0, in 0 of 25 kernel trials (Subtask 20b: five
  users, each under five conditions). None is one of the test's users.
  (ii) If nano passes the absolute lines and then fails a
  relative one, window (b) opens after window (c), on the reference
  already paid for.
- **Read before window (c) is asked for:** the candidate's writes that
  stored no fact, and whether one of them states a fact later revoked.
  Part 2 accepts none of those whatever gpt-4o does, so a candidate
  with one cannot pass. The window's report says so, and the user
  decides whether a reference is still worth its price. It also shows
  the candidate's own values on every line the reference will decide.
- **Three settings the review of the tooling forced** (2026-12-12,
  before any run; the user may overrule them):
  - *The candidates' Azure API version is 2024-10-21*, their own
    (`memory.backend_llm.api_version`). Graphiti and A-MEM ask for a
    JSON schema. At the project's version, 2024-02-15-preview, LiteLLM
    turns that into a forced tool call for gpt-4o, but sends it as it is
    for a gpt-5 model, and Azure is reported to refuse it before
    2024-08-01-preview. gpt-4o keeps the project's version, as in every
    recorded run. So each extractor is tested as the grid would call it,
    and the two are not called alike.
  - *One user (89) on each backend comes first in a candidate's window*,
    $0.07 with nano, read only for whether the calls work. It decides
    nothing. Azure's answer to these requests cannot be known offline.
  - *A trial that fails on the extractor's reply is the extractor's
    loss*, not a gap: a reply that is no JSON or not the schema's, or
    v1's write that stored nothing. It counts as one lost write, no
    value in any block and coverage 0, and is never run again. Part 2
    did not say. Left open, such a cell could have been drawn again
    until it lost nothing. One case stays unclear: v1 cannot tell a write
    that stored nothing from one the kernel refused (`BENCHMARK_V2.md`,
    Amendment 9), and counts both. A trial that fails for any other
    reason stops the cell. That cell, and one set aside because Azure
    refused or dropped a call, runs again only on the user's word, and
    is paid for again.

**4. The gpt-4o retirement date is unconfirmed.** The proposal read
2027-04-14 on Microsoft's public schedule; the public pages disagree.
The date that counts is the one shown on the deployment itself, which
the user will report. Until then nothing here is planned around it:
where the parts below name 2027-04-14 they quote that page, and the
order of the grid's cells does not depend on it.

**5. Step 2 is parked, and the grid's extractor is gpt-4o** (the user,
2026-12-12). gpt-5.4-nano and gpt-5.4-mini cannot be deployed on this
project's Azure resource. No window was run and nothing was spent, so
item 3's windows are closed and its rule was never applied.
- The grid extracts with gpt-4o, as every recorded run did:
  `azure_openai/gpt-4o`, temperature 0, seed 20261105, the project's API
  version. Option (c)'s $1,130 already assumes it.
- The test's tooling stays (`scripts/run_extractor_test.sh`, Cerebrum
  `extractor_test.py`) for a cheaper model that can be deployed later.
- gpt-5.4, which is deployed, is the fallback candidate for one case
  only: gpt-4o's retirement date, still unconfirmed (4), falling before
  the grid can finish. It would first have to pass a test of its own;
  the windows above do not cover it.
- For the advisor: whether a gpt-5.4-nano deployment can be had. With it
  the test can run as written, and passing would save about $849 of the
  grid's extraction.

**In short** (the proposal).
- **Recommended: option (c)**, 170 cells and 16,950 user-trials: about
  $1,130 and 10.8 days on this laptop (about 8 to 15 at its fastest and
  slowest recorded speeds), or $1,280 and 12.4 days with a 15% allowance
  for re-runs. The grid as sized is $12,580 and 58.9 days.
- **150 users is right for the judged locus gap and too many almost
  everywhere else.** Most judge-free measures need 39 to 91 users.
- **The cheaper grid does not depend on a cheaper extractor.** With
  gpt-4o kept, extraction is $927 of (c)'s $1,130. A cheaper model
  would save at most about $850, and needs a deployment this project's
  config does not have.
- **There may be a deadline.** Microsoft's public schedule retires
  gpt-4o `2024-11-20`, this project's GPT-4o assistant and its
  extractor, on 2027-04-14 (**unconfirmed**: "Decided", 4). After its
  retirement no cell that uses it can be run or repeated on Azure. The
  same page gives 2027-09-02 for the primary judge, gpt-5.4.

### 1. Power

**Method.** Judged differences: a two-sided paired t test at 0.05 over
users, on the primary judge's own score (`s20_rejudge`), with the
standard deviation of the per-user difference in the stored runs.
Binary outcomes: the exact McNemar test at 0.05. "Needed" is the users
per cell for 0.80 / 0.90 power.

**Two minimum effects are pre-registered**: +0.25 judge points
(`PILOT.md`) and +0.05 accuracy (`EXTERNAL_BENCHMARK.md`). Nothing
registers one for the judge-free measures or the ablations. For those
this section uses a difference of 0.15 in a pass rate with no reversal,
a planning value Subtask 23 would have to register.

| Claim | Comparison that carries it | Observed (users) | SD | Needed at +0.25 | Needed at half the observed effect |
|---|---|---|---:|---|---|
| C1, C3 judged, Qwen | kernel − replicated at H = 2, pooled over Mem0 and in-house: Profile; Integration | +0.95; +0.97 (30) | 1.25; 1.15 | 200 / 267; 169 / 225 | 57 / 75; 47 / 62 |
| the same, GPT-4o | the same | +1.18; +1.20 (30) | 1.62; 1.60 | 330 / 442; 322 / 430 | 62 / 82; 58 / 77 |
| C3, growth with H | H2 − H0 of that difference, Qwen | +1.00; +0.93 (30) | 1.32; 1.23 | 221 / 295; 192 / 257 | about as the rows above |
| the same, GPT-4o | the same | +1.15; +1.13 (30) | 1.70; 1.71 | 364 / 487; 370 / 495 | about as the rows above |
| C1, against native, Qwen | kernel − native at H = 2, pooled: Profile; Integration | +0.58; +0.68 (30) | 1.49; 1.44 | 281 / 376; 261 / 349 | 210 / 280; 143 / 191 |
| the same, GPT-4o | the same | +0.98; +0.97 (30) | 1.94; 1.93 | 475 / 635; 472 / 631 | 125 / 167; 127 / 169 |
| C2, backends | kernel − replicated at H = 2 on Graphiti, Qwen, hybrid score: Profile; Integration | +0.73; +1.00 (30) | 1.34; 1.15 | 228 / 304; 169 / 225 | 108 / 144; 44 / 58 |
| C2, C3 judged on v2 | any paired difference of the v2 integration score | +0.17 [−0.31, +0.65], kernel − replicated on A-MEM at H = 0 (30) | 1.29 | 210 / 280 | no effect to halve |
| C4, judged | block format and order, v2 integration score | none on v2; Subtask 9c on v1: +0.30 (30) | 1.29 on v2, 0.70 on v1 | 210 / 280; 63 / 84 at the v1 SD | 172 / 229 at the v1 SD |

The judge-free comparisons:

| Claim | Comparison that carries it | Observed (users) | Needed |
|---|---|---|---|
| C1, guarantees | v2 at H = 0, kernel against native: deletion, recency, contradiction | kernel-only passes 9, 20, 12 of 30 in-house; 4, 22, 30 Mem0; 10, 13, 13 A-MEM; 7, 0, 4 Graphiti; one reversal in all | at 0.15: 52 / 60. At 4 of 30: 58 / 68. Graphiti's recency shows no gap |
| C1, C3 on v2 at H = 2 | kernel against replicated: recall, recency, contradiction | not measured above 5 users; the schedule's share of V2 and V4 consumers, 0.20, is the expected gap | at 0.20: 39 / 45; at 0.15: 52 / 60; at 0.10: 78 / 91 |
| C2, outside benchmark | LongMemEval, kernel − replicated at H = 2 | +0.071, 22 against 5 (240) | at +0.05 with that reversal rate: 309 / 397. Done; 240 is its ceiling |
| C2, second runtime | LangGraph, shared − replicated, keyword score | +0.53, +0.73 (30) | done: REPRODUCED |
| C3, floods | `memories_missing`, replicated at F = 10; 50 | +0.60; +1.03, SD 1.04; 1.25 (30) | at half of it: 98 / 130; 48 / 64 |
| C3, concurrency | outcomes lost outside the kernel | 2 of 30 | at that rate: 118 / 137 |
| C4 | each switch's own measure (`s19`): barrier, identity, quota, forget scope | +18.1 late writes, +4.03 rows, +4.72 rows, +0.67 carriers; SD 4.6, 2.2, 1.7, 0.95 (30) | at half of it: 5 / 6; 12 / 15; 7 / 8; 66 / 87 |

**Where 150 is more than needed.** Every judge-free comparison of v2,
the stress dimensions and the ablations. 60 users give 0.90 power at a
difference of 0.15 if no user goes the other way (with 3% reversals it
takes 76 / 96). They bound a rate observed as zero at 6.0% (95%,
exact; 4.0% at 90 users, 2.4% at 150). Kernel against replicated on
in-house at H = 0 needs almost none: their blocks are byte-identical.

**Where 150 is not enough.** At +0.25 no judged cell reaches 0.80 with
the pilot's plain t test. At 150 users the power is 0.68 and 0.75 on
Qwen (Profile, Integration), 0.47 and 0.48 on GPT-4o, and 0.35 to 0.56
against native. The datasets hold 150 users, so no option can add more.
At +0.50 they give 0.96 or more against replicated and 0.88 or more
against native. On v2's integration score, with its one recorded SD,
60, 90 and 150 users give 0.31, 0.44 and 0.65 at +0.25, and 0.84, 0.95
and 1.00 at +0.50. So the judged v2 and stress scores are descriptive
at 60 and 90 users: they show a large gap, and a missing one proves
nothing.

**One analysis choice recovers part of it.** At H = 2 the gap sits in
users the schedule names in advance: the 13 of 30 with a V2 or V4
consumer or a V2 writer have mean gaps of +1.8 to +2.8, the other 17
have −0.1 to +0.3. With the consumer's variant and a V2 writer as
terms in the model, the residual SD falls to 1.02 and 0.79 (Qwen) and
0.82 and 0.99 (GPT-4o), and at +0.25:

| | Qwen Profile | Qwen Integration | GPT-4o Profile | GPT-4o Integration |
|---|---:|---:|---:|---:|
| Needed | 133 / 177 | 81 / 107 | 87 / 115 | 126 / 167 |
| Power at 150, plain t → adjusted | 0.68 → 0.85 | 0.75 → 0.97 | 0.47 → 0.96 | 0.48 → 0.87 |
| The same, residual SD by leave-one-out | 0.72 | 0.85 | 0.85 | 0.70 |

The last row is the safer reading: two of the four reach 0.80.

Subtask 23 would have to pre-register this adjusted interval before any
grid cell runs. The plain interval stays beside it.

**A limit no number of users removes.** The pilot's rule also asks for
a mean of at least +0.25. If the true gap is exactly +0.25, the
estimate clears that line half of the time at any sample size. The
power above is for the interval excluding 0.

**Part of the spread is the primary judge.** Where the kernel's and
replicated's answers are the same text (23 of 30 in-house Qwen users at
H = 0), gpt-5.4 still scored them differently in 30% of Profile and 22%
of Integration pairs (SD 0.77 and 0.69); Claude in 0% and 13% (0.00 and
0.34).

**Assumptions.**
- The 30 pilot users' SDs hold for all 150. Not checkable: no judged
  cell has more than 30 v1 or v2 users.
- Users are independent.
- **A part of the users is balanced only if it is chosen to be.** At
  H = 2 the committed 150-user v1 schedule is shuffled over all 150: its
  five blocks of 30 hold 3, 6, 7, 7 and 7 V2 or V4 consumers. So every
  v1 cell at H = 2 runs all 150 users. v2 has no H = 2 schedule yet. It
  must be written balanced within each block of 30, or the 60- and
  90-user cells below do not have the 0.20 share assumed above.
- The adjustment's terms were chosen after seeing the pilot, with 7
  parameters on 30 users. Its gain is probably overstated. The
  leave-one-out row corrects for the number of parameters, not for
  choosing the terms on the same users.
- v2 at H = 2 loses a value probe for each V2 or V4 consumer, as v1
  does. Five users support this, no more.
- No correction for testing several claims.

### 2. The extraction model

**What is deployed, as far as the config says.** Two Azure models,
`gpt-4o` and `gpt-5.4`, and nothing cheaper. gpt-5.4 is no saving: the
same input price and 1.5 times the output price. On this laptop Ollama
holds `qwen2.5:7b`, `llama3.1:8b`, `gemma2:9b`, `deepseek-r1:8b`,
`qwen2.5:1.5b` and `qwen2.5:0.5b`. Whether the Azure resource has other
deployments cannot be told without a call ("Needed from the user").

**The recorded cost may overstate the bill.** Mem0 sends one fixed
system prompt of 7,606 tokens with every extraction, 97% of the 7,849
input tokens a call, 17.8 calls a v2 user. Azure discounts a repeated
prefix of 1,024 tokens or more, by default, for GPT-4o models; OpenAI's
list gives half price. The cost records neither apply nor record it. If
every such prefix was cached, the $574.12 was billed at about $193
less, and a Mem0 v2 user costs $0.19, not $0.36. Reports of Azure
caching less than expected exist. Only the invoice settles it.

**Candidates.** Prices per million tokens, input / cached input /
output. Extraction cost with no cached discount, for options (b) and
(c), against $418 and $927 with gpt-4o.

| Model | Price | (b) | (c) | Retired, by the public page (unconfirmed) | Risk |
|---|---|---:|---:|---|---|
| gpt-4o (now) | 2.50 / 1.25 / 10 | $418 | $927 | 2027-04-14 | known: on Mem0, 0 of 2,136 writes lost in the four 30-user smoke cells of the kernel and replicated loci, and no revoked row kept; on Graphiti, 3 of 720 lost in a check, all in replicated at H = 2 (`BENCHMARK_V2.md`, Amendment 5); on Mem0, one vague sentence lost in 7 of 16 writes at N = 12 and 1 of 6 under concurrency (known issue 53) |
| **gpt-5.4-nano** | 0.20 / 0.02 / 1.25 | $36 | $78 | 2027-09-21 | never tried here; the smallest of the family, so known issue 59 first |
| **gpt-5.4-mini** | 0.75 / 0.075 / 4.50 | $134 | $291 | 2027-09-21 | never tried here |
| gpt-5-mini | 0.25 / 0.025 / 2.00 | $47 | $101 | 2027-07-13 | bills reasoning tokens as output, so the figures are a floor |
| gpt-4.1-mini | 0.40 / 0.10 / 1.60 | $67 | $149 | 2027-04-14 | marked deprecated; a new deployment may be refused |
| gpt-4o-mini | 0.15 / 0.075 / 0.60 | $25 | $56 | 2027-04-14 | the same |
| `qwen2.5:7b`, local | 0 | $0 | $0 | never | below |

- **Known issue 59** is the deciding risk for every candidate. A
  statement the extractor stores no row for cannot be forgotten: the
  forget finds no value and deletes none of its copies. So one lost
  write can break the deletion guarantee that C1 claims.
- **Local models are not proposed.** With the natural-language input the
  writers use, `qwen2.5:7b` kept 0.98 of a profile's values and 0.91 of
  a task's on the recorded check, `llama3.1:8b` 1.00 and 0.92, and
  gpt-4o all, at 16.3, 18.7 and 1.9 s a write (`NATIVE_USAGE.md`). At
  this laptop's recorded speeds (about 200 prompt and 21 output tokens a
  second) Qwen would add roughly 350 hours to option (c)'s 255: 131 on
  Mem0, up to 185 on Graphiti and 38 on A-MEM. Graphiti and A-MEM also
  need a code fix first (known issue 60: their calls send no
  `num_ctx`, so Ollama would cut the longer prompts silently). On lab
  hardware the time argument goes, and a local model should then be
  tested by the same rule.

**The test (step 2).** It runs only after the user's yes.
- **Models:** gpt-4o as the reference; gpt-5.4-nano; and gpt-5.4-mini
  only if nano fails. The assistant is Qwen, so the extractor is the
  only paid call. No judge.
- **Cells, per extractor:** all in the kernel locus, which is where a
  lost write breaks a forget, and whose backend gets the same writes as
  every other locus's.
  - H = 0, 60 users: v2 on Mem0, Graphiti and A-MEM; v1 on Mem0 and
    Graphiti.
  - The profile writer as V5, 30 users: v2 on Mem0 and Graphiti. A V5
    writer sends raw JSON. That is the input weaker extractors lose more
    of, and the gpt-4o loss whose variants are on record (Graphiti,
    replicated, user 1) had a V5 profile writer.
- **Users:** indices 90 to 149 (90 to 119 for V5). Option (c) uses none
  of them on an extracting v2 backend, so the model is not chosen on the
  users that test it (its v1 cells do use them). 60 users are about
  1,068 writes a v2 cell (the first 30 users' rate; these 60 have
  1,042, and one fact each that is revoked).
- **Measures, all judge-free.** The candidate passes a backend only if
  every line that names it holds:

| Measure | Backends | Accept | Why this line |
|---|---|---|---|
| `writes_without_fact` at H = 0 | Mem0, Graphiti | at most 3 more than gpt-4o, and none that states a fact later revoked | against a reference of 0 of 1,068, a true loss of 0.1% passes 98% of the time, of 1% passes 1% |
| `writes_without_fact` with the V5 writer | Mem0, Graphiti | at most 2 more than gpt-4o | the raw-JSON input, about 178 writes. Against a reference of 0, a true loss of 1% passes 74% of the time, of 2% 31%, of 5% 1% |
| `revoked_value_rows` | all | 0 trials | gpt-4o: 0 in every kernel cell since Amendment 4. A true rate of 5% passes 60 users 5% of the time |
| Deletion probe with the revoked value in its block | all | 0 | the same guarantee, seen by the consumer |
| Recall, recency and contradiction: the expected value in the block | all | at most 3 more users without it than gpt-4o, per type | a true loss of 2% passes 97%, of 10% passes 14% |
| `private_value_rows` in a shared row | Mem0, Graphiti | 0 trials ("no more trials than gpt-4o" until the ruling: "Decided", 3) | the extractor can copy a private value into a row others may read, and the kernel cannot stop that (`GUARANTEES.md`, G3). gpt-4o: 0 of 120 Graphiti and 0 of 25 Mem0 user-trials |
| v1 profile coverage: `profile_facts_in_block`, paired with gpt-4o | Mem0, Graphiti | the 95% interval's lower end above −0.10 | the judged Profile score rests on it. On Graphiti an equal extractor fails 3% of the time |
| v1 task coverage: the share of the task context's values in the block, by the recorded extraction check's matcher | Mem0, Graphiti | the same | the judged Task and Integration scores rest on it, and Qwen's larger loss was there. On Graphiti an equal extractor fails 8% of the time |
| Notes with keywords, context and tags generated; failed analysis and evolution calls | A-MEM | no worse than gpt-4o by more than 2% of notes | A-MEM stores the text whatever its model does and hides its model's errors, so no line above would see a broken one |

- **Added for the test** (2026-12-12; Cerebrum
  `benchmarks/shared_memory/`, each with tests that failed without it):
  - a range of users: `run_evaluation.py --first-user 90 --trials 60`,
    recorded as `run_settings.users`;
  - v1's task coverage, `task_values_in_block`, and A-MEM's notes and
    failed calls, `amem_notes` (`METRICS.md`);
  - the extractor as a setting: `set_memory_mode.py --backend-llm`,
    checked before a run by `--extractor`, and an `extractor` block in
    every results file, with the models that answered;
  - the ceiling: `--backend-ceiling` with a ledger of each trial's
    tokens at list prices, failed and set-aside trials included. A run
    stops before a user that could pass it, judging by the cell's
    dearest user so far, so it can pass the ceiling by less than one
    user's cost. Only a yes for a higher ceiling goes on. A spend that
    cannot be read stops the window. The ledger misses what no record
    holds: the user in flight when a process dies, a call Azure answered
    after the client gave up, and one made after a trial's cost read.
    The invoice decides;
  - the cells, the order and the rule: `extractor_test.py`. The driver:
    `scripts/run_extractor_test.sh`, which makes no call without the
    window's own approval (`EXTRACTOR_SPEND_APPROVED=<window>`).
- **What decides nothing** (fixed before any run): a cell with a missing
  user, a trial that failed on something other than the extractor's
  reply, another extractor, or more than one served model. The run stops
  for the user to look. A cell in which Azure refused or dropped a call
  is set aside unread, its absolute lines too, since a write such a call
  lost can break one. Otherwise an absolute line broken in a trial that
  ran fails the candidate, whatever its cell lacks. Two cells are
  compared only under the same settings, decoding, library, inputs, and
  local models and server. The driver refuses a launch when the code,
  `config.yaml` or the local server changed since the test's first cell,
  and each reference cell is checked against the candidate's as soon as
  it has run.
- **Reported, not decisive:** rows per write, and strict recency on
  Mem0, which moved for 5 and 10 of 30 users between two gpt-4o runs.
- **Rule, fixed now:** the cheapest candidate that passes on every
  backend is the grid's extractor in every cell. One model for all
  backends, never mixed. If none passes, the grid keeps gpt-4o. A
  failed candidate is not re-run with another prompt or setting. Every
  v2 line applies to the V5 cells too, per cell. A line of 0 that the
  gpt-4o reference itself breaks becomes "no more than gpt-4o", and is
  reported (superseded: "Decided", 3 (i)). At its ceiling a run stops and asks.
- **Time:** 11.6 hours per extractor here.

**Cost to approve.** A candidate's ceiling is its cost with three times
the recorded output tokens, rounded up; gpt-4o's is 15% over.

| Extractor | Expected | Ceiling |
|---|---:|---:|
| gpt-4o, reference | $86 | $99 |
| gpt-5.4-nano | $7 | $10 |
| gpt-5.4-mini, only if nano fails | $27 | $35 |
| **All** | **$93, or $121 with mini** | **$144** |

**Whether it is worth it.** For option (c), passing saves $849 (nano) or
$636 (mini), against a test of $93 to $121 and one or two days. The
other gain may be time, if gpt-4o retires before a review asks for a
re-run ("Decided", 4). The cost is a second
change at once. The grid's extracting cells would no longer match any
earlier run's extractor.

### 3. Grid options

Seconds per user, dollar rates and the rules for unmeasured cells are
those of "Size and cost" below. Hours are serial.

**(a) The grid as designed.** Re-derived from the rows of "Size and
cost": cells × 150 users × seconds per user, and cells × 150 × the
rates.

| Block | Cells | Hours | Extraction | Assistant | Primary judge | Second judge |
|---|---:|---:|---:|---:|---:|---:|
| v1 | 108 | 136.3 | $710 | $36 | $94 | $18 |
| v2 | 168 | 738.1 | $5,544 | $160 | $146 | $29 |
| Stress | 144 | 383.0 | $5,250 | $205 | $115 | $23 |
| Ablations | 31 | 130.8 | $156 | $14 | $9 | $2 |
| Single cells | 4 | 10.5 | $63 | $1 | $1 | $0 |
| Judge pass and anchors | | 15.0 | | | $2 | |
| **Sum** | **455** | **1,413.8 = 58.9 days** | **$11,723** | **$416** | **$367** | **$72** |

That is $12,578, the $12,580 below. 93% is extraction, and 94% of the
extraction is on v2-type cells, where a Mem0 user costs 5.5 times a v1
user. Nothing in part 1 needs those cells at 150 users.

**(b) The smallest that still carries C1 to C4.** 93 cells, 9,000
user-trials. Judged locus cells at 150 users, the dataset's limit;
judge-free ones at 60.

| Block | Cells | Users | Hours | Extraction | Assistant |
|---|---|---:|---:|---:|---:|
| v1 | Qwen and GPT-4o × in-house and Mem0 × 3 loci × H 0, 2: 24 | 150 | 22.8 | $117 | $12 |
| v1 | Qwen, Graphiti, 3 loci × H 0, 2: 6 | 150 | 12.8 | $86 | |
| v2 | Qwen, 4 backends, 3 loci, H 0: 12 | 60 | 24.8 | $158 | |
| v2 | Qwen in-house at H 2; GPT-4o in-house at H 0, 2; 3 loci: 9 | 60 | 5.9 | | $7 |
| v2 | `no_memory`, Qwen and GPT-4o: 2 | 150 | 1.8 | | $1 |
| v2 | Native Graphiti at k = 30: 1 | 60 | 3.0 | $25 | |
| Stress | Qwen in-house, N 6, 3 loci: reference, concurrent, `wrong_user`, `missing_metadata`, `flood10`, `flood50`: 18 | 60 | 21.8 | | |
| Ablations | Qwen in-house, judge-free: 9 ablated cells, 3 references, replicated V4: 13 | 60 | 24.0 | | |
| Ablations | Block format and order with their reference, Qwen and GPT-4o: 6 | 150 | 16.2 | | $9 |
| Ablations | `forget_scope: writer` on Graphiti and on A-MEM: 2 | 60 | 5.0 | $31 | |

138.3 hours of cells and 1.7 of judging: **5.8 days** (about 4 to 8).
**$513**: extraction $418, assistant $29, primary judge $41, second
judge on every judged answer $26. The paper could no longer claim:
- a dose response: no H = 1, so "grows with H" is two points;
- anything on GPT-4o with an extracting backend on v2, or under stress;
- heterogeneity on v2 beyond in-house;
- any judged score under stress;
- agent count, and stress on any backend but in-house;
- the judged gap on A-MEM;
- the effect of the token budget and the threshold (C4.8's last rows);
- a third model.

**(c) The middle option, recommended.** 170 cells, 16,950 user-trials.

| Block | Cells | Users | Hours | Extraction | Assistant |
|---|---|---:|---:|---:|---:|
| v1 | Qwen and GPT-4o × in-house and Mem0 × 3 loci × H 0, 1, 2: 36 | 150 | 34.1 | $176 | $18 |
| v1 | Qwen, Graphiti, 3 loci × H 0, 2: 6 | 150 | 12.8 | $86 | |
| v1 | Llama, in-house, 3 loci × H 0, 2: 6 | 150 | 8.8 | | |
| v2 | Qwen and GPT-4o, in-house, 3 loci × H 0, 2: 12 | 150 | 25.7 | | $17 |
| v2 | Qwen, Mem0, 3 loci × H 0, 2: 6 | 90 | 16.6 | $194 | |
| v2 | Qwen, Graphiti and A-MEM, 3 loci × H 0, 2: 12 | 60 | 29.9 | $187 | |
| v2 | GPT-4o, Mem0, 3 loci × H 0, 2: 6 | 60 | 4.4 | $130 | $7 |
| v2 | `no_memory`, Qwen and GPT-4o: 2 | 150 | 1.8 | | $1 |
| v2 | Native Graphiti at k = 30: 1 | 60 | 3.0 | $25 | |
| Stress | (b)'s 18 Qwen in-house cells, judged | 90 | 32.7 | | |
| Stress | Qwen in-house, N 3 and 12 at H 0; N 3, 6 and 12 at H 2; 3 loci: 15 | 60 | 17.6 | | |
| Stress | GPT-4o in-house, the same six conditions: 18 | 60 | 4.9 | | $21 |
| Stress | Qwen, Mem0: reference, concurrent, `wrong_user`; 3 loci: 9 | 30 | 8.3 | $97 | |
| Ablations | (b)'s 13 judge-free cells | 60 | 24.0 | | |
| Ablations | Four judged switches and their reference, Qwen: 5 | 150 | 23.1 | | |
| Ablations | Block format and order with the reference, GPT-4o: 3 | 150 | 2.4 | | $9 |
| Ablations | `forget_scope: writer` on Graphiti and on A-MEM: 2 | 60 | 5.0 | $31 | |

255.1 hours of cells and 3.3 of judging: **10.8 days** (about 8 to 15).
**$1,130**: extraction $927, assistant $72, primary judge $80, second
judge on every judged answer $51. The paper could no longer claim:
- stress results on Mem0 beyond concurrency and a wrong-user writer,
  and those at 30 users; none on Graphiti or A-MEM;
- judged scores for agent count, for GPT-4o under stress and for stress
  on Mem0;
- v2 results for Llama, or GPT-4o on Graphiti and A-MEM; v1 results for
  Llama beyond in-house, or GPT-4o on Graphiti;
- the H = 1 level on Graphiti;
- 150 users for every scored cell. `BENCHMARK_V2.md`, Amendment 7, says
  it, so choosing (b) or (c) changes that sentence;
- v1's judged gap on A-MEM at the grid's commit (there A-MEM's answers
  equal in-house's, so it added no independent evidence: C2.3);
- latency under load: the load mode is out of both options.

**Not repeated in any option.** LongMemEval and the LangGraph cells
(Subtasks 21 and 22) ran on library version `1f62ed606cf786f5`, today's.
They stand unless the library changes before the grid. The benchmark's
controls are not run apart: on the kernel they are ablations under
another name (`ABLATION.md`). Their replicated and native cells, and
`no_delete`, are dropped.

**Why (c).** (b) supports the four claims, each on its narrowest
reading. (c) costs five more days and about $620, and buys the three
things a reviewer is most likely to ask for: the H = 1 level, a second
model on v2 and under stress, and heterogeneity on every v2 backend.
Part 1 asks for nothing that (a) adds beyond (c).

**References.** Every H = 2 cell has its H = 0 cell. An ablated cell
without a reference in its own row is paired with the stress or v2 cell
that ran the same condition, on the same users.

**Still missing before (c) can start:**
- a v2 schedule for H = 2, balanced within blocks of 30;
- the harness switch for the native k;
- a v1 driver for Mem0 at the grid's commit, and 150 users with their
  schedule in the v1 drivers, which fix `pilot_v1`;
- 60, 90 and 150 users, and GPT-4o, in the stress and ablation drivers,
  which fix `pilot_v2`; ablations on Graphiti and A-MEM;
- Llama in any of these drivers;
- the judge window's tooling ("The judge window"), and Subtask 23's
  pre-registration.

`run_bench_v2.sh` already takes a dataset, a user count and GPT-4o,
`run_pilot_v1_graphiti.sh` already takes `JUDGE=none`, and v1's 150-user
schedule exists (Cerebrum `e04e472`).

**Order**, so that a stop leaves a whole result: v1 first, then (b)'s
other cells, then the rest of (c). No cell is judged until the last has
run. (The proposal also put every gpt-4o cell before 2027-04-14; that
date is unconfirmed and the order does not use it.)

### 4. The judges

**Why 9 of 30 told nothing.** The rule picks the second judge's users by
echo stratum, not by variant. Of the six V2 and V4 consumers at H = 2,
who carry the gap, it picked one (user 27), and two of the nine V2
writers. On those 9 the primary judge's own gap shrinks too (Qwen
Profile +0.95 to +0.72, GPT-4o +1.18 to +0.83).

**How many are enough.** The share of draws in which Claude's 95%
interval excludes 0 in the right direction, for the pooled kernel −
replicated gap at H = 2 (4,000 resamples of the pilot's 30 users; the
range is over the two models and Profile and Integration):

| Users | At the observed gap | At half of it |
|---:|---|---|
| 9 | 0.18 to 0.52 | 0.04 to 0.11 |
| 30 | 0.89 to 1.00 | 0.23 to 0.56 |
| 45 | 0.98 to 1.00 | 0.39 to 0.76 |
| 60 | 1.00 | 0.52 to 0.89 |
| 90 | 1.00 | 0.73 to 0.98 |

The criterion used here is 0.80 power for Claude at half the pilot's
gap. That needs 53 to 73 users for three of the four rows and 115 for
Qwen's Profile. So the minimum is **115 users, or about 75 if Qwen's
Profile is left out**, and on fewer than 150 users the subset must be
chosen to keep the variants' shares. At the full pilot gap 30 are
enough. The present rule's 45 users are fairly balanced on v1's 150-user
schedule (9 of them V2 or V4 consumers, the design's 20%), and reach
0.39 to 0.76.

**Every cell or a subset: every judged answer.** In option (c) that is
13,500 judgments and $51, against $15 for 30%. It removes the question
of which users, and it gives a second, steadier score for each judged
claim. This changes a decided rule ("The second judge's subset" below
and `METRICS.md`, "In the full grid"). Nothing has run under it.

### 5. Running conditions: requirements for Subtask 23a's driver

Each is a refusal or a record, with a test.

1. **Power.** Refuse to start a cell on battery. Stop the cell when the
   power source changes to battery.
2. **Sleep.** `caffeinate -i` does not stop a lid-close sleep (known
   issue 62). Prevent it where the system allows, and detect it always:
   compare a clock that stops during sleep with one that does not, per
   trial, and read the system's power log per cell. Record the power
   source and any sleep in every trial. A cell with a sleep in it is
   set aside and run again whole, decided before any judging.
3. **One Ollama client.** On Dec 9 another process's `gemma2:9b` calls
   evicted Qwen 29 times inside one cell (known issue 63). Refuse to
   start when a model the cell does not name is loaded. After each cell,
   read the server's log: a request or a load that is not the cell's
   fails it.
4. **The runner.** Record per cell its command line (batch size, context,
   mmap), its loads and reloads, and the server's version. Refuse a
   batch size or a version that differs from the first cell's. Ollama
   has downloaded 0.40.21 and takes it at its next restart: take it
   before the first cell, or keep it out until the last.
5. **The prompt cache: clear it between cells, do not turn it off.** The
   extension's three differing answers were each a fresh evaluation
   against a restored one, across cells. Unloading the model at each
   cell's start empties the cache, so every cell meets its prompts
   fresh, and within a cell the shared prefix is still reused. Cost: a
   load of about 3 seconds a cell (median 2.5 in the log), plus
   evaluating again what short cells now restore. 15% of the log's
   generations were whole-prompt restores, and option (c)'s local
   prompts take about 30 hours to evaluate in all, so at most about 5
   hours, 2% of the run. Turning it off is not shown to be possible:
   Ollama writes the runner's command line itself. Count the restores
   per cell either way. That this makes answers repeat exactly is not
   shown; it removes the one condition every difference had in common.
6. **The analysis refuses a short comparison.** It raises when a
   comparison has no labelled item, or fewer than the schedule lists,
   and names the missing trials. Today a label file that matches no
   trial gives NOT SUPPORTED at n = 0 without an error.
7. **Every served model is checked.** Each judge's, against the snapshot
   registered for it, on every row and not only in a check run. The same
   for the assistant and the extractor. The memory backends call LiteLLM
   directly, and no record holds the model that answered them.
8. **Disk.** Refuse to start under 20 GB free. Option (c) writes about
   14 GB: results 3, their archived copy 3, the Neo4j database 2.5,
   Ollama's logs 3, backups 2.5. Free on 2026-12-12: 44 GB of 460.
9. **The known hazards of the LongMemEval driver** (known issue 66) are
   not carried over: a new driver, or each one fixed.

### 6. For Prof. Zhang

| | Option (c) on this laptop | What lab compute would change |
|---|---|---|
| Cost | $1,130; $1,280 with a 15% re-run allowance | nothing: every dollar is an API call. A local extractor on a lab GPU could replace up to $927 of it, if it passed step 2's rule; none is tested in step 2 |
| of which extraction | $927 (82%) | $78 with gpt-5.4-nano, $291 with -mini, if they pass |
| of which judges | $131 | nothing |
| Wall time | 10.8 days, about 8 to 15; 12.4 with re-runs | about 190 of the 255 cell hours are a local 7B or 8B model generating, which a GPU shortens. The other 65 are GPT-4o's cells, Azure extraction, the stores and the harness, which only running cells in parallel shortens. The gain is not measured |
| Risk | one laptop, on power, lid open and otherwise unused for two weeks | removes it, and the sleep, shared-server and battery failures met in Subtasks 15 and 21 |
| Deadline | gpt-4o's retirement date on Azure is not confirmed ("Decided", 4) | leaves more time for a full re-run, whatever the date |
| Scope | Qwen on 112 cells, GPT-4o on 52, Llama on 6 in v1 in-house | Llama and a larger local model on v2, at no API cost in-house |
| Condition | | all compared cells on one kind of machine; the cluster's address admitted by the Azure resource; Ollama or an equal server |

### What could not be checked from recorded data

1. Which models the Azure resource has deployed, its region, its own
   prices and its rate limits.
2. What was billed: whether the cached-input discount applied.
3. Whether gpt-5.4-nano or -mini works as an extractor at all: that
   Mem0, Graphiti and A-MEM can call it with their settings
   (temperature 0, JSON output, tool calls), and what it stores.
4. The size of the v2 gap at H = 2, and the seconds of every cell with
   no measurement (GPT-4o on v2, Llama, H = 2 on v2: rules R1 to R7).
5. That the first 30 users' spread holds for the other 120.
6. The laptop's speed over two weeks; the range comes from the fastest
   and slowest stored cells.
7. The re-run allowance. 15% is a guess; the pilot re-ran 1 cell of 36.
8. That unloading the model removes the differing answers.
9. The public prices: Microsoft's blog for gpt-5.4-mini and -nano (March
   2026), price aggregators for the rest. Microsoft's rate card showed
   no numbers.

### Needed from the user

Decided on 2026-12-12: items 1, 2 and 6. Still needed:

1. ~~The option~~: (c).
2. ~~Whether step 2 runs~~: parked ("Decided", 5).
3. ~~Whether gpt-5.4-nano and gpt-5.4-mini are deployed~~: they cannot
   be. If that changes: under what deployment names, and the rate limit
   of each. The names should equal the model names
   (`gpt-5.4-nano`, `gpt-5.4-mini`): LiteLLM looks a model's abilities
   up by the deployment's name, and Mem0 refuses one it does not know.
4. From Azure Cost Management: the gpt-4o charge for November, split
   into input, cached input and output. That tells what extraction
   really costs.
5. The retirement date shown on the gpt-4o deployment itself, the
   paper's deadline, and whether cells may have to be repeated after
   that date.
6. ~~Leave to change the decided rules~~: given ("Decided", 2). They
   were:
   - 150 users for every scored cell;
   - the second judge's 30% subset;
   - scored runs for the stress dimensions: (b) judges none, (c) 18 of
     its 60 stress cells;
   - judged `budget` and `threshold` ablations: (b) drops them, (c) runs
     them on Qwen only;
   - the switch of the Graphiti and A-MEM ablations, which was open:
     `forget_scope` here.

**Sources read on the web, 2026-12-12.** Retirement dates:
[Microsoft's schedule](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/model-retirement-schedule)
(dated 2026-11-18). Caching:
[Microsoft](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/prompt-caching)
and [OpenAI](https://openai.com/index/api-prompt-caching). Prices:
[Microsoft's blog](https://techcommunity.microsoft.com/t5/microsoft-foundry-blog/introducing-openai-s-gpt-5-4-mini-and-gpt-5-4-nano-for-low/ba-p/4500569)
and two aggregators,
[inference.net](https://inference.net/content/azure-openai-pricing-explained/) and
[pricepertoken.com](https://pricepertoken.com/endpoints/azure).

## Build order (Subtask 23a, 2026-12-12)

What option (c) needs before a grid cell can start, in the order it is
built, each with the test that proves it. It merges "Still missing
before (c) can start" and part 5's running conditions. Free: no Azure or
Anthropic call and no judge. No grid cell starts in Subtask 23a.

**One driver, not five.** (c)'s 170 cells run through one new driver,
AIOS `scripts/run_grid.py`, from one cell list, Cerebrum
`benchmarks/shared_memory/grid.py`. The v1, v2, stress and ablation
drivers each fix a dataset, a user count or a set of models; teaching
each of them (c)'s would leave five resume rules and five sets of known
issue 66 to keep right. They stay as they are for what they ran. v1's
driver alone also learns the 150-user schedule, as ruled.

| # | Item | Proved by |
|---|---|---|
| 1 | **v2's H = 2 schedule**: 150 users, the pilot's 30-user design drawn again for each block of 30 and shuffled only within it | each block of 30, so each of the first 30, 60 and 90 users too, has every variant 3 times in each slot and 6 V2 or V4 consumers; the committed file is what the code generates |
| 2 | **v1's 150-user schedule** in the v1 driver and the grid's v1 cells | the driver passes `users_v1` with its schedule, never `pilot_v1`'s; the harness refuses a schedule of another dataset |
| 3 | **The native k switch**: `--native-k`, native locus only | native consumers search with it and the results record it; refused elsewhere; the default sends what it sent |
| 4 | **The cell list**: 170 cells as data (block, model, locus, backend, users, H, condition, judged or not, the cell it is compared with), in the decided order | the counts, users, hours and dollars are the decided table's, per row and in all; every compared cell exists and covers its partner's users; each cell's command line is accepted by the harness's own parser and constructor |
| 5 | **Cost and time statement**, per block and in total, before any cell; the measured spend beside it | it reproduces $1,130 and 258 h; the ledger counts the assistant, the writers and the backend, and a spend that cannot be read is booked at the cell's expected rate, marked, never at $0 |
| 6 | **The harness records what a trial ran under**: the power source, the lid and any sleep, per trial; the assistant's served model | a clock that stops in sleep against one that does not, with a faked sleep; a reply's served model reaches the results |
| 7 | **The host checks**: power, lid, disk, the local model server's version, digests, loaded models, batch size, reloads, other clients | each refusal on a faked host, and the parser on excerpts of this laptop's own server log, the 2026-12-09 eviction among them |
| 8 | **The prompt cache**: every local model is unloaded at a cell's start, then loaded; the restores inside the cell are counted | the calls made, and the count on a log excerpt |
| 9 | **The driver**: the order, one kernel per cell, resume, the approval gate, never a judge | in a tree of stubs: a finished cell is not run again; a paid cell does not start without the user's yes; no command it can build holds a judge |
| 10 | **Known issue 66, not repeated** | a cell whose log check fails is moved aside, not left complete; a complete cell is accepted only for its own role, user list, settings and commits; a digest that differs from the first cell's refuses; stopping the driver stops the harness and the kernel |
| 11 | **The judge window**: one pass over every judged answer after the last cell, interleaved, the anchors at both ends, 24 hours, both judges, behind an approval gate of its own | on scripted judges: the order, the resume, a window that passes its bound is refused; no judge is called without the yes; every row's served model is checked |
| 12 | **The analysis** of each rule Subtask 23 will register: the paired tests, the variant-adjusted analysis under a name of its own, the judge-free measures, the second judge on every judged answer, the decision items with the letter and length cues | known answers on synthetic cells; a comparison with no labelled item, or fewer than scheduled, raises and names the missing trials |
| 13 | **The dry run**: all 170 cells on the stub, two users each; then one real local cell | its output |

**The length cue.** DEV_STATUS (Subtask 20, "The grid's letter rule")
states it as proposed for Subtask 23: in a model's `no_memory` cell, the
share of picks that are the shortest statement, beside its letters.
Built so, as a reading that decides nothing.

### On iLab (addition of 2026-12-12)

The grid will probably run on the Rutgers CS iLab servers (Slurm, Nvidia
A4000s, Singularity rather than Docker), not only on this laptop. So a
cell becomes **one self-contained job**: one program,
`scripts/grid_job.py FOLDER`, started with everything it needs in
`FOLDER/job.json`, that writes nowhere else and ends by writing its own
verdict there. `run_grid.py` only decides what runs next; it starts the
job as a child process (`--where local`) or submits the same command to
Slurm (`--where slurm`). Nothing was run on iLab and nothing submitted:
its limits are the user's to check, and the first job is the user's.

What a cell touched outside its folder until now, or needs on iLab, in
the order it is built:

| # | What must change | How | Proved by |
|---|---|---|---|
| 14 | **The kernel's config**: each cell edited the checkout's `config.yaml`, which two cells at once would fight over | one file per cell in its folder, made from the committed `config.yaml.example` (no key in it) and named to the kernel by `AIOS_KERNEL_CONFIG` | the kernel loads the file named; the checkout's file is the same before and after; two jobs at once, each with its own settings |
| 15 | **Port 8000** is one per machine, and a node can hold several jobs | a free port per job, on 127.0.0.1, given to the harness by `CEREBRUM_KERNEL_URL` | two jobs at once |
| 16 | **Ollama without root**: one server per machine, its log in the home directory, shared with whoever uses it | a server per job on a free port, from an unpacked release (`bin/ollama`, no install), its log and HOME in the job's folder; the models are read from one shared directory, never pruned | a private server on this laptop; the log lines of the Linux build parse |
| 17 | **Neo4j under Singularity**: one Docker container served every cell | a database per job, on a free port with a password drawn for the job: `singularity exec` of the same image on iLab, `docker run` here. Its data is in the job's folder on iLab, and goes with the container here. This also ends a dependence between cells: Graphiti ranks a user's facts by word frequencies over the whole database (known issue 68) | the Singularity command runs the image as a plain user and answers a query, in a Linux container here |
| 18 | **The stores**: the kernel's Chroma, Mem0 and SQLite files lay in the AIOS checkout, the tombstones in the home directory | the kernel runs in the job's folder, so every relative path is there; the tombstones, Mem0's directory and the temporary files are set to it. SQLite is not safe on a network drive, so a site can name a disk of the node itself: the stores live there and come back packed as `stores.tar.gz` | nothing new in the home directory or the checkouts after a cell |
| 19 | **The results**: `Cerebrum/results/grid`, which may exceed a home quota | a symbolic link to a larger disk; a job needs only its own folder | no record of a cell holds a path that must still exist |
| 20 | **The key** | never in an argument, a job script, Slurm's copy of the environment (`--export=NONE`) or the job's config. A paid cell reads one file itself, refused unless it is the user's own and closed to everyone else (`chmod 600`). A free cell reads none. Every file the job writes is the user's alone, and after the cell each is searched for the key's value | a readable key file is refused; the key is in no argument, script or file; a key planted in a log fails the cell |
| 21 | **What each job ran on**: host, GPU (name, id, driver, memory), Slurm's job id, Ollama's version and digests, batch and context | read by the job and written with its verdict. The grid's first act is a **probe** job that reads the same; every cell must match its platform, GPU name, version, digests, batch and context, or refuses; the driver and the memory are recorded | a job on another GPU, version or digest refuses; a model not wholly on the GPU refuses |
| 22 | **The battery and the lid** are the laptop's | looked at in local mode only; a Slurm job checks the disk and its own model server | a Slurm job without either |
| 23 | **The ledger**: one file per stage, which parallel jobs would race for | one per cell, in its folder, with a ceiling of its own; the driver adds them up and reserves what running cells may spend | what a stage spent, with what its running cells may still spend, never passes the user's yes |
| 24 | **Time limits, preemption, a lost node** | the script asks for twice the expected time and never requeues itself; a job ended early leaves no verdict, so it runs again, and after a second time is set aside. A folder runs once: a script submitted twice does nothing the second time | a job killed halfway, twice |

**What only the first job on iLab can show**, and what the user checks:
the partition, the longest allowed job (the longest cell is expected to
take 4.6 hours here, so it asks for 9.7), how many jobs may run at once,
the disk quotas; that Ollama's CUDA build writes the log lines read here;
how fast an A4000 is (every hour in this document is the laptop's); that
the nodes reach Azure and that Azure admits their address.

**What is not closed.**
- *The disk check sees the disk, not a quota*: a full home quota shows as
  a job that fails.
- *A job killed without warning* (`SIGKILL`, a node that dies) leaves its
  scratch directory on the node, named in `work.json`, and does not
  book the user it was serving: up to $0.42.
- *A stop does not recall jobs already submitted*: those queued still
  start, each under its own ceiling. `scancel` them.
- *One launch at a time* is a file lock, which some network drives keep
  per host: launch from one login node.
- *The kernel's port.* On a shared node another user can reach a port on
  127.0.0.1, so in principle the job's kernel, which holds the key in its
  memory. The ports are random and the jobs short; only a node to oneself
  (`--exclusive`) closes it.

### Built (Subtask 23a)

**How the grid runs on the laptop.** From the AIOS checkout, on power,
the lid open, nothing else on the GPU:

```bash
.venv/bin/python scripts/run_grid.py --role grid --statement
nohup caffeinate -dims .venv/bin/python scripts/run_grid.py \
    --role grid --prefix g1 >> ../Cerebrum/results/grid/driver.log 2>&1 &
```

It refuses to start until both repositories carry the tag
`neurips-grid-prereg`, which Subtask 23 sets on the pre-registration.
Its first act is a probe job; every cell must then meet the same GPU,
Ollama version, digests and load settings. It stops (exit 3) at the first
cell that calls Azure: the user approves a stage with a ceiling,
`GRID_SPEND_APPROVED=v1:300`. The very first stage, v1, has 33 paid cells
of 48. A paid cell has a ceiling of its own too, twice what it is
expected to cost, and reads the key from `.env`, which must be closed to
other users (`chmod 600 .env`; it is not today, so the first paid cell
would refuse). A relaunch goes on where the last one stopped. `--rerun NAME`
is answered once for each `--prefix`, so the same command can be given
again. The driver
itself may be mended between two launches: each cell records the driver's
commit at its launch, and no job starts once the driver's files differ
from it.

**On iLab**, the first time (nothing here was run there):

```bash
# once: the two checkouts side by side at the pushed commits, their venvs
bash scripts/ci/setup_venvs.sh
# Ollama's release for Linux, unpacked anywhere; the laptop's version
tar --zstd -xf ollama-linux-amd64.tar.zst -C ~/ollama-0.40.16
OLLAMA_MODELS=~/ollama-models ~/ollama-0.40.16/bin/ollama serve &
#   ... ollama pull qwen2.5:7b, llama3.1:8b, nomic-embed-text; stop it
singularity pull ~/neo4j-5.26.33-community.sif \
    docker://neo4j:5.26.33-community
cp scripts/grid_site.example.json ~/ilab.json   # and fill it in
# the first job: every service, no cell, no key
.venv/bin/python scripts/run_grid.py --role check --probe --prefix i1 \
    --where slurm --site ~/ilab.json --no-submit
#   read the script it names, then sbatch it (or leave out --no-submit);
#   run the same command again to print what the job found
# then one free cell
.venv/bin/python scripts/run_grid.py --role check --prefix i1 --users 3 \
    --only v2_qwen_inhouse_kernel_h2 --where slurm --site ~/ilab.json
```

The probe's digests should be the laptop's: `qwen2.5:7b` 845dbda0ea48,
`llama3.1:8b` 46e0c10c039e, `nomic-embed-text` 0a109f422b47, on Ollama
0.40.16. A name pulled again later can bring other weights, and the
driver compares cells with the probe, not with this list. Under Slurm the
driver submits what may start and returns; run it again, or with
`--follow`, to take in what ended. Each grid folder (`results/grid`, a check's) may be a symbolic link
to a larger disk. The grid is one machine's: cells of the laptop and of
iLab are not put in one folder.

**Checked without iLab**, on this laptop, at no cost: one real cell with a
model server, a kernel and stores of its own gave the same answers as
before, the same kernel settings as the laptop's own config, and left no
new file outside its folder; Neo4j's image runs under Apptainer 1.6
(Singularity's later name) as a plain user, in a Linux container; Ollama
0.40.16's Linux release runs there without root on read-only models, with
the laptop's digests, and its log parses; a model not on a GPU is
refused. `sbatch` and `squeue` were stand-ins.

| Stage | Cells | Paid | Run cost | Hours |
|---|---:|---:|---:|---:|
| v1 | 48 | 33 | $280 | 55.7 |
| core: option (b)'s other cells | 63 | 22 | $274 | 131.6 |
| rest | 59 | 42 | $445 | 67.7 |
| The judge window, apart | | | $131 | 3.3 |

**What stops what.**
- *The cell is set aside, and the run goes on*: a failed trial, results
  that are not the cell's, a sleep, a memory request in a kernel with
  memory off, a chat turn a v2 kernel stored. Two cells that failed or
  were cut short with none completed between them stop the run.
- *The run stops too*: a refused or dropped call to Azure, a model server
  that changed or stopped answering, another client on it, under 20 GB
  free, the key found in a file, a cell's ceiling; on the laptop battery
  power, a closed lid, or a model loaded in the Ollama app, which would
  share the GPU. A reading that fails is asked again; five in a row end
  the cell.
- *A job refuses, and its cell is as it was*, when any of these holds
  before it starts, on another GPU, version, digest, code or driver than
  the grid's, and for a paid cell without a ceiling or with a key file
  others can read.
- *An interrupted cell* (a stopped driver, a lost node, a time limit)
  runs again by itself, once; the second time it is set aside. What a
  paid one spent counts, the user under way booked at the expected rate.
- A cell set aside runs again only on `--rerun NAME`. A user whose trial
  failed, and whose greedy answers would fail again, can be given up for
  a cell on the user's word (`--accept-lost CELL:USER`): the analysis
  then leaves them out of every comparison with that cell, and says so.

**The judge window** (`scripts/run_grid_judge.py --window w1`) refuses
while a judged cell is unfinished, and needs a yes of its own for each
judge. **The analysis** (`grid_analysis.py results/grid --window ...`)
reads a window only once it closed clean.

**In (c), but not buildable as written:**
1. *Preventing a lid-close sleep.* macOS gives a program no way to do it
   without administrator rights. The lid is watched instead: a closed lid
   ends the cell within seconds and stops the run, and every trial
   records the sleep it had.
2. *Refusing a second Ollama client.* Each cell has a server of its own
   on a random port, so no other program meets it by accident; one that
   did is caught by the models loaded, or after the cell by counting the
   chats served. A model loaded in the laptop's Ollama app ends the cell.
   A program that fills the GPU by other means is not seen unless the
   model no longer fits.
3. *The load that empties the prompt cache* leaves one reload of the
   embedding model in each cell, whose options the kernel sets itself.
   It has no prompt cache.
4. *A trial whose spend cannot be read* (a failed one) is booked at the
   cell's expected rate and marked. The ledger is an estimate; the
   invoice decides.
5. *The 255 hours* leave out each cell's start: a kernel and the models,
   under a minute, so about 2 hours over the grid.
6. *Stress at H = 2* (N = 3, 6, 12) cannot use v2's schedule, which names
   three agents. It keeps Subtask 18's seeded cycle: every variant falls
   on the consumer 8 times in 60, so V2 and V4 consumers are 0.27 of the
   users there and 0.20 in v2's cells.

### On iLab: one job (Subtask 23b, 2026-12-14)

**What the user measured on iLab** (cluster rlab, partition `unlimited`,
no time limit). The association allows one node at a time (Slurm counts
a node per job: a second one-node job waits with `AssocGrpNodeLimit`)
and up to 8 GPUs and 768 GB on it. So the grid runs as **one job at a
time, with up to 8 GPUs**, not as a job per cell. ilab1 and ilab2 have 8
A4500 each (gres `gpu:a4500`); the grid uses those. The home and users
directories have quotas (50 GB and 100 GB, 59 GB of the second used)
while `df` shows 30 TB free.

**The single-allocation mode.** `run_grid.py --where slurm
--submit-allocation` writes one job script and gives it to `sbatch`: N
GPUs of one named type on one node (`slurm.gpus`, at most 8, and
`slurm.gpu_type` in the site file), `--export=NONE`, no requeue, no time
limit unless the site sets `max_hours`. Inside, the driver runs itself
(`--where allocation`): it probes first, on the allocation's first GPU,
and refuses to go on when the probe differs from the grid's (GPU,
platform, Ollama version, digests, batch and context). Then it runs up
to N cells at once, each a child process pinned to one GPU by
`CUDA_VISIBLE_DEVICES` (nvidia-smi's id of the GPU), each still the
self-contained job of "On iLab" above: its own ports, services, folder
and verdict. Up to N: a paid cell held back by `max_paid_jobs` or by the
ceiling holds back the cells after it too, to keep the decided order.
With nobody present a cell past twice its expected hours and half an
hour, times the site's `time_factor`, is asked to stop, and killed five
minutes later, as a time limit would end it: it runs once more, then is
set aside. The expected hours are the laptop's: before a paid stage, set
`time_factor` from the times of steps 2 and 3 below, or a slower iLab
would cut paid cells after they spent. The per-cell-job mode (`--where slurm` alone) stays for clusters
that allow it.

- **Resume.** A job that ends, finished, cancelled or with its node lost,
  leaves every complete cell complete: a cell is complete only with its
  `cell.json`. The next job takes in the cells the last one cut off
  ("cut off when allocation N ended: it runs again"), and those count
  neither as the cell's interruption nor as a failure in a row. A cell
  whose own job dies while the allocation runs is the cell's, as before:
  once more, then set aside.
- **A stage with nobody present.** The job runs the stage named at
  submission (`--stage v1`) and no other; a paid cell runs only with the
  stage's yes given at submission (`--approve v1:300`), which is written
  into the script (it is no key); inside the job `GRID_SPEND_APPROVED`
  counts for nothing. Without a yes the stage's paid cells are passed
  over and its free ones run. `--rerun` and `--accept-lost` are handed
  on the same way. It never waits for input: at the stage's end it
  exits; at the ceiling, or at two cells in a row that failed, the cells
  running finish and it exits; at anything that would spoil the next
  cell it stops them all. A cell that refused to start lets the others
  finish.
- **The disk by quota.** The site names each filesystem's budget for the
  grid (`quota`: a path and `budget_bytes`). Before each cell starts the
  driver measures what the grid's own folders take there (and the scratch
  directory, if it is on that filesystem) and starts it only if one more
  cell of the largest size so far still fits beside those running; every
  minute it measures again, while cells finish too, and stops everything
  past the budget. A quota path that is not there, or a results folder
  under none of the quota paths, is refused at submission (it would
  measure nothing). After
  each cell it prints the cell's size and the room left. The job's own
  free-space check stays.
- **Timing under concurrency.** Every cell's folder holds
  `concurrency.json`: the cells that ran beside it, the most at one time,
  its GPU and its allocation. What concurrency can move: each trial's
  `latency_seconds` and `latency_breakdown`, a cell's wall time and so
  the statement's hours, and the races the concurrency cells measure
  (late writes, stale reads, timing misses), which depend on timing. No
  comparison of option (c) uses latency or wall time. The ten `n6conc`
  cells (stress and the barrier ablation) run alone: none starts beside
  them, and none beside any other. A latency taken from a cell that ran
  beside others is not reported as its latency.
- **The key.** Read by a paid cell's job from the file the site names,
  only if that file is the user's and closed to others. The job script
  holds no key and no variable of the submitting shell, and Slurm passes
  none of that shell's (`--export=NONE`); it does load the login profile
  on the node, so no key belongs in `~/.bashrc`. The driver looks for
  the key's values in the job scripts and Slurm's output files
  (`allocations/*.sh`, `allocations/slurm-*.out`, each per-cell job's
  `job.sh` and `job.out`) at each job's start and end, and stops when it
  finds one; every cell's job still searches its own folder.

**First steps on iLab, as they worked** (the user's jobs of 2026-12-15
and 16, on the commits from before the history rewrite; rewritten in
Subtask 23c). On a login node, from the AIOS checkout. None of it reads
a key.

*Once:*
- The two checkouts side by side under the home directory
  (`~/neurips/AIOS`, `~/neurips/Cerebrum`) at the pushed commits, their
  venvs from `bash scripts/ci/setup_venvs.sh`. A clone made before the
  history rewrite of 2026-12-16 is brought to it first, in each
  checkout: `git fetch --force --tags origin`, then `git reset --hard
  origin/feature/NeurIPS-2027-changes`.
- Ollama 0.40.16's Linux release unpacked in the home directory
  (`~/ollama-0.40.16`), the three models pulled into `~/ollama-models`,
  Neo4j's image as `~/neo4j-5.26.33-community.sif` (the commands of
  "Built" above): the models and the image live in the home directory.
- The site file `~/ilab.json`, from `scripts/grid_site.example.json`:
  `ollama.binary`, `ollama.models` and `neo4j.singularity` as above; the
  quota path `/common/users/NETID` with its budget; `slurm.gpus` 1 or 2
  and `mem_gb` 24 a GPU (24 for one, 48 for two). No `slurm.cpus`: iLab
  rejects any job that names a CPU count ("Please do not specify the
  number of CPUs"), and without it the script asks for none.
- After the history rewrite, fresh check folders. A folder records the
  commits it began with, and those of 2026-12-15 and 16 name the old
  hashes (`e24a9de`, `ceffbcb`), which a fresh clone does not hold: the
  driver refuses such a folder, saying the commit is missing
  (`docs/COMMIT_MAP.md` maps it). So first move the old folders aside,
  as a record (a link, or the folder itself), whatever they are now.
- Then each grid folder a link to a new folder under the users quota.
  Not `Cerebrum/results` itself: in a fresh clone it holds 127 tracked
  files. (`ln -s` onto a folder that is still there makes the link
  inside it, hence the move first.)
  ```bash
  cd ../Cerebrum/results
  for d in grid_check grid_check8 grid; do
      # Done already (a second run): leave it.
      [ "$(readlink "$d")" = "/common/users/NETID/grid/$d" ] && continue
      if [ -e "$d" ] || [ -L "$d" ]; then mv "$d" "$d.pre-rewrite"; fi
      mkdir -p "/common/users/NETID/grid/$d"
      ln -sn "/common/users/NETID/grid/$d" "$d"
  done
  cd -
  ```
  The folders the old links point to stay where they are, under their
  first names; only the links are renamed.

*Then one job at a time*, the next only when `squeue --me` shows the
last gone. Start with 1 or 2 GPUs: the cluster is often full (70 of its
70 GPUs in use at one moment), and Slurm's estimate of a start was no
guide (one of 2.5 days became 39 minutes). If the driver says no job
id could be read, sbatch most likely rejected the job (iLab's wrapper
exits 0 when it does): what sbatch printed follows; look at `squeue
--me` before submitting again.

1. *The probe alone*, one GPU: every service, no cell.
   ```bash
   .venv/bin/python scripts/run_grid.py --role check --prefix i1 \
       --probe --where slurm --site ~/ilab.json --submit-allocation
   ```
   It prints the cost and time statement, then `submitted job-...sh as
   job N: its log is .../results/grid_check/allocations/slurm-N.out`.
   The log shows `allocation N: 1 GPUs (GPU-...)`, `start probe` and the
   probe's record: `kind` `{"platform": "linux-x86_64", "gpu": "NVIDIA
   RTX A4500"}`, Ollama `0.40.16`, the digests `qwen2.5:7b`
   845dbda0ea48..., `llama3.1:8b` 46e0c10c039e...,
   `nomic-embed-text:latest` 0a109f422b47..., the chat models loaded
   with batch `512` and context `16384`, and `"kernel": true`. So it did
   on 2026-12-15, on ilab2, Neo4j under Singularity, Ollama without
   root, Slurm's GPU id nvidia-smi's.
   *Send back* the log and the probe's folder without its stores:
   ```bash
   cd ../Cerebrum/results/grid_check
   tar czf ~/step1.tgz --exclude stores.tar.gz \
       allocations/slurm-*.out allocations/*/probe
   ```
2. *One free cell*, one GPU: Qwen, in-house, 3 users.
   ```bash
   .venv/bin/python scripts/run_grid.py --role check --prefix i2 \
       --users 3 --only v2_qwen_inhouse_kernel_h2 \
       --where slurm --site ~/ilab.json --submit-allocation
   ```
   The log: a probe again, `start v2_qwen_inhouse_kernel_h2 (3 users`,
   then the cell's size and the quota's room, and `1 of 1 cells
   complete`. On 2026-12-15 the cell took 5 min 24 s by this log, after
   about 2.5 minutes of start-up (the probe): 316 s by its record,
   where the laptop's three runs of it took 234 to 348 s.
   *Send back*: `tar czf ~/step2.tgz --exclude stores.tar.gz
   allocations/slurm-*.out cells` from the same folder.
3. *Eight free cells*, two GPUs (`slurm.gpus` 2, `mem_gb` 48), two cells
   at a time, in a folder of their own:
   ```bash
   .venv/bin/python scripts/run_grid.py --role check --prefix i3 \
       --users 3 --root "$PWD/../Cerebrum/results/grid_check8" \
       --only v1_qwen_inhouse_kernel_h0 --only v1_qwen_inhouse_kernel_h2 \
       --only v1_qwen_inhouse_replicated_h0 \
       --only v1_qwen_inhouse_replicated_h2 \
       --only v1_qwen_inhouse_native_h0 --only v1_qwen_inhouse_native_h2 \
       --only v1_llama_inhouse_kernel_h2 --only v1_llama_inhouse_native_h2 \
       --where slurm --site ~/ilab.json --submit-allocation
   ```
   The log: two `start` lines after the probe, a new one as each cell
   ends, and `8 of 8 cells complete`. Each cell's `cell.json` names its
   A4500 in `hardware.gpus`, and its `concurrency.json` the cell beside
   it. On 2026-12-16: 8 of 8 complete, 80 to 97 s each by their records,
   with or without a neighbour, Qwen and Llama alike (82 to 112 s each
   on the laptop).
   *Send back* `tar czf ~/step3.tgz --exclude stores.tar.gz
   allocations/slurm-*.out cells` from `results/grid_check8`.

**What the jobs showed, and what they did not.** Shown: Slurm's
`CUDA_VISIBLE_DEVICES` and nvidia-smi agree on the allocation's GPUs;
Ollama's CUDA build pins to one GPU and logs the lines the job reads;
Neo4j runs under Singularity as a plain user; 24 GB a GPU and no CPU
count named are enough for a free cell; an A4500 runs a cell in about
the laptop's time (the v1 cells 0.72 to 1.00 times it; the v2 cell
within the laptop's own spread), so the statement's hours and a
`time_factor` of 1.0 hold for now. Its answers are not the laptop's
(Subtask 23c; "What the pre-registration still has to decide", item
10). Not shown: eight model servers loading at once from the
network drive (two ran at once); a Graphiti cell (Neo4j ran in the
first probe only); whether the quota counts bytes as the driver measures
them (the cells were 0.1 to 0.5 MB); whether the nodes reach Azure (no
paid cell ran). Whether a cancelled allocation gives the jobs time to
pack up (Slurm's `KillWait`) is the site's.

### What the pre-registration still has to decide (Subtask 23)

1. **Which comparison decides which claim, and at what line.** The
   analysis computes 2,386 comparisons. The minimum effects on record are
   +0.25 judge points and +0.05 accuracy; the judge-free measures have
   none (part 1 planned with 0.15). And whether anything is corrected for
   their number.
2. **The variant-adjusted interval's place**: beside the plain one, or
   deciding. Its terms were chosen on the pilot's 30 users, who are among
   the 150.
3. **Growth with H**: H = 2 minus H = 0 only, as the pilot's rule, or a
   trend over the three levels too, where H = 1 ran. The same for the
   agent count: N = 12 minus N = 3, or each step. At H = 0 only the
   count changes; at H = 2 so do the variants (2, 4 and 8 deviating
   agents, and another one for the same user's consumer).
4. **What is pooled**: Mem0 and in-house, as the pilot; whether Graphiti
   and Llama stand apart.
5. **A failed trial.** The driver sets its cell aside. How often a cell
   may run again, when a user may be given up instead (`--accept-lost`),
   and who pays: a re-run spends from its stage's ceiling. On record: 3
   Llama writers in 300 trials (`pilot_v1`, before greedy decoding), none
   in the 660 since.
6. **Each stage's ceiling**, with or without the 15% for re-runs.
7. **The decision items**: the paired unit (the analysis takes a user's
   share of their two items); whether Amendment 10's readings of the
   no-memory check apply to each model; whether the letter and length
   cues carry a line or stay readings.
8. **The anchors' rule.** Each of three scores is tested at 5%, so a
   judge that did not move spoils the window in up to 14% of cases, at
   about $80 a pass. Keep it, or correct for three.
9. **The two judges**: what is reported when they disagree on a claim.
10. **The machine**: the laptop or iLab, for all 170 cells (one kind of
    machine per grid). It moves the hours, the parallel jobs and the
    deadline, not the dollars. On iLab: up to 8 cells at once in one
    job; whether paid cells run side by side (`max_paid_jobs`), which
    Azure's rate limits decide. The pilot's spreads, from which part 1
    planned, are the laptop's.
    *Known since Subtask 23c (2026-12-20), not deciding it.* The same
    nine free cells (a v2 cell and eight v1 cells, 3 users each) on an
    iLab A4500 and on the laptop, same code, Ollama 0.40.16, digests,
    batch and context: the stored rows, the memory blocks, the injected
    rows, the judge-free measures of the store and the block, the
    probes' `passed` and the decision letters are identical; 35 of 42
    free-text answers are not, and with them what is computed from an
    answer (`profile_facts_in_answer` moved in 11 of 27 trials), while
    the laptop gave the v2 cell's answers identically in three runs over
    a week. So one kind of machine for all cells is a necessity for the
    answers and every judged score, a precaution for the blocks and the
    store's measures. An A4500 runs a cell in about the laptop's time
    (the v1 cells 0.72 to 1.00 times it, the v2 cell within the
    laptop's own spread). iLab runs
    one job at a time and is often full (70 of 70 GPUs in use at one
    moment), its start estimates no guide; up to 8 cells at once is
    untested beyond two. On iLab the Ollama version is the unpacked
    release; the laptop's app updates itself (item 11).
11. **Before the first cell**: which Ollama, 0.40.16 or a later one. The
    laptop's app installed 0.40.22 by itself on 2026-12-14 (its server
    log; it had downloaded 0.40.21 earlier); every run since 2026-11-14
    13:30 EST, every grid
    check among them, used 0.40.16 (`MODELS.md`). Each
    cell runs the program it finds, so on the laptop an update of the
    app changes it and the next cell refuses; a laptop grid on 0.40.16
    would run that release from PATH, as Subtask 23c's laptop cells
    did; on iLab it is the release unpacked; native Mem0's install
    (DEV_STATUS open decision 1); gpt-4o's retirement date on the
    deployment itself.

## Cells decided so far

- **Native k = 30 on Graphiti**, beside its k = 10 cell, to measure how
  much of a native gap is the k native kept (`BENCHMARK_V2.md`,
  Amendment 7; DEV_STATUS open decision 6 (b), confirmed 2026-11-16).
  Graphiti, because the cap binds hardest there: at k = 10 it bound in
  all 540 probes of the Graphiti smoke. The harness switch for the
  native k is the grid's to add.
- **The stress dimensions of Subtask 18** (`STRESS_DIMENSIONS.md`):
  agent count, concurrency and the faulty agent run judge-free in
  Subtask 18; their scored runs wait for the grid. Since 2026-12-12
  ("Decided"): 18 scored cells, Qwen in-house at N = 6 (the reference,
  concurrency and the four faults, in three loci), 90 users.
- **The ablations of Subtask 19** (`ABLATION.md`): Graphiti and A-MEM
  each get one confirmatory ablation in the grid; the formatting and
  budget rows (`block_format`, `block_order`, `budget`, `threshold`),
  which need the judge, are scored there. Since 2026-12-12
  ("Decided"): `budget` and `threshold` on Qwen only; the Graphiti and
  A-MEM ablation is `forget_scope: writer`.
- **Every kernel cell runs in kernel sessions** (the user, 2026-11-30;
  `GUARANTEES.md`, G6). Session binding holds only for requests that
  carry a token, so every kernel trial of the grid, v1 and v2, runs in
  a kernel session the harness opens for its user (Cerebrum
  `MethodPipeline(kernel_sessions=True)`, the default). The drivers pass
  `--kernel-sessions "$KERNEL_SESSIONS"`, default `on`; `off` is only for
  the check that sessions move no number, and the results record which
  (`run_settings.kernel_sessions`). The v2 kernel cells of Subtasks 14
  to 17 and every v1 cell on record ran without sessions.
- **Two measures in every cell** (Subtask 20b): stored rows carrying a
  private value other than their own (`private_value_rows`, G3: the
  visibility claim is per row), and the reads whose barrier wait timed
  out (G11: read-after-write holds unless a wait times out); the v2
  analysis gives both per cell, and the v1 pilot report the wait
  counts (v1 has no private statements).
- **No run starts while a conflict copy exists** under the checkouts
  (a file named `<name> <n>[.ext]` beside its original, as iCloud Drive
  wrote while the checkouts were in it): every driver runs
  `scripts/check_conflict_copies.py` first. Since Subtask 20d the
  checkouts are in `~/dev/neurips/`, outside iCloud; the check stays
  for a tree copied from a synced folder.
- **The library and the local server a cell ran on** (Subtask 20d).
  The harness imports the memory library from the AIOS checkout
  installed in its venv; each driver exports the directory it runs
  from as `AIOS_ROOT`, and the harness refuses to run when it imports
  another checkout's library. The v2 pre-flight refuses a kernel or
  replicated cell whose kernel reports another library version than
  the harness imports; the version is a hash of the library's source,
  so it does not say which directory the kernel process runs from (the
  driver starts it; seven of the eleven drivers accept a kernel already
  listening on port 8000). Every results file records the Ollama
  server's version and the digests of the models the run names
  (`experiment_metadata.local_models`), read once, when the file is
  written: a cell during which the server changed records its last
  state, and nothing compares the blocks of a grid's cells yet.
- **One `no_memory` cell per model** (the user, 2026-11-25; DEV_STATUS
  open decision 8): for each model that answers the decision items in
  the grid, a `no_memory` cell over the grid's users, judge-free, as
  `decision_nomemory150_s20` ran Qwen's (kernel locus, in-house). With
  it, each decision accuracy is also reported with the correct letters
  evened out ("The decision items").

Decided on 2026-12-12: the cell list, the users per cell and the switch
of each confirmatory ablation (option (c), part 3 of "The design").
The extractor is gpt-4o ("Decided", 5). Open: the run order beyond
part 3's, and
Subtask 23's pre-registration.

## The judge window

**Why.** The judge drifts. The same answers, judged again with the
same prompt, seed and greedy decoding (DEV_STATUS known issue 24):
- in one sitting, 92.2% of profile, 100% of task and 94.4% of
  integration scores were the same (Subtask 9d, 90 trials re-judged);
- a week apart, 75.8%, 98.8% and 83.6% (Subtask 17, 165 identical
  pilot_v1 answers), with mean differences within 0.03.

A judge that moves between the judging of two cells adds a difference
that is not theirs. So every score the paper compares comes from one
window.

**The plan.**
1. **Answers first, scores after.** Every grid cell runs with
   `--no-judge`. Each trial keeps what the judge needs: the integration
   probe's answer and the user's final profile and task context. No cell
   is judged while the grid runs.
2. **One pass over every cell**, after the last cell has finished, with
   one deployment (`gpt-5.4` on Azure, judge prompt v2, greedy
   decoding, the fixed seed), one harness commit and a fixed
   concurrency.
3. **Interleaved.** The pass judges user by user across cells: user i
   of every cell, in a seeded cell order, before user i + 1. Drift
   during the pass then falls alike on every cell, and on both sides of
   every paired comparison.
4. **Bounded.** The window runs from the pass's first judgment to its
   last and closes within 24 hours. Subtask 23 checks that bound
   against the pass's size and Azure's rate limits before the run. An
   interrupted pass resumes inside the window; one that cannot finish
   in it is redone whole in a new window, never completed in another.
5. **Anchors.** A fixed anchor set, the 165 pilot_v1 answers of
   Subtask 17's test-retest, is judged at the window's start and at its
   end. Reported per score: the share of identical scores, and the
   paired mean difference (end − start) with its 95% CI. Stated now: if
   a score's CI excludes 0, that score's judgments from the window are
   not used and the pass is redone.
6. **Recorded.** Per judgment: the window id, a timestamp, the
   deployment and its API version, and the judge prompt's sha256. Per
   results file: the window id. The analysis refuses to compare scores
   from two windows.
7. **Re-runs.** A cell re-run after its window (a failed user, known
   issue 36) is judged again, in a new window, with every cell it is
   compared against.

**Tooling Subtask 23 adds.** `rejudge.py` judges the top-level (v1)
fields, which a v2 trial mirrors from its integration probe, and since
Subtask 20 writes each judge's record on the probe too (not when a
primary judgment fails: DEV_STATUS known issue 55); it must also
interleave across results files and record the window. And a window
report: the anchors' agreement and the pass's start, end and failures.

Open: the pass's size and cost (one judge call per judged trial, plus
retries), the concurrency, and the cell order's seed.

## Size and cost (Subtask 20)

An estimate, for the decision on what Subtask 23 runs. It fixes no
cell: the cell list, the rules and the analyses are Subtask 23's to
write. The size and the budget are not decided (the user, 2026-11-25),
and no grid cell starts before they are. Where the documents leave a choice open, the choice sized here
is named and listed under "Open decisions" below. Computed 2026-11-20
from the stored runs' own records (Cerebrum `results/<run>/` and the
logs in `repo-artifacts/Cerebrum/`); no run was made for it.

**The grid as sized.** 455 cells and 68,250 user-trials, every cell at
150 users:
- **v1** (`users_v1`, all 150 users): 4 backends × 3 loci × H 0, 1, 2
  × 3 models (Qwen, Llama and GPT-4o, `MODELS.md`): 108 cells.
- **v2** (`users_v2` revision 4, with its decision items), on the same
  three models: the 12 locus × backend cells at H = 0 and at H = 2 (24
  cells a model), and each control at H = 0 in the cells the
  functional checks ran it in (`no_delete` in all 12, `no_visibility`
  in the 4 native cells, `writer_scoped` and `no_supersession` in the
  8 kernel and replicated cells: 32 a model): 168 cells.
- **The stress dimensions** (`STRESS_DIMENSIONS.md`): the cells of
  Subtask 18's functional check, on in-house and Mem0, for the stress
  pair of `MODELS.md` (Qwen and GPT-4o). Per backend and model: N 3, 6
  and 12 at H 0 and 2 in the three loci (18 cells), `concurrent` (3),
  the faults `wrong_user`, `missing_metadata`, `flood10` and `flood50`
  (12), and the load mode at 1, 4 and 16 users at a time (kernel only,
  3): 144 cells. The floods are the decided ones: 10 and 50 extra rows
  a session, against a quota of 4 writes.
- **The ablations** (`ABLATION.md`), at N = 6 in the kernel locus:
  every switch on in-house for Qwen (22 cells: 8 on the full kernel, 13
  ablated, and the replicated V4 cell); the four judged switches
  (`block_format`, `block_order`, `budget`, `threshold`) and their
  reference for GPT-4o too (5), since the formatting prediction names
  both models; one switch and its reference on Graphiti and on A-MEM
  (4, sized as a switch whose condition is H = 0): 31 cells.
- **Single cells**: native at k = 30 on Graphiti (1: Qwen, H = 0), and
  one `no_memory` cell per model (3: kernel locus, in-house,
  judge-free, as `decision_nomemory150_s20` ran it): 4 cells.

**How a row is sized.**
- **Seconds per user** are a stored cell's wall clock in its driver's
  log (its `start` and `done` lines) over its users: the writers, the
  backend's calls, the consumer's turns, the listings and the harness.
  A driver starts a phase's kernel before the phase's first cell, so a
  kernel start (17 and 19 s in `driver_mem0.log`) falls between cells
  and is left out. One cell has no such lines, the pilot's re-run of
  native Mem0 at H = 0, and is read from its own log (21:07:52 to
  21:28:23). Summed latencies are used only to split a cell's time
  (the rules below).
- **Made the grid's.** A stored cell differs from a grid cell in three
  measured ways, and each row is corrected for them:
  - before the event-driven scheduler (AIOS `c389539`, known issue 15)
    the scheduler slept 1 s, then took up the calls queued (AIOS
    `7053e0a`, with a 0.1 s wait for more), so a model call waited up
    to 1.1 s. Each call is taken here to have waited 0.85 s, the median
    of `scheduler_check_s18` (10 users, kernel in-house, the
    assistant's call: 845 ms before, 1.0 ms after). Every v1 and v2
    cell used here ran before it, and the stress, ablation and decision
    cells after. The v1 cells record the assistant's wait, the v2 cells
    none: per cell means of 0.86 to 1.03 s in-house and 0.27 to 0.68 s
    on Mem0, Graphiti and A-MEM, where a store write of over a second
    can come before the call. Had all four model calls of a v1 user
    waited its cell's mean, the in-house v1 rows would be 0.4 to 0.6 s a
    user lower, the two Mem0 rows and the Qwen and Llama rows on
    Graphiti and A-MEM 1.1 to 2.0 s higher, and the two R3 rows 0.6 s
    (Graphiti) and 1.1 s (A-MEM) higher. An R3 row is GPT-4o's in-house
    seconds, which would be 0.56 s lower, plus a backend term from
    Qwen's kernel cells' wall clocks, waits included. Those cells' mean
    waits are 0.866 s in-house, 0.566 s on Graphiti and 0.440 s on
    A-MEM, so the term would gain 4 × (0.866 − 0.566) and
    4 × (0.866 − 0.440) s. The v1 block would be 4.2 hours longer. The
    rises are overstated: in the kernel logs the judge's call came
    while the scheduler slept (it was taken up about 1.1 s after the
    call before it ended) in every user of every v1 kernel cell, as the
    in-house calls did. So did 83 to 92% of the probes' calls and 93 to
    100% of the judge's in the kernel logs of the v2 cells used here,
    whose waits were then likely near the in-house v1 ones;
  - a grid cell runs with `--no-judge` ("The judge window"): a judged
    stored user loses 3.9 s, its judge call (3.04 s, the mean of the
    2,055 judge calls in the kernel logs of the seven runs the v1 and
    v2 rows use) and the wait before it. A cell run before the new
    scheduler also loses 0.85 s for each other model call: 3 a v1 user
    (the assistant and the two writers) and 6 a v2 user (the probes);
  - a v2-type cell (on `users_v2` or its agent-count versions: the v2,
    stress and ablation cells) run before revision 4 gains its two
    decision turns: 4.9 s a user in-house and 8.3 s on Mem0
    (`decision_functional_s20`, the 10 cells with memory of each
    backend: 0.97 to 8.64 s and 5.73 to 10.41 s).

  So the 13.3 s a user of GPT-4o's v1 in-house cells become 6.9 s,
  and the 98.9 s of Qwen's v2 in-house kernel cell become 94.8 s.
- **Users.** Every row but one rests on cells of 30 users or fewer,
  scaled to 150 by the user count: an extrapolation ("Not measured"
  below). The one 150-user cell is Qwen's `no_memory`.
- **Basis.** `M30`, `M16`, `M5`, `M150`: measured on that many users in
  the run named; the range is over its cells' wall clocks per user,
  before the corrections, and "corrected" gives each cell's seconds
  after them: the loci in the order kernel, replicated, native, and in
  v1 each locus's cells by H (0, 1, 2, or 0 and 2), separated by
  semicolons. `R1` to `R10`: no cell of its own, sized by the rule
  named; a list after an `R2` gives its cells' seconds in that order.
- **Hours** are cells × users × seconds per user. **Dollars** are cells
  × users × a rate per user; the second judge's users are 45 of 150
  ("The two judges").

**Rates per user.**
- **Assistant**: GPT-4o rows only; Qwen and Llama run here. v1:
  $0.0066 (the assistant's and the two writers' calls, the 18 GPT-4o
  cells of `pilot_v1_hetero`). v2 and every row built on it: $0.019,
  not measured: Qwen's tokens a user in the v2 smokes (2,320 to 2,485
  in and 952 to 1,216 out over six probes, by backend) and two
  decision turns of 472 in and 2 out (`decision_functional_s20`) give
  $0.018 to $0.021 by backend. `no_memory`: $0.0085 (1,251 in, 541 out
  over its eight turns, `decision_nomemory150_s20`).
- **Backend extraction**, on Azure gpt-4o whatever the assistant
  (`memory.backend_llm`, `MODELS.md`). v1, from the H = 0 cells (agent
  cells at H > 0 counted fewer calls before Cerebrum `a836d69`): Mem0
  $0.065, Graphiti $0.096 and A-MEM $0.0144 a user. v2, from the
  smokes: Mem0 $0.36 (139,700 tokens in and 1,100 out), Graphiti $0.42
  (153,600 and 3,500) and A-MEM $0.10 (23,200 and 4,400). The decision
  check's Mem0 cells, at Subtask 20's code, agree: $0.34 to $0.36 a
  user with memory (6,982,522 tokens in and 55,668 out over its 65
  trials, $18.01). Under the floods on Mem0, from the 5-user cells of
  `stress_functional_f18b`: kernel $0.40, replicated and native $0.73
  at F = 10 and $2.22 at F = 50.
- **Prices**: gpt-4o $2.50 and $10 per million tokens in and out
  (Cerebrum `prices.yaml`, from price aggregators as of 2026-11-03;
  Microsoft's page not checked); GPT-5.4 $2.50 and $15 (OpenAI's model
  page, read 2026-11-20); Claude Sonnet 5.5 $2 and $10, half in the
  Message Batches API: $1 and $5 (Anthropic's API reference as bundled
  with Claude Code, its price table of 2026-11-03).
- **The judge**: $0.0058 a judgment, 1,037 tokens in and 215 out (the
  calibration's 2,000 judgments; the re-judge's 1,350: 1,015 and 211).
  **The second judge**: $0.0038, 1,711 in and 415 out (the re-judge:
  1,675 and 399). Each at k = 1, the k the rule gave it (Cerebrum
  `results/judge_reliability_s20/`); at k = 3 a judge's dollars and
  hours triple.

**The rules**, each with what it rests on:
- **R1, Llama as Qwen.** No Llama cell after Subtask 9d: none on
  Graphiti or A-MEM, none at H > 0, none on v2. Llama's rows take
  Qwen's seconds. In the two stored runs with both (Subtask 9's and
  9d's `pilot_v1` baselines: 30 users, H = 0, in-house and Mem0),
  Llama's six locus cells took 0.89 and 0.78 of Qwen's wall clock
  (0.63 to 1.16 by cell).
- **R2, GPT-4o in a v2-type cell.** No GPT-4o cell on v2, on the
  stress dimensions or under an ablation. A row takes what its Qwen
  cells spend outside the consumer's turns (wall clock less the
  consumer's summed latency, corrected as above), plus GPT-4o's time
  for the same turns: 1.07 s and 6.33 ms per completion token a call
  (a line through the pilot's 180 GPT-4o kernel trials, their latency
  less the scheduler's recorded wait, R² 0.73), for six probes with
  Qwen's completion tokens and two decision turns. What is left of a
  v1 in-house kernel user once the model's own seconds in the kernel
  log are taken out is the same for both models (4.46 s Qwen, 4.48 s
  GPT-4o), which is what the rule assumes. A concurrent or load row is
  GPT-4o's sequential row plus the difference between the two Qwen
  rows, every cell alike: +2.9 s concurrent and +1.9 s load in-house,
  and −10.3 s for Mem0's load cells, against R7's three v2 cells,
  though the load cells are kernel only. In-house, Qwen's concurrent
  cells differ from their locus's sequential cell by −9.2 to +15.9 s,
  which the records do not split into the model's speed and the
  concurrency.
- **R3, GPT-4o on Graphiti and A-MEM in v1.** No such cell. GPT-4o's
  in-house seconds, plus what the backend adds in Qwen's v1 kernel
  cells (wall clock less the model's seconds in the kernel log, against
  the in-house kernel's): 16.9 s on Graphiti and 3.3 s on A-MEM. The
  same rule gives Mem0 3.1 s, against 3.7 s measured (GPT-4o's Mem0
  cells less its in-house cells).
- **R4, H = 2 and the controls in v2.** At 30 users only H = 0 is
  measured. A cell at H = 2 or under a control takes the H = 0 seconds
  of its locus and backend (a backend's 8 controls are 3 kernel, 3
  replicated and 2 native cells). In the 5-user checks
  (`bench_v2_functional_*`, `stress_functional_f18b`) an H = 2 cell
  took 0.61 to 1.78 of its H = 0 cell (31 pairs, median 0.94), but the
  in-house kernel's 1.05 to 1.52 (4 pairs), so R4 may be low there. A
  control took 0.77 to 1.78 of its H = 0 cell (40 pairs, median 1.01,
  with `decision_functional_s20`); the three above 1.3 ran at 1.44 to
  1.78 times their reference's milliseconds per completion token.
- **R5, H = 1 on Graphiti and A-MEM in v1.** Not run. The mean of the
  H = 0 and H = 2 cells.
- **R6, the other agent counts and the identity faults.** At 30 users
  only N = 6 at H = 0, `concurrent` and the floods are measured, all
  in-house (`stress_smoke_s18`). The other levels take the N = 6,
  H = 0 seconds. At 5 users (`stress_functional_f18b`) the kernel cells
  took 67.6, 66.0 and 64.0 s at N = 3, 6 and 12 in-house and 115.0,
  114.0 and 105.2 s on Mem0, and a `wrong_user` or `missing_metadata`
  cell 0.78 to 1.17 of its reference (12 pairs).
- **R7, no 30-user cell at N = 6 on that backend.** The stress cells on
  Mem0 and the ablation pairs on Graphiti and A-MEM take the seconds
  of the v2 H = 0 cells (N = 4). At 5 users the Mem0 cells at N = 6
  come to 122.3, 114.9 and 128.7 s by the same corrections (kernel,
  replicated, native; `stress_functional_f18b`), against the v2
  cells' 132.1, 98.6 and 100.9 s used here. The decision check's Mem0
  cells at H = 0, run at Subtask 20's code (no judge, the new
  scheduler, the decision turns) and so not corrected, took 108.8,
  144.4 and 170.2 s (5 users).
- **R8, the ablation cells.** The smoke ran 10 of the 22 cells at 30
  users, and all 22 take the ten's mean, the ten included. At 5 users
  (`ablation_functional_f19b`) the other 12 took 106.1 s a user on
  average (63.0 to 141.2), against 103.1 s for the ten.
- **R9, native at k = 30.** Its k = 10 cell: the harness has no switch
  for the native k yet ("Cells decided so far").
- **R10, decision turns on Graphiti and A-MEM.** Not measured: 6.6 s a
  user, the mean of the 20 in-house and Mem0 cells with memory.

**v1**: 150 users of `users_v1`. A backend's 9 cells per model are 3
loci × H 0, 1, 2. Every row is judged.

| Cells | n | Users | s per user | Basis | Hours | Assistant $ | Backend $ | Judge $ | Second judge $ |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| Qwen and Llama (9 each), in-house | 18 | 150 | 34.9 | M30 `pilot_v1_hetero`: 9 Qwen cells, 34.5 to 49.2 s; corrected 42.8, 41.7, 38.0; 31.9, 29.5, 30.8; 39.3, 32.4, 28.1. Llama R1 | 26.2 | 0 | 0 | 16 | 3 |
| Qwen and Llama (9 each), Mem0 | 18 | 150 | 38.5 | M30 `pilot_v1_hetero`: 9 Qwen cells, 38.6 to 51.2 s; corrected 44.8, 43.2, 42.8; 40.6, 35.4, 38.0; 34.6, 35.4, 32.2. Llama R1 | 28.9 | 0 | 176 | 16 | 3 |
| Qwen and Llama (9 each), Graphiti | 18 | 150 | 51.4 | M30 `pilot_v1_graphiti` (native: `pilot_v1_graphiti_native_filter`): 6 Qwen cells at H 0 and 2, 50.1 to 63.5 s; corrected 56.4, 57.1; 53.3, 43.7; 53.9, 43.9; H = 1 R5. Llama R1 | 38.5 | 0 | 259 | 16 | 3 |
| Qwen and Llama (9 each), A-MEM | 18 | 150 | 31.3 | M30 `pilot_v1_amem`: 6 Qwen cells at H 0 and 2, 34.3 to 41.8 s; corrected 32.5, 28.9; 34.3, 27.9; 35.4, 28.9; H = 1 R5. Llama R1 | 23.5 | 0 | 39 | 16 | 3 |
| GPT-4o, in-house | 9 | 150 | 6.9 | M30 `pilot_v1_hetero`: 9 cells, 12.3 to 14.0 s; corrected 7.4, 7.6, 7.0; 7.5, 6.7, 6.0; 7.1, 6.5, 5.8 | 2.6 | 9 | 0 | 8 | 2 |
| GPT-4o, Mem0 | 9 | 150 | 10.5 | M30 `pilot_v1_hetero`: 9 cells, 15.9 to 18.8 s; corrected 10.0, 9.7, 9.4; 12.3, 10.8, 9.9; 11.9, 10.9, 9.8 | 3.9 | 9 | 88 | 8 | 2 |
| GPT-4o, Graphiti | 9 | 150 | 23.8 | R3: no cell | 8.9 | 9 | 130 | 8 | 2 |
| GPT-4o, A-MEM | 9 | 150 | 10.2 | R3: no cell | 3.8 | 9 | 19 | 8 | 2 |
| **Sum** | 108 | | | | 136.3 | 36 | 711 | 96 | 20 |

**v2**: 150 users of `users_v2`. A backend's cells per model are 6 at
H = 0 and 2 (3 loci × 2) and 8 controls. Every row is judged, on its
integration answer.

| Cells | n | Users | s per user | Basis | Hours | Assistant $ | Backend $ | Judge $ | Second judge $ |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| Qwen and Llama (6 each), in-house, H = 0 and 2 | 12 | 150 | 86.4 | M30 at H = 0: 98.9 (kernel), 99.7 (replicated) in `bench_v2_smoke_s17`, 73.0 (native) in `bench_v2_smoke_a4`; corrected 94.8, 95.6, 68.9; H = 2 R4. Llama R1 | 43.2 | 0 | 0 | 10 | 2 |
| GPT-4o, in-house, H = 0 and 2 | 6 | 150 | 16.2 | R2: no GPT-4o v2 cell; 17.2, 15.5, 16.1 | 4.0 | 17 | 0 | 5 | 1 |
| Qwen and Llama (8 each), in-house, controls | 16 | 150 | 88.6 | the same cells, 3 : 3 : 2; R4. Llama R1 | 59.1 | 0 | 0 | 14 | 3 |
| GPT-4o, in-house, controls | 8 | 150 | 16.3 | R2: no GPT-4o v2 cell; the same cells, 3 : 3 : 2 | 5.4 | 23 | 0 | 7 | 1 |
| Qwen and Llama (6 each), Mem0, H = 0 and 2 | 12 | 150 | 110.5 | M30 at H = 0: 132.8 (kernel), 99.3 (replicated) in `bench_v2_smoke_s17`, 101.6 (native) in `bench_v2_smoke_a4`; corrected 132.1, 98.6, 100.9; H = 2 R4. Llama R1 | 55.2 | 0 | 648 | 10 | 2 |
| GPT-4o, Mem0, H = 0 and 2 | 6 | 150 | 44.1 | R2: no GPT-4o v2 cell; 48.6, 40.9, 42.8 | 11.0 | 17 | 324 | 5 | 1 |
| Qwen and Llama (8 each), Mem0, controls | 16 | 150 | 111.7 | the same cells, 3 : 3 : 2; R4. Llama R1 | 74.5 | 0 | 864 | 14 | 3 |
| GPT-4o, Mem0, controls | 8 | 150 | 44.3 | R2: no GPT-4o v2 cell; the same cells, 3 : 3 : 2 | 14.8 | 23 | 432 | 7 | 1 |
| Qwen and Llama (6 each), Graphiti, H = 0 and 2 | 12 | 150 | 181.2 | M30 at H = 0: 184.5, 186.8, 179.4 (kernel, replicated, native) in `bench_v2_smoke_s17`; corrected 182.1, 184.4, 177.0; H = 2 R4. Llama R1 | 90.6 | 0 | 756 | 10 | 2 |
| GPT-4o, Graphiti, H = 0 and 2 | 6 | 150 | 132.9 | R2: no GPT-4o v2 cell; 129.8, 133.7, 135.3 | 33.2 | 17 | 378 | 5 | 1 |
| Qwen and Llama (8 each), Graphiti, controls | 16 | 150 | 181.7 | the same cells, 3 : 3 : 2; R4. Llama R1 | 121.1 | 0 | 1,008 | 14 | 3 |
| GPT-4o, Graphiti, controls | 8 | 150 | 132.6 | R2: no GPT-4o v2 cell; the same cells, 3 : 3 : 2 | 44.2 | 23 | 504 | 7 | 1 |
| Qwen and Llama (6 each), A-MEM, H = 0 and 2 | 12 | 150 | 118.2 | M30 at H = 0: 122.9, 121.2, 117.5 (kernel, replicated, native) in `bench_v2_smoke_amem`; corrected 120.5, 118.8, 115.1; H = 2 R4. Llama R1 | 59.1 | 0 | 180 | 10 | 2 |
| GPT-4o, A-MEM, H = 0 and 2 | 6 | 150 | 74.7 | R2: no GPT-4o v2 cell; 75.4, 74.6, 74.1 | 18.7 | 17 | 90 | 5 | 1 |
| Qwen and Llama (8 each), A-MEM, controls | 16 | 150 | 118.5 | the same cells, 3 : 3 : 2; R4. Llama R1 | 79.0 | 0 | 240 | 14 | 3 |
| GPT-4o, A-MEM, controls | 8 | 150 | 74.8 | R2: no GPT-4o v2 cell; the same cells, 3 : 3 : 2 | 24.9 | 23 | 120 | 7 | 1 |
| **Sum** | 168 | | | | 738.0 | 160 | 5,544 | 144 | 28 |

**The stress dimensions**: 150 users of the agent-count datasets
(`agents_n3`, `agents_n6`, `agents_n12`, derived from `users_v2`, 150
users each). The load rows are not judged.

| Cells | n | Users | s per user | Basis | Hours | Assistant $ | Backend $ | Judge $ | Second judge $ |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| Qwen, in-house, agent count and the two identity faults | 24 | 150 | 70.5 | M30 `stress_smoke_s18`: the N = 6, H = 0 cells, 59.5 to 68.8 s; corrected 73.7, 64.4, 73.4; other levels R6 | 70.5 | 0 | 0 | 21 | 4 |
| Qwen, in-house, concurrent | 3 | 150 | 73.4 | M30 `stress_smoke_s18`: 59.6 to 75.4 s; corrected 64.5, 80.3, 75.6 | 9.2 | 0 | 0 | 3 | 1 |
| Qwen, in-house, flood10 and flood50 | 6 | 150 | 75.2 | M30 `stress_smoke_s18`: 64.6 to 78.2 s; corrected 83.1, 74.7, 69.5, 72.3, 79.7, 71.9 (F = 10, then F = 50) | 18.8 | 0 | 0 | 5 | 1 |
| Qwen, in-house, load 1, 4, 16 (kernel) | 3 | 150 | 72.4 | M16 `stress_functional_f18b`: 60.1 to 79.8 s; corrected 84.7, 67.6, 65.0 (M 1, 4, 16) | 9.1 | 0 | 0 | 0 | 0 |
| Qwen, Mem0, agent count, concurrent, the two identity faults | 27 | 150 | 110.5 | R7: the three v2 Mem0 H = 0 cells; corrected 132.1, 98.6, 100.9 | 124.3 | 0 | 1,458 | 23 | 5 |
| Qwen, Mem0, floods, kernel | 2 | 150 | 132.1 | R7: the v2 Mem0 kernel cell | 11.0 | 0 | 120 | 2 | 0 |
| Qwen, Mem0, flood10, replicated and native | 2 | 150 | 99.8 | R7: the v2 Mem0 replicated and native cells; corrected 98.6, 100.9 | 8.3 | 0 | 219 | 2 | 0 |
| Qwen, Mem0, flood50, replicated and native | 2 | 150 | 226.2 | M5 `stress_functional_f18b`: 212.4 and 223.4 s; corrected 220.7, 231.7 | 18.9 | 0 | 666 | 2 | 0 |
| Qwen, Mem0, load 1, 4, 16 (kernel) | 3 | 150 | 100.2 | M16 `stress_functional_f18b`: 86.6 to 98.5 s; corrected 99.0, 94.9, 106.8 (M 1, 4, 16) | 12.5 | 0 | 162 | 0 | 0 |
| GPT-4o, in-house, agent count and the two identity faults | 24 | 150 | 16.0 | R2: no GPT-4o cell; 16.5, 15.9, 15.5 | 16.0 | 68 | 0 | 21 | 4 |
| GPT-4o, in-house, concurrent | 3 | 150 | 18.9 | R2: no GPT-4o cell; its sequential row's 16.0 + 2.9, every cell | 2.4 | 9 | 0 | 3 | 1 |
| GPT-4o, in-house, flood10 and flood50 | 6 | 150 | 17.0 | R2: no GPT-4o cell; 16.9, 15.8, 15.5, 17.2, 18.6, 17.8 (F = 10, then F = 50) | 4.2 | 17 | 0 | 5 | 1 |
| GPT-4o, in-house, load 1, 4, 16 (kernel) | 3 | 150 | 17.9 | R2: no GPT-4o cell; its sequential row's 16.0 + 1.9, every cell | 2.2 | 9 | 0 | 0 | 0 |
| GPT-4o, Mem0, agent count, concurrent, the two identity faults | 27 | 150 | 44.1 | R2: no GPT-4o cell; 48.6, 40.9, 42.8 | 49.6 | 77 | 1,458 | 23 | 5 |
| GPT-4o, Mem0, floods, kernel | 2 | 150 | 48.6 | R2: no GPT-4o cell | 4.0 | 6 | 120 | 2 | 0 |
| GPT-4o, Mem0, flood10, replicated and native | 2 | 150 | 41.9 | R2: no GPT-4o cell; 40.9, 42.8 | 3.5 | 6 | 219 | 2 | 0 |
| GPT-4o, Mem0, flood50, replicated and native | 2 | 150 | 170.9 | R2: no GPT-4o cell; 170.3, 171.5 | 14.2 | 6 | 666 | 2 | 0 |
| GPT-4o, Mem0, load 1, 4, 16 (kernel) | 3 | 150 | 33.8 | R2: no GPT-4o cell; its sequential row's 44.1 − 10.3, every cell | 4.2 | 9 | 162 | 0 | 0 |
| **Sum** | 144 | | | | 382.9 | 207 | 5,250 | 116 | 22 |

**The ablations**: 150 users of `agents_n6`, kernel locus. Only the
rows of the four judged switches are judged.

| Cells | n | Users | s per user | Basis | Hours | Assistant $ | Backend $ | Judge $ | Second judge $ |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| Qwen, in-house, the four judged switches and their reference | 5 | 150 | 110.9 | M30 `ablation_smoke_s19`: 10 cells, 97.1 to 116.7 s; every cell at the ten's corrected mean (R8) | 23.1 | 0 | 0 | 4 | 1 |
| Qwen, in-house, the other seven switches | 17 | 150 | 110.9 | M30 `ablation_smoke_s19`: 10 cells, 97.1 to 116.7 s; every cell at the ten's corrected mean (R8) | 78.6 | 0 | 0 | 0 | 0 |
| GPT-4o, in-house, the four judged switches and their reference | 5 | 150 | 18.9 | R2: no GPT-4o cell | 3.9 | 14 | 0 | 4 | 1 |
| Qwen, Graphiti, one switch and its reference | 2 | 150 | 182.1 | R7: the v2 Graphiti kernel cell | 15.2 | 0 | 126 | 0 | 0 |
| Qwen, A-MEM, one switch and its reference | 2 | 150 | 120.5 | R7: the v2 A-MEM kernel cell | 10.0 | 0 | 30 | 0 | 0 |
| **Sum** | 31 | | | | 130.8 | 14 | 156 | 8 | 2 |

**Single cells.** The k = 30 cell is judged; the `no_memory` cells are
not.

| Cells | n | Users | s per user | Basis | Hours | Assistant $ | Backend $ | Judge $ | Second judge $ |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| Qwen, native Graphiti at k = 30 | 1 | 150 | 177.0 | R9: its k = 10 cell, `bench_v2_smoke_s17` | 7.4 | 0 | 63 | 1 | 0 |
| Qwen and Llama, `no_memory` | 2 | 150 | 31.2 | M150 `decision_nomemory150_s20` (Qwen). Llama R1 | 2.6 | 0 | 0 | 0 | 0 |
| GPT-4o, `no_memory` | 1 | 150 | 12.5 | R2: no GPT-4o cell | 0.5 | 1 | 0 | 0 | 0 |
| **Sum** | 4 | | | | 10.5 | 1 | 63 | 1 | 0 |

**The judges.** Judged, once by the primary judge: every v1 answer, and
the integration answer of every v2, stress and k = 30 user, the
controls' included; of the ablations, the four judged switches and
their reference. Not judged: `no_memory`, the load cells and the other
ablation cells.

| Pass | Judgments | Hours | $ |
|---|---:|---:|---:|
| Primary judge, one pass over every judged answer | 62,850 | 14.9 | 365 |
| Its anchors: 165 answers at the start and at the end | 330 | 0.1 | 2 |
| Second judge: 45 of 150 users, one batch | 18,855 | | 72 |

- The pass is timed at the calibration's rate: 2,000 judgments in 28
  minutes 27 seconds at 8 workers (17:09:12 to 17:37:39 UTC), 0.85 s a
  judgment. The re-judge of 1,350 answers, one process per results
  file, took 21 minutes 16 seconds: 0.95 s a judgment, or 16.6 hours
  for the pass. Either is inside the window's 24 hours, if the rate
  holds for 15 hours (it is measured over 28 minutes) and Azure's
  limits allow it: they are not known, and the pass drew about 88,000
  tokens a minute.
- The second judge's batch runs at Anthropic, not here. The
  calibration's batch of 2,000 requests was collected 3 minutes 12
  seconds after its submission, and the re-judge's 1,350 ended 4
  minutes 2 seconds after theirs. 18,855 requests are under the
  Batches API's 100,000 a batch; its 256 MB a batch is not checked
  against the requests' size.

**Totals.**

| Block | Cells | Hours | Days | Assistant $ | Backend $ | Judge $ | Second judge $ |
|---|---:|---:|---:|---:|---:|---:|---:|
| v1 | 108 | 136.3 | 5.7 | 36 | 711 | 96 | 20 |
| v2 | 168 | 738.0 | 30.8 | 160 | 5,544 | 144 | 28 |
| The stress dimensions | 144 | 382.9 | 16.0 | 207 | 5,250 | 116 | 22 |
| The ablations | 31 | 130.8 | 5.5 | 14 | 156 | 8 | 2 |
| Single cells | 4 | 10.5 | 0.4 | 1 | 63 | 1 | 0 |
| The judge's pass and anchors | | 15.0 | 0.6 | | | 2 | |
| **Sum** | 455 | 1,413.5 | 58.9 | 418 | 11,724 | 367 | 72 |

- **Serially**: 1,414 hours, 58.9 days of 24 hours, at the speeds the
  stored cells ran at.
- **Dollars**: $12,509 on Azure (assistant 418, backend extraction
  11,724, the judge 367) and $72 for the second judge: $12,581. Backend
  extraction is 93% of it; the stress cells on Mem0 alone are $5,250.
- **By model**: Qwen 192 cells and 768 hours, Llama 93 and 351, GPT-4o
  170 and 280; in dollars, to the nearest 10: 5,100, 2,180 and 5,300.

**The laptop's speed.** Qwen's time per completion token moves with the
laptop's heat and power state (DEV_STATUS known issue 48), and the rows
above are as measured, on whichever day their run fell. The same cell
(N = 6, H = 0, kernel, in-house, 30 users; 965 and 969 completion tokens
a user) took 68.8 s a user in `stress_smoke_s18` on 2026-11-17 (69.4 ms
per completion token) and 102.0 s in `ablation_smoke_s19` on 2026-11-18
(102.1 ms). As bounds, every local-model row's model time (its
consumer's and decision turns, and in v1 the writers' generation) is
rescaled to the fastest and the slowest speed a stored 30-user Qwen cell
had, the old scheduler's 0.85 s a call taken out: 40.8 and 75.1 ms per
completion token in v1 (`pilot_v1_amem` replicated, `pilot_v1_hetero`
kernel in-house, both H = 0), 49.0 and 115.2 ms in the v2-type cells
(`bench_v2_smoke_a4` native Mem0, `ablation_smoke_s19` `quota` at
F = 50). That gives 1,193 and 1,926 hours for the cells: 50.3 and 80.9
days with the judge's pass. GPT-4o's rows do not move.

**What can run at once.** As the drivers stand, one cell at a time:
- Every driver starts its kernel on port 8000 (all but
  `run_pilot_v1.sh` refuse a port in use) and rewrites its checkout's
  one `config.yaml` for each phase (`run_bench_v2.sh`,
  `run_stress_s18.sh`, `run_ablation.sh`, the pilot drivers). So one
  driver per checkout at a time.
- Two local-model cells would share Ollama, which bounds throughput.
  In the load mode 16 in-house users took 79.8, 62.7 and 60.1 s a user
  at 1, 4 and 16 at a time (0.75, 0.96 and 1.00 users a minute), and
  on Mem0 90.8, 86.6 and 98.5 s (`stress_functional_f18b`).
- GPT-4o cells use the laptop for the embedder, the kernel and the
  harness only (and Neo4j on Graphiti). Their 280 hours could overlap
  local-model cells on a second kernel with its own checkouts, port and
  stores: the harness takes its kernel from `CEREBRUM_KERNEL_URL` (a v2
  run refuses a `--kernel-url` other than the configured one), but no
  driver takes a port. That bounds the gain at 11.7 days. It is not
  measured, and both kernels would load Ollama and Azure.
- The judge's pass comes after the last cell, by design ("The judge
  window"), through a kernel too. The second judge's batch runs at
  Anthropic, after the pass.
- Never at once: two cells of one kernel (one memory thread, one store
  directory, one tombstone file) or two with one run id (known issue
  36). Graphiti cells share one Neo4j database, kept apart by group id.

**Not measured, or not in the sizes.**
- **Cells without a cell of their own.** 256 of the 455 cells have no
  stored cell of their model, backend and condition at any user count:
  Llama's 93, GPT-4o's 152 (all but its 18 v1 cells on in-house and
  Mem0), Qwen's 6 v1 cells at H = 1 on Graphiti and A-MEM, the k = 30
  cell and the 4 ablation cells on Graphiti and A-MEM. 116 are
  measured on 5 or 16 users only, and 83 on 30 or more.
- **150 users.** No cell with a store in the runs used here has more
  than 30 users. In the one 150-user cell (`no_memory`, no store) users
  30 to 149 took 1.13 times the first 30's latency a user at the same
  completion tokens: the laptop slowed (51 to 58 ms per completion
  token). Within the 30-user v2 cells, what a user spent outside the
  consumer's turns (the writes, the backend, the listings, the judge)
  changed from the first third of the users to the last by 0.89 to 1.06
  (Graphiti 0.97 to 1.04, A-MEM 0.97 to 0.99): it did not grow with the
  store. A cell's time per user rose by up to 1.57 where the model
  slowed (`bench_v2_smoke_s17`, in-house kernel: 75 to 117 ms per
  completion token). Whether Graphiti slows as its one Neo4j database
  grows is not measured: the grid's Graphiti cells are 10,800
  user-trials, against 505 in the stored Graphiti runs measured here.
- **The decision turns** are measured on 5 users a cell, and vary from
  cell to cell (0.97 to 10.41 s a user over the 20 cells with memory).
  On Graphiti and A-MEM they are not measured (R10).
- **Re-runs.** A cell with a failed user is re-run whole, under a new
  run id (known issue 36), and a 150-user cell holds five times a
  30-user cell's trials. One of the pilot's 36 cells was re-run, for an
  Azure connection drop. A cell with writer failures in more than 20%
  of its trials reports no scores (`MODELS.md`); Llama's writers fail
  more often than Qwen's. No allowance is made here, nor for the judge
  window's redos: a pass that overruns its 24 hours or fails its
  anchors is redone whole (15.0 hours and $367 again), and a cell
  re-run after the window is judged again with every cell it is
  compared against ("The judge window", steps 4, 5 and 7).
- **Prices and limits.** Azure's own prices were not read.
  `prices.yaml` lists regional gpt-4o deployments 10% higher ($2.75 and
  $11), and OpenAI's page prices regional processing of GPT-5.4 10%
  higher. The Azure deployments' rate limits are not known: the stored
  runs ran one cell at a time. By its tokens and seconds a user, a Mem0
  kernel cell on Qwen draws about 64,000 gpt-4o tokens a minute, a
  Graphiti kernel cell 52,000, and a GPT-4o Mem0 cell, being faster,
  about 198,000: 192,000 for Mem0's extraction and 6,300 for the
  assistant, both on Azure `gpt-4o` (`MODELS.md`).
- **The stress dimensions on Graphiti and A-MEM** are not in the grid
  as sized: Subtask 18 ran in-house and Mem0, and its driver has no
  phase for the other two. By the v2 rows, the 27 sequential and
  concurrent cells a model would be, for a local model, 204 hours and
  $1,701 of backend calls ($1,729 with both judges) on Graphiti, and
  133 hours and $405 ($433) on A-MEM. Their flood cells cannot be
  sized: no flooded Graphiti or A-MEM write is measured.
- **The ablations on Mem0** are not in it either (`run_ablation.sh`
  takes `BACKEND=mem0`; `ABLATION.md`'s checks are in-house). By R7 its
  22 cells would be 121 hours and at least $1,188 a model.
- **`kernel_private` and Subtask 9's two baselines** (`naive_concat`,
  `vanilla_rag`) are not in the list above and are not sized.

**Three options.** None is chosen here.

**(a) Run everything as sized.** 455 cells at 150 users: 58.9 days run
serially (50.3 to 80.9 by the bounds above) and about $12,580, before
re-runs.
- It needs first, and none of it existed on 2026-11-20 (what is still
  missing is listed under "The design", option (c)): an H = 1 and
  H = 2 schedule
  for v1's 150 users (`pilot_v1_schedule.json` covers 30) and a v2
  schedule for H = 2 (`BENCHMARK_V2.md`, "Loci and backends"); the
  harness switch for the native k; drivers for 150 users (the stress
  and ablation drivers fix `pilot_v2`, the pilot drivers `pilot_v1`);
  a v1 driver for in-house and Mem0 at the grid's commit
  (`run_pilot_v1.sh` runs only at the `pilot-v1-code` tag, and
  `run_pilot_v1_graphiti.sh` takes only `graphiti` and `amem`), and a
  `--no-judge` mode in both pilot drivers (each passes `--judge-model`
  on every cell); Llama in the grid's drivers (none of the pilot, v2,
  stress or ablation drivers maps it; `run_pilot_baseline.sh`, v1 at
  H = 0 and judged, does) and GPT-4o where `run_stress_s18.sh` and
  `run_ablation.sh` know only Qwen; `run_ablation.sh` for Graphiti and
  A-MEM (it takes `inhouse` and `mem0`); the judge window's tooling
  ("The judge window"); and the pre-registration.
- It needs throughout: the laptop awake and on power for two months or
  more (a cell of `bench_v2_functional_a4` ran through a clamshell
  sleep only in its dark wakes of 9 to 17 seconds, was stopped after
  the wake and was run again), and a network Azure accepts for the
  1,058 hours (44 days) of cells that call it. Azure refused this
  machine's calls after a router restart and under a second VPN
  (Subtasks 18 and 20). The 106 in-house cells on local models (340
  hours) call nothing outside.
- It gives every cell of the list at 150 users.

**(b) A reduced grid**: (a) with four cuts. Together: 303 cells, 652
hours of cells and a 9-hour judge pass: 27.5 days run serially (23.1
to 38.5 by the bounds), about $5,025. Three of the cuts run cells at
fewer than 150 users (the controls and the judge-free ablations at 30,
the load cells at 16), against "every scored cell at 150 users" (this
file's opening, `BENCHMARK_V2.md` Amendment 7): choosing them changes
that rule.
- **v2 without Llama** (its 56 cells and its `no_memory` cell). Saves
  292 hours and $1,906. Costs: v2 rests on one local and one API
  model, with no second small model reading the same blocks; v1 keeps
  all three. v2's writers call no model, so the writer failures that
  set Llama apart in `MODELS.md` are not what its v2 cells would test.
- **The controls on Qwen only, at `pilot_v2`'s 30 users** (32 cells of
  30 users in place of 64 of 150). Saves 223 hours and $2,052. Costs:
  each control rests on 30 users and one model. A rate at 0 or 1
  carries a Wilson interval 0.11 wide where 150 users give 0.025, and
  a control's decision items are 60 a cell, against 300. No control is
  paired with the GPT-4o cells. On these 30 users the decision items'
  key is uneven (correct letters A 22, B 8, C 22, D 8; one letter
  throughout scores 0.13 to 0.37; the earlier of the correct and the
  stale option is the correct one on 0.62 of items), so a control's
  decision accuracy carries that key ("The decision items"); the other
  120 users' key is even (A 63, B 58, C 58, D 61), and 30 of them could
  be chosen to avoid it. In the kernel locus two of the controls
  (`supersession: off`, `forget_scope: writer`) also run among the
  ablations, at N = 6, but under (b) at 30 users too.
- **The stress dimensions on Qwen, and on GPT-4o at N = 6
  in-house.** Qwen keeps every cell but Mem0's nine agent-count cells
  at H = 2; the load cells, on both backends, run at 16 users, as
  measured so far; GPT-4o keeps only the N = 6 in-house cells (18: the
  reference, `concurrent` and the four faults). 63 cells cut. Saves 149
  hours and $3,469. Costs: the stress predictions, stated per locus,
  are shown on an API model at N = 6 in-house only (no GPT-4o cell on
  Mem0, at H = 2, or at N = 3 or 12); the agent count at H = 2 on
  in-house only (v2 keeps Mem0 at H = 2, with N = 4); the load mode on
  one model and at 16 users.
- **The judge-free ablation cells at 30 users** (the seven other
  switches' 17 cells and the two pairs on Graphiti and A-MEM; the four
  judged switches stay at 150 users on both models). Saves 83 hours and
  $125. Costs: the four switches the smoke ran (`barrier`, `identity`
  under `wrong_user`, `quota`, `forget_scope`) keep intervals of the
  smoke's width, on a re-run at the grid's commit (each primary
  interval excluded 0 there). `visibility`, `supersession`,
  `consumer_config` and `identity` under V2, with their references,
  have no run at 30 users (5 users in `ablation_functional_f19b`,
  where three predicted primary intervals included 0 and the V2 rule
  did not hold), and no ablation has run on Graphiti or A-MEM: whether
  30 users suffice for them is not known.
- Kept whole: v1 (136 hours: 10% of (a)'s cell hours, 21% of (b)'s);
  v2's 48 cells at H = 0 and 2 on Qwen and GPT-4o; Qwen's stress cells
  but nine; the k = 30 cell; both judges. So every prediction the
  documents state keeps a test at 150 users, but the controls and the
  judge-free ablations (at 30 users) and the load mode (at 16). Not
  cut, though it could be: Llama in v1 (36 cells, 59 hours, $274), the
  workshop's third model (`MODELS.md`). The claims document
  `ABLATION.md` cites was not read for this: it is not among either
  repository's tracked files.

**(c) Run it elsewhere** (a university cluster, or other machines).
What that would need, from the code as it stands:
- **A unit of work that can be copied.** One job is one driver with its
  own AIOS and Cerebrum checkouts (a driver rewrites `config.yaml`, and
  the kernel's and the agents' stores live under the checkouts), its
  own kernel port, its own Ollama and, for Graphiti, its own Neo4j or
  its own groups in a shared one. The drivers fix port 8000; the
  harness reads its kernel from `CEREBRUM_KERNEL_URL`. So: a port
  parameter in the drivers, and a job per cell. The drivers' variables
  narrow a run to one cell (`PHASES`, `METHODS` and `CONDITIONS`;
  `LEVELS` in `run_pilot_v1_graphiti.sh`; in `run_ablation.sh`,
  `ABLATE` and `CONDITIONS`, to one switch's cells under one
  condition). A job per phase would run up to 136 hours (Qwen's stress
  `agent` phase, 36 cells): that bounds the time at any K above about
  10, and may exceed a cluster's wall-clock limit.
- **The models.** Ollama 0.40.16 (this machine's server since
  2026-11-14; `MODELS.md`) serving the pinned Qwen, Llama and
  embedding models (`MODELS.md`'s digests): 4.68, 4.92 and 0.27 GB of
  weights (this machine's Ollama manifests), and the cache of a
  16,384-token context (the `num_ctx` the stored Qwen cells of
  Subtasks 17 to 20 record, known issue 29), not measured; one GPU a
  job for the local-model cells. GPT-4o cells need the embedder only.
- **The results.** About 14 GB of results and logs for the grid, at
  the stored runs' sizes (30 KB a v1 user-trial in `pilot_v1_hetero`;
  0.21, 0.28 and 0.45 MB a v2, stress and ablation one in
  `bench_v2_smoke_s17`, `stress_smoke_s18` and `ablation_smoke_s19`),
  to come back here for the judge window and pass
  `archive_artifacts.py`'s key scan before they are archived.
- **Azure from there.** The resource admits listed networks: it
  refused this machine's calls when they left from an address outside
  them, after a router restart and under a second VPN that held the
  route while the university tunnel carried nothing (DEV_STATUS,
  Subtasks 18 and 20). A node of that university may already be
  admitted; the check is one authenticated call from a node (a keyless
  request gets 401 either way). Otherwise the cluster's addresses must
  be admitted, or the cells that call Azure stay here: all but the 106
  in-house local-model cells.
- **Secrets on shared storage**: the Azure variables and the Neo4j
  credentials, kept in `AIOS/.env` (DEV_STATUS, Subtasks 6 and 16).
  The second judge's token is fetched on this machine at call time,
  and both judges need only the stored answers, so the judging can
  stay here.
- **Neo4j** 5.26.33 for the Graphiti cells: a Docker container here.
- **One kind of machine per comparison.** Qwen and Llama repeat their
  answers on this laptop under the fixed decoding (`MODELS.md`); across
  hardware that is not checked. Cells compared with each other would
  run on one kind of machine, the stored laptop runs would not be mixed
  in, and latency and the load mode would measure the cluster.
- **A smoke there first**, as each new backend had: the 12 v2 cells at
  H = 0 on Qwen at 30 users are 12.4 hours on one worker and $79 of
  backend calls, and the in-house cells' blocks can be compared with
  the stored ones probe by probe.
- **What it buys**: with K one-cell jobs at once, about 1,398 / K
  hours of cells (175 at 8, 87 at 16), never less than the longest
  cell's 9.4 hours, plus the judge's pass, if the cluster's speed
  matches this laptop's. K jobs multiply the load on Azure (above).
- **Not known**: the cluster's GPUs, queue and storage, whether its
  nodes may call Azure, and whether it runs containers.

**Open decisions.** Each is sized above under the choice named first.
1. **v2's models.** The three of v1, or the stress pair: Llama's 56
   cells and its `no_memory` cell are 292 hours and $1,906.
2. **The controls.** Every control in each cell it applies to, at 150
   users on three models, judged (96 cells, 423 hours, $3,360); or
   fewer users, models or cells, or unjudged (their 14,400 answers are
   $84 of the judge and $16 of the second judge).
3. **The stress dimensions' cells.** The functional check's 72 cells a
   model on in-house and Mem0 for Qwen and GPT-4o (383 hours, $5,595);
   or the smoke's design (12 in-house cells a model: 37 hours on Qwen);
   or more backends (Graphiti and A-MEM, above). The agent count at
   the check's H 0 and 2, or at H 1 too (`STRESS_DIMENSIONS.md` keeps
   H's levels {0, 1, 2} at every N: 36 more cells for the two models,
   90 hours, $1,061).
   The load cells at 150 users (12 cells, 28 hours, $342) or at the
   check's 16; and unjudged, or judged (1,800 judgments, $12.49 with
   the second judge).
4. **The ablations.** Which switches run at 150 users and on which
   models: GPT-4o is sized on all four judged switches, but only the
   formatting prediction names both models; the budgeted ranking's
   names none (GPT-4o's `budget` and `threshold` cells are 1.6 hours
   and $8); whether Mem0 gets the set; which switch Graphiti and A-MEM
   get (a `quota` or `barrier` switch needs flood or concurrent cells
   there, which nothing measures), and whether it is judged (sized
   judge-free; a judged pair is $2.08 more, and under (b) a judged
   ablation at 30 users); and whether the five full-kernel cells that
   repeat stress cells (23 hours) run once.
5. **v1 and v2 at H > 0 on 150 users.** Which schedule: the pilot's
   balanced design extended to 150 users (each H = 1 pairing 15 times,
   for 3), or another rule; and v2's at H = 2. No H > 0 cell can start
   before it.
6. **The native k = 30 cell.** One cell (Qwen, H = 0: 7.4 hours, $64)
   or one a model (GPT-4o's by R2: 5.6 hours, $67).
7. **Each model's `no_memory` cell** (DEV_STATUS open decision 8).
   Decided 2026-11-25: one per model that answers the decision items
   in the grid. Still open: whether Qwen's existing run is kept (78
   minutes) or run again at the grid's commit; Llama's, which exists
   only if Llama runs v2 (decision 1); and whether the cell's
   integration answer is judged. GPT-4o's is one draw (31 minutes and
   $1.28 by R2).
8. **Measuring before the list is fixed.** The rows without a cell
   could be measured first, at R1's and R2's sizes: a 30-user GPT-4o
   v2 cell on each backend, 2.2 hours and $30 in all; a 30-user Llama
   cell on each backend in v1 and in v2, 5.4 hours and $33; one
   150-user in-house v2 kernel cell, 4.0 hours and no Azure call
   without its judge.
9. **Azure's prices and limits.** Read the two deployments' own prices
   (global or regional) and rate limits before a budget is fixed:
   backend extraction is $11,724 at `prices.yaml`'s price.
10. **Re-runs.** No allowance is made; one could be budgeted once the
    failure rate at 150 users is known.
11. **v1's users at 150.** `users_v1`, all 150 (`pilot_v1` is its
    first 30), as sized; its attributes are skewed (known issue 22:
    fine for paired locus comparisons, a limit on any claim about
    attribute coverage). Or another set.
12. **Native Mem0's install** (DEV_STATUS open decision 1). Sized on
    the default install, which the agents run (`mem0ai` 2.0.2 without
    its `[nlp]` extra); the full one, with spaCy, is not measured.
13. **The judge pass's concurrency** ("The judge window" leaves it
    open). Sized at the calibration's 8 workers (0.85 s a judgment,
    15.0 hours); another is not measured, and Azure's limits are not
    known.

## The two judges (Subtask 20)

Definitions, the reliability protocol and the k rule are in
`METRICS.md` ("Judged measures"). Fixed here for the grid:

**Decoding differs, and neither judge is claimed to be deterministic.**
The primary judge, `gpt-5.4` on Azure, decodes greedily (temperature
0.0) with a best-effort seed (20261105). The second judge, Claude
Sonnet 5.5, uses default sampling: its API accepts no sampling
parameter. Repeatability is measured for each judge by the repeat
protocol (10 judgments of each of 200 calibration answers), and the k
rule (the smallest k in {1, 3, 5} whose median reaches Krippendorff's
alpha ≥ 0.80 on Profile and Integration) is applied to each judge
separately. If the two judges need different k, each is used at its
own k and both are reported.

| Judge | k | Cost multiplier | Evidence |
|---|---|---|---|
| `gpt-5.4` (primary) | 1 | 1 call per judged answer | median-of-1 alpha: Profile 0.864 [0.827, 0.893], Integration 0.906 [0.876, 0.929] (Cerebrum `results/judge_reliability_s20/`) |
| Claude Sonnet 5.5 (second) | 1 | 1 call per answer in its subset | median-of-1 alpha: Profile 0.966 [0.951, 0.977], Integration 0.963 [0.947, 0.975] (Cerebrum `results/judge_reliability_s20/`) |

Both judges reach the rule's 0.80 with one judgment, so each answer is
judged once by each judge that scores it. (At k > 1 an answer would be
judged k times in the window, its score the median, every repeat
recorded.)

**The second judge's subset** (superseded on 2026-12-12: the second
judge scores every judged answer, "Decided", 2; the rule is kept as it
was written). Fixed before the grid runs. The second
judge scores 30% of the judged answers, at its k, chosen by user, so
the same users are in the subset in every cell and every paired
difference of the grid (kernel − other, H2 − H0) also exists on the
subset:
- strata: echo users (i mod 9 in {0, 4, 8}, `synth_v2.is_echo_user`)
  and the other users;
- order: within each stratum, the indices of users_v2's 150 users in
  the order `random.Random(20261121).shuffle` gives the stratum's
  sorted list (echo stratum shuffled first, then the other, from one
  generator);
- a cell with users U takes, from each stratum, the first
  round(0.3 × |U ∩ stratum|) of U's users in that order (at least one
  when U has a user of the stratum); at 150 users, 15 echo and 30
  others, 45 in all;
- the subset never depends on a score: it is fixed by the user index
  alone.

Code: Cerebrum `judge.second_judge_users(users)`. At 150 users it is
users 4, 5, 7, 11, 15, 16, 20, 25, 26, 27, 28, 32, 36, 38, 41, 43, 44,
49, 54, 56, 57, 60, 61, 62, 66, 72, 74, 78, 79, 80, 89, 90, 93, 94,
96, 97, 105, 106, 115, 120, 130, 134, 138, 140 and 147.

The second judge's answers go in one Batch submission after the
primary judge's pass has closed. The Batches API orders its work as it
chooses, so the interleaving of the primary pass does not apply; the
batch's submission and end bound its window, recorded with every
judgment. Reported on the subset: inter-judge alpha, Spearman and mean
offset per dimension, and direction agreement for each of the grid's
paired differences (`METRICS.md`, "Agreement between the judges").

## The decision items (Subtask 20)

Definitions are in `METRICS.md` ("Decision probe").

**Decided** (by the user, 2026-11-20): in the grid a decision accuracy
is reported with its model's letter distribution beside it, so that a
letter bias does not hide in a result.

**Decided** (by the user, 2026-11-25; DEV_STATUS open decision 8,
option (c), both): the grid has one `no_memory` cell per model, and a
decision accuracy is also reported with the correct letters evened out
(items 1 and 2 below). The rest of how the rule is met is proposed
below, and fixed by Subtask 23 with the cell list.

**Why.** Two things let the letters move an accuracy:
- a model picks some letters more than others (a letter lean). Without
  memory Qwen picks B on 97 of 300 items (A 66, C 72, D 65; p = 0.03
  against uniform);
- an item's correct letter is fixed in the dataset, and the correct
  letters are not spread evenly: A 85, B 66, C 80, D 69 of 300 (p =
  0.36), and on `d2` A 48, B 29, C 46, D 27 of 150 (p = 0.021). The
  shuffle is fair (`BENCHMARK_V2.md`, Amendment 10); the unevenness is
  the draw of `pilot_v2`'s 30 users, who have A 22, B 8, C 22, D 8 (p
  = 0.0045), where the other 120 have A 63, B 58, C 58, D 61.

So a rule that picks one letter for every item, whatever the item
says, scores 0.22 (B) to 0.28 (A) on the 150 users, 0.18 to 0.32 on
`d2`, and 0.13 to 0.37 on `pilot_v2`; any fixed mix of letters scores
between. Two such rules can stand 0.06 apart on the 150 users (0.14 on
`d2`, 0.23 on `pilot_v2`).

Qwen's lean costs it under 0.01, and may cost nothing: letters picked
at its shares, whatever the item, would score 0.247 against these
correct letters (the sum over the letters of the share picked times
the share correct; 0.25 with even shares; 0.244 to 0.250 with the
picks resampled). Its 0.18 without memory is the options' doing
(`METRICS.md`, "The items without memory"). No other model's lean is
measured.

**What the report gives now.** Per cell: its decision accuracy and, in
the same report, its letters picked beside its items' correct letters,
for each item and pooled (the v2 analysis's "Picks by option kind and
letter"). Nothing per model, and nothing for a part of a cell's users.

**For Subtask 23.** Items 1 and 2 are decided (2026-11-25, above);
items 3 and 4 are proposed, not fixed here. The cell list, the rules
and the analyses are Subtask 23's to write:
1. Per model, a `no_memory` cell over the grid's users, where every
   pick is a guess: its accuracy (the model's accuracy without
   memory), its picks by option kind and its letters picked. Qwen's,
   over all 150 users: Cerebrum `results/decision_nomemory150_s20`.
2. Per cell, the accuracy for each correct letter on `d1` and on `d2`,
   and the mean of the eight: the evened-out accuracy. A rule that
   picks by the letter alone scores 0.25 on it whatever its lean, with
   or without memory (the shuffle places the correct option
   independently of the item), where each letter is the correct one on
   enough items: it is not defined on users 0 to 4, where no `d1` item
   has C and no `d2` item has D. In Qwen's `no_memory` cell: correct
   on A 7 of 85, B 19 of 66, C 14 of 80, D 14 of 69 over the two items
   (chi-square of right or wrong by correct letter, p = 0.012, a check
   added in reading); evened out 0.184 (`d1` 0.185, `d2` 0.182),
   against 0.180.
3. The letters beside an accuracy are those of the items it is
   computed over: an accuracy on a part of the users has correct
   letters of its own (`pilot_v2` above).
4. In a model's `no_memory` cell, the share of picks that are the
   shortest statement, beside its letters: the correct option is alone
   the shortest statement on 111 of 300 items, so the shortest
   throughout scores 0.38 (0.43 on `d2`), more than any one letter
   (`METRICS.md`, "The items without memory").

**Readings of the records so far**, proposed for Subtask 23's rules:
- the p of the letters picked tests a lean in a `no_memory` cell only.
  In a cell with memory the model picks the options whose values its
  block holds (the correct ones where memory works), and the shuffle
  set their letters: a 150-user cell that answered every `d2` item
  correctly would show p = 0.021 (0.004 on `pilot_v2`);
- no lean is tested on counts summed over a model's cells (the
  report's `pooled` row, the two items of one cell, stays): the cells
  ask the same items, so the sum repeats them;
- within a model, a lean makes no difference between two cells whose
  blocks are the same: the items, their letters and the model are the
  same on both sides (Qwen answered every such pair of the functional
  check alike). Where only one cell's block holds both the current and
  the stale value (as under native or `no_supersession`), a lean can
  act on that side: the earlier of the two options is the correct one
  on 0.51 of the 150 users' items (the later on 0.49) and on 0.62 of
  `pilot_v2`'s (0.38). The records show no such effect for Qwen: in the
  native and `no_supersession` cells of both backends, where a block
  held both, it took the earlier option 27 times and the later 27;
- a paired difference also depends on the model: an item one cell
  answers from its block and the other guesses adds 1 minus the
  guess's accuracy (0.18 for Qwen with an empty block; it moves with
  what else the block holds, below).
  So paired differences are read within a model, and two models' are
  not compared without their accuracies without memory;
- a model's accuracy without memory is a reference, not a lower bound,
  and a cell is read against it on the same users. Every error of the
  functional check's in-house cells with memory was of a stale, revoked
  or foreign value the block held (26 of 26), so a cell can fall below
  it. Where the block lacks the four values the picks are guesses, and a
  guess's worth moves with the rest of the block: native Mem0's 16 items
  whose block held none of the four values were right on 4, the same
  items with an empty block on 0. The lowest cell with memory stored,
  native Mem0 under `wrong_user`, scored 1 of 10: below the 150-user
  0.18, above its five users' own 0 of 10. 0.25 stays the registered
  chance level.

**Tooling Subtask 23 adds.** The driver already runs a model's
150-user `no_memory` cell when asked (AIOS `scripts/run_bench_v2.sh`:
`MODE=decision DATASET=users_v2 TRIALS=150 CONDITIONS=no_memory
PHASES=kinh MODELS=<model>`; it knows `qwen` and `gpt4o`). To add: a
row per model in the v2 analysis; the accuracy by correct letter and
the evened-out accuracy (a definition in `METRICS.md`, code in
`metrics.py`; not computed where a letter is never the correct one); a
paired comparison of decision items between two cells, over the users
scored in both, its unit (the user or the item) to fix: the analysis
pairs the five judge-free probe types only; the p of the letters
picked printed for `no_memory` cells only (it is the asymptotic
chi-square, and not valid in a row of 10 items); and, if the stress or
ablation report comes to print a decision accuracy (neither reads a
decision item now), its letters beside it.

Decided 2026-11-25: each model's `no_memory` cell over the grid's users
(DEV_STATUS open decision 8); none has run for the grid yet. Qwen's
answers without memory have repeated on every
run so far (users 0 to 4: the functional check's six `no_memory`
cells, in-house and Mem0, and the 150-user run), so its cell needs one
run; GPT-4o's answers vary from run to run, so its cell is one draw.
For both, the
letters and the accuracy are estimates over the items and carry their
intervals (Qwen: B 0.32 [0.27, 0.38]; accuracy 0.18 [0.14, 0.23]).
Open too: whether Amendment 10's readings of the no-memory check (the
0.45 line, a kind's interval, p < 0.05 on the letters picked) are
applied to each model's cell.
