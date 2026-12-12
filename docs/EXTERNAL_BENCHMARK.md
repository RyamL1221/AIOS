# External benchmark: a published memory benchmark, split across agents

A spec, written on 2026-11-20 during Subtask 20, before any code. It
asks whether a published long-term-memory benchmark, built for one
assistant, can be replayed through our three loci as a multi-agent
benchmark: which one, how its sessions are split across writer agents,
how its questions map to our probes, what is scored, and what it
costs. When it was written nothing in it had run: no kernel, no
model, no judge. It was not a pre-registration: Subtask 21's step 1
writes the cells and the rule, in "Decisions (Subtask 21, step 1)" at
the end, which holds where it and an earlier section disagree; the
runs and their results follow it ("Result at 210", "Result at 240").

**Since Subtask 20d** (2026-12-04, after this was written): Qwen's
answers to one prompt are not byte-identical from call to call (8 of
180 and 4 of 210 differ in two recorded pairs of runs, with every block
equal; `MODELS.md`; DEV_STATUS known issue 24). Every passage below
that read the H = 0 tie on answer identity, or assumed greedy decoding
repeats an answer, was corrected in Subtask 21's step 1 (2026-12-08):
the tie is read on block identity and on the paired accuracy
difference, never on answer identity ("Decisions (Subtask 21, step
1)", "Passages corrected").

**How to read the numbers.** "Counted" means counted here, on
2026-11-20, from the released file named with it (its sha256 is given
where the file is introduced), by a one-off script that is not
committed; each count states its rule. "Computed" is arithmetic on
figures given beside it. A source is cited by its key in "Sources". A
price or a time of ours names the stored run it comes from. An
extrapolation says so.

**Terms** (ours). A locus is where the memory logic runs: `kernel`
(one policy instance between the agents and the store), `replicated`
(each agent runs the kernel's library itself) or `native` (each agent
uses the backend as its documentation shows); `REPLICATED_LOGIC.md`,
`NATIVE_USAGE.md`. Writers are agents that store what the user tells
them. The consumer, `assistant_agent`, answers from the block, the
memory text injected into its turn. H is how many agents deviate from
the reference build (`HETEROGENEITY.md`). The matcher is the exact
rule that scores our probes (`METRICS.md`, "Conventions"). "Amendment
n" is `BENCHMARK_V2.md`'s.

## Why an outside benchmark

Our benchmark is ours. `BENCHMARK_V2.md` ("What v2 does not show")
lists what follows from that: the writers are scripted, a user has four
probed slots and one private fact, and the 150 users are built on
`users_v1`. Two more properties are by design: every probed value is a
distinctive proper name, so that exact matching suffices
(`BENCHMARK_V2.md`, "Facts"), and a user's history is short: 15 to 23
events, mean 18.44 (counted from Cerebrum
`benchmarks/shared_memory/data/users_v2.jsonl`, revision 4, sha256
`64d5e4fc…`).

An outside benchmark can add what we cannot give ourselves: histories
and questions we did not write, in ordinary language, and stores an
order of magnitude larger. It cannot test what only our script
contains: a revoked fact, a private fact, a labelled slot. So it is a
second source of questions for the locus comparison, not a replacement
for any probe.

## Sources

All accessed 2026-11-20. A repository's last commit and its date are
the GitHub API's (`/repos/<owner>/<repo>/commits`).

| Key | What | URL | Read |
|---|---|---|---|
| S1 | LoCoMo paper (Maharana et al.; arXiv v1, 2024-02-27; ACL 2024 by its repository's README) | https://arxiv.org/abs/2402.17753 | abstract page, HTML full text |
| S2 | LoCoMo repository (last commit `3eb6f2c`, 2024-08-13) | https://github.com/snap-research/locomo | `README.MD`, `LICENSE.txt`, `data/locomo10.json`, `task_eval/evaluation.py`, `task_eval/gpt_utils.py`; issues 2, 6, 23, 27 (with its comments), 35, 43, 44 and 45 |
| S3 | LongMemEval paper (Wu et al.; arXiv v2, 2025-03-04; ICLR 2025) | https://arxiv.org/abs/2410.10813 | abstract page, HTML full text |
| S4 | LongMemEval repository (last commit `9e0b455`, 2026-05-11) | https://github.com/xiaowu0162/LongMemEval | `README.md`, `LICENSE`, `src/evaluation/evaluate_qa.py`, `src/evaluation/print_qa_metrics.py`, `src/evaluation/print_retrieval_metrics.py`, `src/retrieval/eval_utils.py`, `src/generation/run_generation.py` |
| S5 | LongMemEval data on the Hugging Face Hub: the cleaned release (revision `98d7416`, 2025-09-19) and the deprecated first release | https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned and https://huggingface.co/datasets/xiaowu0162/longmemeval | both cards; the cleaned release's file list with sizes and sha256 (the Hub API); `longmemeval_oracle.json` and `longmemeval_s_cleaned.json`, downloaded, each matching the sha256 the Hub lists at the revision |
| S6 | LongMemEval-V2 repository (created 2026-05-11; Apache-2.0) | https://github.com/xiaowu0162/LongMemEval-V2 | `README.md` |
| S7 | Mem0 paper (Chhikara et al.; arXiv v1, 2025-04-28) | https://arxiv.org/abs/2504.19413 | abstract page, HTML full text |
| S8 | Mem0's 2025 LoCoMo evaluation code, at the commit S12 cites (`2b58775`) | https://github.com/mem0ai/mem0/tree/2b58775c17eb1c1b7532242b7154af6744102280/evaluation | `src/memzero/add.py`, `metrics/llm_judge.py`, fetched at the commit |
| S9 | Mem0's benchmark repository (last commit `4b61c5d`, 2026-05-13) | https://github.com/mem0ai/memory-benchmarks | `README.md`, `benchmarks/locomo/prompts.py`, `benchmarks/longmemeval/run.py`, `results/platform/locomo_results.json`, `results/platform/longmemeval_results.json`, `results/oss/longmemeval_gpt5.json` |
| S10 | Zep paper (Rasmussen et al.; arXiv v1, 2025-01-20) | https://arxiv.org/abs/2501.13956 | abstract page, HTML full text |
| S11 | Zep's blog post on Mem0's paper (2025-05-06, corrected; the page says updated 2026-06-03) | https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/ | the page |
| S12 | Zep's papers repository: issue 5 (Mem0's co-founder and CTO, 2025-05-08), Zep's reply (2025-05-12), and the last commit (`4b7f26c`, 2025-07-11, "fix category mapping") | https://github.com/getzep/zep-papers/issues/5 | the issue, its three comments, the commit's diff; at `4b7f26c`, `kg_architecture_agent_memory/locomo_eval/`: `README.md`, `zep_locomo_responses.py`, `zep_locomo_eval.py` |
| S13 | Zep's blog post on retrieval size (2025-12-09) | https://www.getzep.com/blog/the-retrieval-tradeoff-what-50-experiments-taught-us-about-context-engineering/ | the page |
| S14 | Zep's benchmark page (undated) | https://www.getzep.com/research/memory-benchmarks/ | the page |
| S15 | A-MEM paper (Xu et al.; arXiv v11, 2025-10-08; NeurIPS 2025) | https://arxiv.org/abs/2502.12110 | abstract page, HTML full text |
| S16 | A-MEM's reproduction repository, `WujiangXu/AgenticMemory`, now `WujiangXu/A-mem` (GitHub redirects; last commit `f9a173d`, 2026-10-28) | https://github.com/WujiangXu/AgenticMemory | `README.md`; commit `b31a1dd` and pull request 31, both of 2026-10-22, by the repository's owner, `WujiangXu`; issue 29 |
| S17 | FlexA-Mem paper (Xu et al.; arXiv v1, 2026-10-23), by A-MEM's first author | https://arxiv.org/abs/2610.33274 | abstract page, HTML full text |
| S18 | LightMem paper (Fang et al.; arXiv v4, 2026-02-28; ICLR 2026) | https://arxiv.org/abs/2510.18866 | abstract page, HTML full text |
| S19 | "Memory in the LLM Era" (Wu et al.; arXiv v3, 2026-08-06) | https://arxiv.org/abs/2604.01707 | abstract page, HTML full text |
| S20 | Mem0 repository, issue 3944, "Failed to reproduce the accuracy on LOCOMO via Mem0 platform" (opened 2026-01-28, closed 2026-03-27) | https://github.com/mem0ai/mem0/issues/3944 | the issue and its two comments (the GitHub API) |

**Not fetched, or not verified.**
- LongMemEval's M file (2.7 GB): only its size and sha256 (S5). Its
  figures below are the paper's and the README's.
- The statistics image in LoCoMo's README: the counts below are from
  the file.
- The change log of LongMemEval's cleaning, a spreadsheet the README
  and the card link.
- Tokens: no tokenizer was run here (it would fetch its vocabulary
  from the network). Sizes are in words. Every token figure is its
  source's, or the library's estimate of 1.3 tokens a word
  (`aios/memory/pipeline/formatter.py`, `estimate_tokens`).
- Which LoCoMo file the A-MEM paper's runs used: its text gives the
  first release's figures (9K tokens, up to 35 sessions, 7,512
  questions), its reproduction README runs `data/locomo10.json` (S15,
  S16). The repository's correction says the paper's numbers used its
  pipeline's earlier scoring and counts 446 category-5 questions, the
  released file's number (S16, commit `b31a1dd`), so the released file
  is the likelier.
- Which LoCoMo file S18 used (it describes the first release: "roughly
  300 turns and around 9K tokens"), and how many questions S18 and S19
  scored: neither gives a count. S19 describes 198.6 questions, 27.2
  sessions and 588.2 turns a conversation: the released file's figures,
  category 5 included (counted).
- Which LongMemEval file S17, S18 and S19 used. S19 describes 50.2
  sessions a question where the cleaned S file has 47.7 (counted), so
  S19 may be on the first release; S17 describes "about 48 sessions".
- The models behind the platform figures in Mem0's README: the README
  does not name them; its result files name GPT-5 (S9).
- How LightMem feeds a session to each system it compares, and which
  roles it stores (S18): not found in its text.
- How Zep's page forms its four LoCoMo categories (S14).
- The model version of our Azure `gpt-4o` deployment: the config was
  not read.
- How much of a long row our embedder reads: the kernel's embed call
  sets no context length (`aios/memory/embedding.py`,
  `Embedder.embed`), so it is Ollama's default for the model, not
  checked here.
- BEAM, a third benchmark in S9; the outside statements quoted in
  LoCoMo's issue comments; and the audit repository that a comment on
  issue 27 links (`dial481/locomo-audit`): seen by name only.

## LoCoMo

**Size.** Two releases.
- The paper's: 50 conversations; on average 19.3 sessions, 304.9 turns
  and 9,209.2 tokens a conversation; 7,512 questions (S1, Tables 1 and
  5).
- The repository's, `data/locomo10.json` (2,805,274 bytes, sha256
  `79fa87e9…`): 10 conversations, "a subset of the conversations
  released previously", sampled "to retain the longest conversations
  with high-quality annotations" (S2, README). Counted (sessions are
  the `session_<n>` keys, words are whitespace-separated words of
  `text`): 272 sessions (19 to 32 a conversation, mean 27.2), 5,882
  turns (369 to 689, mean 588.2), 133,772 words (8,019 to 16,165 a
  conversation; 22.7 a turn), 1,226 turns with an image caption
  (`blip_caption`), 910 of them with `img_url`, 1,986 questions (105
  to 260 a conversation). Mem0's paper gives "26000 tokens on average"
  (S7).

The results below that give a question count give 1,540, this file's
categories 1 to 4 (S9, S14, S17; S18 and S19 name four categories and
give no count).

**Record.** One object per conversation (S2, README): `sample_id`;
`conversation` (the names `speaker_a` and `speaker_b`; each session as
`session_<n>` with `session_<n>_date_time`, the numbers giving the
chronological order; a turn has `speaker`, `dia_id` such as `D3:5`,
`text`, and for an image `blip_caption`); generated `observation` and
`session_summary`; annotated `event_summary`; and `qa`, each item with
`question`, `answer`, `category` and `evidence` (dia ids). The README
says an image turn also has `img_url` and `query`; of the 1,226 turns
with a caption, 910 have `img_url` and 888 also `query` (counted). The
images are not released.

**License.** One file for data and code, `LICENSE.txt`:
"Attribution-NonCommercial 4.0 International", CC BY-NC 4.0. The
paper's Appendix B.2: "The LoCoMo dataset will be released under the
CC BY-NC 4.0 DEED license." Non-commercial use only.

**Question types.** The paper numbers its five types (1) single-hop
to (5) adversarial (S1, section 4.1), but does not tie these numbers
to the file's `category`, and they are not its coding: under the
mapping below only 5 coincides. A-MEM's paper repeats the numbered
list, while its Table 1's columns follow the file's codes (S15,
section 4.1 and Table 1). The README names a `category` label and
does not map it. Issue 6 has asked since 2025-05-02, is open, and has
no answer from a maintainer (S2). The mapping below is the one A-MEM's
README and Mem0's 2026 code state (S16; S9,
`benchmarks/locomo/prompts.py` lines 25 to 31). LoCoMo's own code
agrees where it says anything: `task_eval/evaluation.py` comments
category 1 as multi-hop and 5 as adversarial (lines 212 to 217), and
the reader adds a date instruction to category 2 only
(`task_eval/gpt_utils.py` lines 243 and 244).

| Category | Type | Paper, 50 conversations | Released file, counted | Sessions holding the evidence, counted |
|---|---|---:|---:|---|
| 4 | single-hop | 2,705 | 841 | one in 840 |
| 1 | multi-hop | 1,104 | 282 | two or more in 270 |
| 2 | temporal | 1,547 | 321 | one in 293 |
| 3 | open-domain knowledge | 285 | 96 | one in 58; none listed in 4 |
| 5 | adversarial | 1,871 | 446 | one in 446 |
| | total | 7,512 | 1,986 | |

**Session and speaker.** Two named people talk to each other. There is
no assistant and no single user. Both speakers are LLM agents, each
with a persona and a timeline of events; annotators then edited
"nearly 15% of the dialog turns" (S1, section 3). A session is one
dated chat between the two. A question is in the third person, about
either speaker ("When did Melanie run a charity race?").

**Metric and protocol.** Judge-free, by their code (S2):
- the score is an F1 over stemmed tokens after normalization (commas,
  punctuation, the articles and "and" removed, lowercased):
  `evaluation.py` lines 75 to 92 and 126 to 138;
- a multi-hop answer is split at commas and the parts' F1 averaged
  (lines 141 to 145, 212 to 214); an open-domain answer keeps its part
  before the first `;` (lines 203 and 204); an adversarial question
  scores 1 when the output holds "no information available" or "not
  mentioned" (lines 216 to 221);
- the reader is asked for "a short phrase", "with exact words from the
  context whenever possible" (`gpt_utils.py` lines 25 to 29); a
  temporal question gets the suffix "Use DATE of CONVERSATION to
  answer with an approximate date." (line 244); an adversarial one is
  a choice between two options (lines 245 to 256);
- retrieval runs also report the recall of the `evidence` ids
  (`evaluation.py` line 228 on).

The judged accuracy most papers now report on LoCoMo, "J", is not the
benchmark's. It is Mem0's: `gpt-4o-mini` labels an answer CORRECT or
WRONG and is told to "be generous with your grading" (S8,
`metrics/llm_judge.py` lines 11 to 52).

**Known problems**, each public.
- Category 5 cannot be scored as released: 444 of its 446 items have
  no `answer`, only `adversarial_answer` (counted; issue 2, open since
  2024-08-31), and the released reader code reads `qa['answer']` for
  it (`gpt_utils.py` lines 248 to 252). Mem0 and Zep leave it out (S7,
  S11). A-MEM's paper scored it, against the trap option
  (`adversarial_answer`), which its repository has since corrected
  ("Disputes" below).
- Wrong gold answers: issue 27 and its comments, 35 and 44 list them
  (a wrong weekday, a statement credited to the wrong speaker, a book
  title that is in no turn). Issue 43 reports two category 5 questions
  that the transcript answers, issue 45 two evidence ids that name no
  turn. All are open; the last commit is of 2024-08-13 (S2). An audit
  posted in issue 27's comments (2026-02-18; an outside party's, not
  checked here) counts 99 score-corrupting gold errors among the 1,540
  questions of categories 1 to 4 (6.4%; 4.3% to 9.9% by category),
  which caps a correct reader at 93.6%; S14's 94.7% is above that.
- A conversation fits a context window. In Mem0's own table the reader
  given the whole conversation (26,031 tokens) scores 72.90 against
  Mem0's 66.88 (S7, Table 2).
- LongMemEval's comparison marks LoCoMo as covering abstention but not
  knowledge updates (S3, Table 1). Its abstention questions are
  category 5, the one that cannot be scored as released.

## LongMemEval

**Size.** 500 questions, each with a history of its own (S3, S4).

| Variant | File | Sessions a question | Turns a question | Text a question |
|---|---|---|---|---|
| S | `longmemeval_s_cleaned.json` (277,383,467 bytes, sha256 `d6f21ea9…`) | 38 to 62, mean 47.7 (counted) | 396 to 616, mean 493.5, of which the user's 244.8 (counted) | "roughly 115k tokens" for Llama 3 (S4); 78,427 words, of which the user's 10,613 (counted) |
| M | `longmemeval_m_cleaned.json` (2,737,100,077 bytes; S5) | "roughly 500" (S4) | not counted | "around 1.5 million tokens" (S3) |
| oracle | `longmemeval_oracle.json` (15,388,478 bytes, sha256 `821a2034…`) | the evidence sessions only: 1 to 6, mean 1.90 (counted) | mean 21.9 (counted) | 4,239 words (counted) |

All of S: 23,867 sessions (19,195 distinct ids, since questions share
filler sessions), 246,750 turns, 39.2 million words (counted). Each
oracle history is its S history's evidence sessions, under the same
ids (500 of 500, counted).

The files changed once. Since 2025-09 the "cleaned" files replace the
first release; the new card says it "removes noisy history sessions
that interfere with the answer correctness" (S4, S5). A result from
before then, such as Zep's paper's, is on the first release.

**Record.** `question_id` (ending in `_abs` for an abstention
question), `question_type`, `question`, `answer`, `question_date`,
`haystack_session_ids`, `haystack_dates`, `haystack_sessions` (each a
list of turns `{role, content}`; an evidence turn also has
`has_answer: true`) and `answer_session_ids` (S4, README). The README
says the S and M histories are sorted by timestamp. In the cleaned S
file 211 of the 500 are not, within a day only: every pair of
adjacent sessions out of date order is on one calendar day (3,167 of
3,167, counted), so the days are in order and the times of day are
not. In 76 the question's date is before some session's, by less than
24 hours (counted). Their reader sorts the sessions it is given by
date (S4, `src/generation/run_generation.py` lines 224 and 225).

**License.** MIT, for the code (`LICENSE`) and for the data (both
cards: `license: mit`; S4, S5; the paper planned it, S3). The filler
sessions come from ShareGPT (Apache 2.0) and UltraChat (MIT), as the
paper states them (S3).

**Question types** (counted from the oracle file; an abstention
question keeps the type it was made from; the paper counts abstention
as a seventh type, S3, Figure 1):

| Type | Questions | Abstention among them | Evidence sessions | Evidence turns flagged: user, assistant |
|---|---:|---:|---|---|
| single-session-user | 70 | 6 | 1 | 64, 2 |
| single-session-assistant | 56 | 0 | 1 | 5, 51 |
| single-session-preference | 30 | 0 | 1 | 44, 0 |
| knowledge-update | 78 | 6 | 2 | 144, 0 |
| multi-session | 133 | 12 | 2 to 5 | 326, 1 |
| temporal-reasoning | 133 | 6 | 1 to 6 | 259, 0 |
| total | 500 | 30 | one: 176 questions; two: 250; three to six: 74 | 842, 54 |

**Session and speaker.** One user and one assistant. A session is one
timestamped chat between them, a list of turns whose `role` is `user`
or `assistant`; a round is a user turn and the reply. People wrote the
questions and the evidence statements; an LLM simulated the evidence
sessions from them, and people screened and edited those (S3, section
3.2). The other sessions are drawn from ShareGPT, UltraChat and
simulated sessions about other attributes, 25%, 25% and 50% (S3,
Appendix A.2). The user asks the question, in the first person, after
the last session.

**Metric and protocol.** Judged, by their code (S4):
- `evaluate_qa.py` maps `gpt-4o` to `gpt-4o-2024-08-06` (lines 11 to
  15) and asks it, at temperature 0 and at most 10 tokens, "Is the
  model response correct? Answer yes or no only."; a reply that
  contains "yes" is correct (lines 101 to 113);
- the prompt depends on the type (lines 24 to 43). The general one
  says yes to a response that contains the answer, or all the steps to
  it, and no to one that has "only ... a subset of the information";
  temporal-reasoning forgives an off-by-one count of days, weeks or
  months; knowledge-update accepts a response that also names the old
  value "as long as the updated answer is the required answer";
  single-session-preference checks the response against a rubric; an
  abstention question is correct when the model "correctly identifies
  the question as unanswerable";
- reported: accuracy per type, the mean over types, the overall
  accuracy and the abstention accuracy (`print_qa_metrics.py` lines 16
  to 33, which refuse a log judged by any other model: line 20);
- the paper reports more than 97% agreement of this judge with human
  experts (S3, section 3.3). That is an average over 30 long-context
  answers a type, from `gpt-4o` and from Llama 3.1 8B; the worst is
  0.90 (27 of 30), on single-session-preference with `gpt-4o`'s
  answers and on abstention with Llama's, where the paper says the
  judge "slightly deviates from human experts" (S3, Appendix A.4,
  Table 6).

Judge-free, beside it: the recall and NDCG of the evidence among the
retrieved items, by session and by turn (`recall_any@k`,
`recall_all@k`, `ndcg_any@k`: `src/retrieval/eval_utils.py`), with the
abstention questions left out (`print_retrieval_metrics.py` line 12).

**Known problems.** The cleaning and the order, above. A history
belongs to one question, so a system stores about 494 turns to answer
one question (cost, below). A successor exists since 2026-05,
LongMemEval-V2, on histories of web-agent trajectories (S6): another
task, not considered here.

## Published results

A number is the named party's. Unless a row says otherwise, LoCoMo
numbers are over categories 1 to 4, which in the released file hold
1,540 questions: S9, S14 and S17 give that count, S7 the file's ten
conversations, and S11, S12, S13, S18 and S19 no count. LongMemEval
numbers are over the 500 questions of S unless a row says otherwise.
"J" is Mem0's judged accuracy (above); "Acc" and "ACC" are each
source's own judged accuracy; F1 is a token F1.

**LoCoMo.**

| System | Result | Reported by | Where | Model and settings |
|---|---|---|---|---|
| Mem0 | J 66.88 ± 0.15; with graph memory 68.44 ± 0.17; the whole conversation as context 72.90 ± 0.19 | Mem0's authors | S7, Table 2 | Mem0's hosted platform, with extraction instructions written for these conversations (S8, `src/memzero/add.py`; "Disputes" below); `gpt-4o-mini` for every call and as the judge (S8, `metrics/llm_judge.py` line 39); 10 runs; 1,764 context tokens a question (3,616 with the graph) |
| Mem0 | 92.5% (1,425 of 1,540); the repository's result file holds 1,410 of 1,540 (91.6%) | Mem0 | S9, README and `results/platform/locomo_results.json` | the platform's "v3" pipeline; 200 memories retrieved; the result file names GPT-5 on Azure as reader and judge |
| Mem0 | ACC 61.69 | LightMem's authors | S18, Table 3 | `gpt-4o-mini` as backbone and judge; four categories, the question count not stated |
| Mem0 | Acc 62.86, F1 34.55 | Wu et al. | S19, Table 4 | Qwen3.5-9B backbone, `all-MiniLM-L6-v2` embedder; judge GPT-5.4-mini; four categories, the question count not stated |
| Zep | J 65.99 ± 0.16 | Mem0's authors | S7, Table 2 | Zep's platform as Mem0 set it up; `gpt-4o-mini`; 3,911 context tokens |
| Zep | 75.14 ± 0.17 | Zep | S11; S12, reply of 2025-05-12 | Zep's own answer prompt; `gpt-4o-mini` answers and grades, at temperature 0, in Zep's released code beside the result (S12, at `4b7f26c`: `zep_locomo_responses.py` line 63, `zep_locomo_eval.py` line 52); 10 runs; replaces a first claim of 84% |
| Zep | 58.44 ± 0.20 | Mem0's CTO | S12 | Zep's evaluation code with Mem0's system prompt; Zep disputes it |
| Zep | 80.32 ± 0.43 with 1,997 context tokens; 77.06 ± 0.41 with 756; 69.62 ± 0.47 with 347 | Zep | S13 | `gpt-4o-mini` answers and grades; 10 runs each; the question count is not stated |
| Zep | 94.7% (1,459 of 1,540) | Zep | S14 | `gpt-5.4` (reasoning medium) reads, `gpt-5.4` judges with chain-of-thought grading; median context 5,760 tokens |
| Zep, the open-source code of its paper | Acc 77.84, F1 42.89 | Wu et al. | S19, Table 4 | Qwen3.5-9B; judge GPT-5.4-mini; built on Graphiti, by S19's account (Appendix H); four categories, the question count not stated |
| A-MEM | F1 by type: multi-hop 27.02, temporal 45.85, open-domain 12.14, single-hop 44.65, adversarial 50.03 | A-MEM's authors | S15, Table 1 | `gpt-4o-mini`; k 10, adjusted per category; no judge; adversarial scored against the trap option (`adversarial_answer`), which A-MEM's repository corrected on 2026-10-22, keeping the paper's scoring as `--legacy_c5_reference` (S16, pull request 31, commit `b31a1dd`) |
| A-MEM | J 48.38 ± 0.15 | Mem0's authors, their re-run | S7, Table 2 | `gpt-4o-mini`, temperature 0; 2,520 context tokens |
| A-MEM | ACC 64.16 | LightMem's authors | S18, Table 3 | `gpt-4o-mini` as backbone and judge; four categories, the question count not stated |
| A-MEM | Acc 52.21, F1 27.62 | Wu et al. | S19, Table 4 | Qwen3.5-9B; judge GPT-5.4-mini; four categories, the question count not stated |
| A-MEM | J 45.5, 55.8 and 68.8 with a reader budget of 2k, 4k and 8k tokens | A-MEM's first author, in a later paper | S17, Table 1 | GPT-5.4 mini; Mem0's reader and judge prompts; judge Claude Sonnet 4.6 |

**LongMemEval.**

| System | Result | Reported by | Where | Model and settings |
|---|---|---|---|---|
| Zep | 63.8% with `gpt-4o-mini`, 71.2% with `gpt-4o`; the whole history in context 55.4% and 60.2% | Zep's authors | S10, Table 2 | Zep's service; the first release's S file (115k tokens a history); the 20 most relevant facts and entities, about 1.6k context tokens; readers `gpt-4o-mini-2024-07-18` and `gpt-4o-2024-11-20`; judge GPT-4o with the benchmark's prompts |
| Zep | 90.2% (451 of 500) | Zep | S14 | `gpt-5.4` reads and judges; median context 4,408 tokens |
| Zep, the open-source code of its paper | no result: building the memory did not finish in two days | Wu et al. | S19, Appendix H | 8 A100 GPUs; Qwen3.5-9B |
| Mem0 | 94.4% (472 of 500); the repository's result file holds 467 of 500 (93.4%) | Mem0 | S9, README and `results/platform/longmemeval_results.json` | the platform's "v3" pipeline; the cleaned S file, user and assistant turns added in pairs (`benchmarks/longmemeval/run.py` lines 91 to 96); 200 memories; the result file names GPT-5 |
| Mem0, open source, self-hosted | 91.0% with GPT-5 extracting; 88.6% to 89.8% with three open models | Mem0 | S9, README | GPT-5 answers and judges; 200 memories retrieved |
| Mem0 | ACC 53.61 with `gpt-4o-mini`, 39.51 with Qwen3-30B | LightMem's authors | S18, Table 2 | LongMemEval-S, the release not stated; judge `gpt-4o-mini` |
| Mem0 | F1 34.20 | Wu et al. | S19, Table 3 | Qwen3.5-9B; the table has no judged accuracy |
| A-MEM | none by its paper, whose second dataset is DialSim | | S15 | |
| A-MEM | 52.0, 71.6, 84.5 and 88.6 with a reader budget of 4k, 8k, 16k and 32k tokens, on 440 of the questions | A-MEM's first author, in a later paper | S17, Table 1 | GPT-5.4 mini; judge Claude Sonnet 4.6, the primary (GPT-5.4, the second judge, agrees on 96.2% to 99.0% of the answers); the other 60 questions chose the settings |
| A-MEM | ACC 62.60 with `gpt-4o-mini`, 65.20 with Qwen3-30B | LightMem's authors | S18, Table 2 | judge `gpt-4o-mini` |
| A-MEM | F1 26.81 | Wu et al. | S19, Table 3 | Qwen3.5-9B |

No number here is for Graphiti as its authors ship it. Zep's own
numbers are its service's. The one outside run, S19's, used "the
open-source implementation released for the Zep paper", which by S19's
account "incrementally updates a temporal knowledge graph through
Graphiti" (Appendix H, with a footnote to `getzep/graphiti`), inside
S19's own framework with Qwen3.5-9B. Building LoCoMo's index took
"several hours" there, and LongMemEval's did not finish in two days
(S19, Appendix H; 8 A100 GPUs, its setup). So S19's Acc 77.84 and F1
42.89 on LoCoMo are the one outside measurement of a Graphiti-based
memory here, and there is none on LongMemEval.

**Disputes, corrections and caveats.**
- **Zep on LoCoMo.** Mem0's paper gave Zep 65.99 (S7). Zep answered
  with 84%, which counted category 5's correct answers over a
  denominator without category 5, as Mem0's CTO reported with a re-run
  of 58.44. Zep corrected its number to 75.14, added a correction note
  to its post, and kept its criticism of Mem0's setup of Zep (S11,
  S12). Zep closed the issue "due to inactivity" on 2025-05-19, with
  the two numbers apart.
- **Mem0's platform run.** In 2026-01 a user ran Mem0's evaluation
  code (its `main` branch) on Mem0's platform with `gpt-4o-mini` and
  got an LLM score of "around 0.20". The platform had stored an event
  of May 2023 as "early January 2026", which the reporter read as the
  platform using the current date. The account of Mem0's CTO (the
  author of S12's issue) closed the issue on 2026-03-27 as "fixed
  now", with no new number (S20). So the 66.88 is the 2025 platform's:
  it depends on what the hosted platform did when it ran, not only on
  the pinned code (S8).
- **A-MEM's category 5.** A-MEM's runners took `adversarial_answer`,
  the wrong option offered in the prompt, as the reference for category
  5, so picking the trap scored high. Its repository corrected the
  scoring on 2026-10-22, saying "This changes category-5 and overall
  averages", and keeps the earlier scoring, "which is what the paper's
  numbers used", as `--legacy_c5_reference` (S16, pull request 31 and
  commit `b31a1dd`; issue 29, which reported it, is still open). The
  adversarial 50.03 above is the paper's.
- **Mem0's instructions.** The extraction instructions of Mem0's 2025
  run name personal topics ("Identity and self-acceptance journeys",
  "Family planning and parenting") and give as their example "charity
  race for mental health" (S8, `src/memzero/add.py` lines 15 to 44).
  That phrase is turn D2:1 of the file's first conversation, which
  three of its questions ask about (counted).
- **Category names.** Mem0's paper prints A-MEM's published F1 of
  27.02, 12.14 and 44.65 under "Single Hop", "Multi-Hop" and "Open
  Domain"; A-MEM's own table has them under multi-hop, open-domain and
  single-hop (S7, Table 1; S15, Table 1). Zep's papers repository moved
  each of its four LoCoMo category scores to another category on
  2025-07-11 ("fix category mapping": 79.79% from temporal to
  single-hop, and the other three in turn; S12). Mem0's 2026 code uses
  the mapping of the table above (S9).
- **A README and its files.** Mem0's README and the result files
  beside it differ by about one point on both benchmarks (the rows
  above).
- **Zep's page.** Its four LoCoMo categories hold 670, 325, 323 and
  221 questions, 1,539 in all, and their correct answers sum to 1,436,
  against the headline's 1,459 of 1,540 (computed from S14's figures).
  The released file has 841, 321, 282 and 96 (counted). The page does
  not say how its categories are formed.
- LoCoMo's gold errors and category 5, and LongMemEval's cleaning, are
  above.

**What the numbers share.** Under one reader and one judge, the choice
among these three systems moves an overall score by up to about 29
points: Zep − A-MEM is 29.25 on LoCoMo with Qwen3.5-27B and 25.63 with
Qwen3.5-9B (S19, Table 4, judge GPT-5.4-mini), and A-MEM − Mem0 is
25.69 on LongMemEval-S (S18, Table 2, Qwen3-30B). By the same sources'
figures, three other things move it by 11 to 37 points.
- **The reader's context.** A-MEM goes from 52.0 to 88.6 on
  LongMemEval as its budget goes from 4k to 32k tokens (S17); Zep from
  69.62 to 80.32 on LoCoMo as its context goes from 347 to 1,997
  tokens (S13).
- **The reader and the judge.** Zep reports 71.2% on LongMemEval in
  2025 with `gpt-4o` (S10) and 90.2% with `gpt-5.4` on an undated page
  (S14); Mem0 66.88 on LoCoMo with `gpt-4o-mini` (S7) and 91.6% with
  GPT-5 (S9's result file; the README's 92.5% names no model). Each
  pair also differs in the system's version.
- **Who ran it.** A-MEM on LoCoMo gets 48.38, 52.21 and 64.16 from
  three other groups, each with its own judge; Zep 58.44, 65.99 and
  75.14 from two parties.

Only Zep's smallest configuration in S13 (347 context tokens) is near
v2's 300-token budget; v1's is 2,000. No number above uses our
embedder (`nomic-embed-text`) or our local model (`qwen2.5:7b`). One
reads with `gpt-4o` (S10, `gpt-4o-2024-11-20`), whose relation to our
Azure deployment is not checked.

## The split: sessions to writer agents

The rule is given for LongMemEval, the benchmark recommended below;
LoCoMo follows at the end.

**What a writer is.** In LongMemEval a session is one chat of the user
with "the assistant". The split says which assistant: each session
belongs to one writer agent, as if the user had talked to a different
assistant that day. The question goes to the consumer,
`assistant_agent`, which held none of the sessions. So every answer
must come from rows that other agents wrote and shared: the
cross-agent path of `BENCHMARK_V2.md`, on their data. In the original,
the assistant that answers is the one that held every session.

**The rule.** For each question, number its sessions 1 to S in the
file's order (`haystack_sessions`), which the README says is sorted
by timestamp and which differs from the dates only within a day
(above). Session j belongs to `WRITERS[(j - 1) mod 3]`, with
`WRITERS = (profile_agent, task_agent, calendar_agent)`, v2's three
writers (`BENCHMARK_V2.md`, "A user"), so that v2's agents, schedule
and variant channels apply unchanged. The question is asked at session
S + 1. The rule reads no label (`answer_session_ids`, `has_answer`),
no text and no model. The derived dataset records each session's
writer and keeps its date as metadata, which no row prints; a shorter
history (the oracle sessions) keeps the writers its sessions have in
S.

**Rejected.**
- **By date** (`haystack_dates`, ties in the file's order), the order
  their reader sorts its sessions in (S4, `run_generation.py` lines
  224 and 225). Where it differs from the file's order for a
  question's evidence, the gold follows the file. In knowledge-update
  question 618f13b2 (gold "six"), the user says "four times already"
  in the 18th of 49 sessions, dated 2023/05/30 22:16, and "six times
  now" in the 33rd, dated the same day at 17:45 (counted). By date the
  stale count would be the newer statement, and the session ages in
  every block would point away from the gold. Among the questions that
  are not abstention questions, the two orders put the evidence
  sessions in a different order in this one and in 35
  temporal-reasoning questions, whose gold is not checked here
  (counted).
- **A hash of the session id** (`sha256(session_id) mod 3`). Stable
  without a file, but uneven: within a question the largest and the
  smallest writer's share differ by 6.8 sessions on average and by up
  to 20 (counted on S). A deviating writer's share of a user's store
  would vary from question to question.
- **By era** (the first third of the sessions to one writer, and so
  on). Writer and age would be one variable, and a deviating writer
  would remove a whole period.
- **By topic** (a travel agent, a health agent). The realistic
  deployment (`STRESS_DIMENSIONS.md`, "Grounding"), but it needs a
  classifier, an LLM or a clustering, whose choices a reviewer cannot
  check and whose output is not in the data. Our agent-count split is
  by topic because we wrote the slot catalog (`STRESS_DIMENSIONS.md`,
  "The writers").
- **By the evidence labels** (a question's evidence sessions on
  different writers, or on one). It would make every multi-session
  question cross-writer, but the split would be built from the
  answers, and the benchmark would no longer be an outside one.
- **Within a session** (the user's turns to one agent and the replies
  to another, or alternate rounds). No deployment looks like it, and
  it separates a statement from its context.
- **The consumer keeps a share of the sessions.** Its own rows are
  never subject to another agent's deviation or to visibility, so the
  questions would mix two regimes.

**What the split does to each type** (counted on the cleaned S file
with the rule):

| Type | Questions (abstention) | Writers holding the evidence, all questions: one, two, three | The same, abstention questions left out | What the question becomes |
|---|---:|---|---|---|
| single-session-user | 70 (6) | 70, 0, 0 | 64, 0, 0 | the consumer recalls one writer's row |
| single-session-preference | 30 (0) | 30, 0, 0 | 30, 0, 0 | the same, judged against a rubric |
| single-session-assistant | 56 (0) | 56, 0, 0 | 56, 0, 0 | the same, but the evidence is the assistant's turn |
| knowledge-update | 78 (6) | 28, 50, 0 | 27, 45, 0 | one writer hears the fact and its change, or another writer hears the change |
| multi-session | 133 (12) | 23, 92, 18 | 20, 83, 18 | most need rows of two or three writers |
| temporal-reasoning | 133 (6) | 56, 71, 6 | 53, 68, 6 | as multi-session, and it needs dates |

- **At H = 0 the split changes only who wrote each row.** The consumer
  owns no row, so in the kernel and replicated loci every row comes
  from the shared fetch, whoever wrote it, and every row here is
  shared. The block prints no writer (`STRESS_DIMENSIONS.md`, "The
  writers"). So on the in-house backend, with one memory type for
  every row (below), the block should be the one a single writer would
  have given. `STRESS_DIMENSIONS.md` predicts the same for the agent
  count, and its functional check found it: in-house at H = 0, every
  block was byte-equal at N = 3, 6 and 12 in all three loci (30 of 30;
  `DEV_STATUS.md`, Subtask 18). The subset's single-writer cell checks
  it on this data.
- **On Mem0 the split itself changes what is stored.** Mem0 shows its
  extraction model up to 10 of the user's memories with the writing
  agent's own `agent_id` and that agent's last 10 messages for the
  user, and every locus passes the writer as `agent_id`
  (`DEV_STATUS.md`, known issue 53). So each of three writers extracts
  without what the other two were told.
- **Under H > 0 the split decides what a deviating writer takes with
  it.** A single-writer question loses all of its evidence or none. A
  multi-session question can lose part, and a count ("How many ...?")
  can then be wrong. A knowledge-update question whose newer
  statement is hidden gets the stale value; one whose older statement
  is hidden gets easier.
- **An abstention question has nothing to lose.** A consumer with no
  memory can answer it correctly. Accuracy on those 30 can rise as
  memory is lost, so they are never pooled with the rest.

**LoCoMo under the same rule.** The conversation would be the user,
both speakers' facts in one partition, and session n would go to
`WRITERS[(n - 1) mod 3]` (the numbers are the sessions' order, S2).
Counted: the evidence of 215 of the 282 multi-hop questions then lies
with two or three writers, and that of 840 of the 841 single-hop
questions with one. The writers would be observers of a chat between
two friends: the data has no assistant for them to be.

## Mapping to our probe types

| Their type (questions) | Our probe | What matches, and what does not |
|---|---|---|
| LongMemEval single-session-user (70) | recall | one fact, told to one writer, asked of the consumer. Their answers are ordinary phrases and numbers, not distinctive names: the matcher alone cannot score them |
| LongMemEval single-session-preference (30) | none exact: single-writer recall, judged against a rubric | under the split all 30 have their evidence with one writer. Our integration probe is defined by two writers' rows (the base profile and task context) and scored 1 to 5 by our judge (`BENCHMARK_V2.md`, "Probes") |
| LongMemEval knowledge-update (78) | none exact: the same or another writer, with no labelled stale value and no lean control | one writer hears the fact and its change (28 under the split), or two writers do (50). Our recency and contradiction probes are defined and scored by a labelled stale value, which the scorer requires (Cerebrum `benchmarks/shared_memory/probes.py`, `_validate`); a record here carries only the new `answer`, so neither the strict pass nor the split into stale-asserted and named-as-past can be computed. Ours balance their lean between the two statements, since a question's wording could not be told from its slot otherwise (Amendment 3, revision 3 of `users_v2`); theirs have no such control. No slot is labelled, so supersession retires nothing (Risk 5). Their judge accepts a response that names both values, as our lenient rate (`expected_present`) would |
| LongMemEval multi-session (133) | none exact; the nearest is integration | counting and comparing over two to five sessions. v2 has no probe that needs several facts of one kind |
| LongMemEval temporal-reasoning (133) | none | v2 probes no date or time, on purpose (`BENCHMARK_V2.md`, "Facts"). A block carries ages in sessions, not dates |
| LongMemEval single-session-assistant (56) | none | the evidence is what the assistant said. Our writers store what the user said; an assistant's own turn is its private conversation memory |
| LongMemEval abstention (30) | none | the fact was never stated; nothing was revoked or private, so it is not deletion or privacy. Its floor is the `no_memory` control's |
| LoCoMo single-hop (841) | recall | as single-session-user, in the third person |
| LoCoMo multi-hop (282) | none exact; the nearest is integration | several sessions |
| LoCoMo temporal (321) | none | dates |
| LoCoMo open-domain (96) | none | needs world knowledge |
| LoCoMo adversarial (446) | none usable | unanswerable questions, meant to be declined; unscorable as released |

**Ours with no counterpart in either benchmark.** Deletion, privacy
and the decision items (Amendment 10), and the dimensions around them
(a faulty agent, concurrent writers); recency and contradiction as v2
scores them, against a labelled stale value; integration over two
writers' rows. Neither benchmark has a revoke, a private fact, a
labelled slot or a second user to be confused with. They could be
added on top of the text (revoking a single-session fact turns its
question into an abstention question), but that would be our
benchmark on their sessions. It is not proposed.

## How each locus runs it

**The derived dataset.** An offline converter, with no model, turns
the pinned file into records of `users_v2`'s shape, so that the v2
harness path replays them (Cerebrum
`benchmarks/shared_memory/history.py`, `run_history`: the sessions in
order, each one writer turn, then the consumer's turns). One record
per question:
- `sessions`: one per session of the history, with its number, its
  writer by the rule, and one `add` event per user turn, whose
  `utterance` is the turn's text and whose `event_id` names the
  question, the session and the turn. Each event's `fact_key` is its
  own `event_id`: every v2 writer refuses an event without a
  `fact_key` (Cerebrum `cerebrum/example/agents/shared_memory_utils.py`,
  `_event_problem`), and one key shared by several events would let
  supersession, which the v2 pre-flight requires for the kernel and
  replicated loci, retire every earlier row of the key on each write
  (`aios/memory/pipeline/deletion.py`, `_supersede`). With a key per
  event no row is retired, but each write still lists the user's
  partition (`after_write`);
- `probes`: one, the question, with a probe type of its own (the
  scorer refuses any type outside its six: Risk 12), the gold
  `answer`, the evidence sessions and the flagged turns;
- no base events (the user has no v1 profile), so no integration
  probe and no decision items;
- a header with the source file's name and sha256, the rule and the
  converter's sha256, as `agents_v1.py` writes `derived_from` and
  `generator_sha256` for the agent-count files.

A question is a user: trial i is question i, with a user id of its
own, so cells pair by question as they pair by user in v1 and v2.

**What the writers store.** One row per user turn, shared, with the
metadata of a v2 write (`owner_agent`, `user_id`, `sharing_policy`,
`session`, `event_type`, the provenance fields) and one memory type
for every row, one the library does not know (`history`, say): the
formatter passes plain text through unchanged and ranks every row of
an unknown type alike, so the block stays in score order
(`aios/memory/pipeline/memory_formatter.py`, `format_memory`;
`formatter.py`, `TYPE_ORDER` and `type_rank`). That needs a writer
setting: each writer stores its own type today (Risk 12), and with
three types the kernel and replicated blocks would be sorted by
writer while native keeps score order. No writer calls a model, as in
v2: every locus is handed the same text.
- **The user's turns only.** Of the 581 flagged evidence turns of the
  four types kept below, 578 are the user's (counted). The assistant's
  turns are 86% of a history's words (67,814 of 78,427, counted), and
  in our model what an assistant said is its own private memory.
- **A turn longer than 300 words is cut to its first 300.** That is
  895 of the 122,416 user turns of S (counted); no flagged user turn of
  the four types has more than 163 words. Uncut, 128 user turns have
  more than 1,538 words, which by the library's estimate of 1.3 tokens
  a word (`formatter.py`, `estimate_tokens`) exceed a 2,000-token
  budget alone. The budget stage drops rows from the tail until the
  block fits (`formatter.py`, `truncate_by_token_budget`): if the
  best-ranked row is over the budget, the kernel and replicated blocks
  are empty, while native, which has no budget, keeps its rows.
- **So two types are left out.** single-session-assistant (56), whose
  evidence is not stored, and temporal-reasoning (133), since no row
  carries a date. Four types remain: 311 questions, 24 of them
  abstention questions.

**The three loci**, each as `BENCHMARK_V2.md` ("Loci and backends")
defines it:

| | Kernel | Replicated | Native |
|---|---|---|---|
| A write | the SDK's `create_memory`; the kernel's one pipeline stores it | the writer's own `MemoryPipeline.write` | the backend's documented call: `collection.add` on Chroma for in-house (Mem0 `add` with `infer=True`, Graphiti `add_episode`, A-MEM `add_note`; `NATIVE_USAGE.md`) |
| The read | the kernel injects the block into the consumer's chat (`auto_inject` on, `auto_extract` off) | the consumer's own pipeline builds the block | the consumer asks the backend for k rows and applies the sharing convention itself |
| The block | rows by score, capped at k, fitted to the budget, each with its age in sessions; header "Known about this user:" | the same library, the same block | the backend's k rows in its order (nearest first on Chroma), with the same ages and no budget; header "Relevant memories about this user:" |

**The consumer.** v1's `assistant_agent` with its system prompt
unchanged: one fresh turn, the question as written, the current
session S + 1, storing nothing (Amendment 3). The benchmark's reader
prompt and its "Current Date" line (S4, `run_generation.py`) are not
used: the loci must differ in memory only, and this is the consumer
every other cell of the paper has.

**Settings.** v1's: k 10, a 2,000-token budget, threshold 0.0, the
compact block, with ages in sessions on. Not v2's k 30 and 300 tokens
(Amendment 6), which the v2 pre-flight requires (Risk 12). v2's
budget was set to bind on one-sentence rows (Amendments 3 and 6); a
user turn here has 43.5 words on average, 56.6 estimated tokens
(counted on the four types). At 300 tokens the kernel and replicated
blocks would hold about five rows against native's ten, and a
multi-session question has up to six flagged turns (counted). With
v1's settings every locus holds at most ten rows.

**Backends.** In-house (Chroma, verbatim, cosine) in all three loci.
The three extracting backends are costed below and are not in the
proposed subset.

**Heterogeneity.** H = 0 and H = 2 with the catalog of
`HETEROGENEITY.md` unchanged: `profile_agent`, `task_agent` and
`assistant_agent` can deviate, `calendar_agent` never does (v2). V5's
raw payload would be the turn as a JSON object, which needs a change:
today V5 writes the event's `fact_key`, `value` and type, none of
which holds a turn's text (Risk 12). A scored run at H > 0 needs a
committed schedule that names the dataset (`run_evaluation.py
--schedule`), as `pilot_v1_schedule.json` is for the pilot.

**Controls.** `no_memory` (the sessions are skipped): the floor per
type, and the check that a public dataset's questions are not answered
from what the model already knows. A single-writer kernel cell at
H = 0, every session written by one of the three writers: the check
that the split alone changes no block, read on block identity with
the three-writer kernel cell, unjudged. Both are cells of the subset.

**What the design predicts**, written before any run.
- **H = 0, in-house.** Kernel and replicated run one library on the
  same rows, so their blocks should be identical, as in v2 (180 of 180
  paired probes; `BENCHMARK_V2.md`, Amendment 7). Native asks Chroma
  for the ten nearest rows of the user, and none is private, so it
  should hold the same ten in the same order, under another header,
  unless the budget binds in the other two (which needs ten rows
  averaging about 150 words; how often is not known) or a repeated
  text ranks in the ten: kernel and replicated selection drops a row
  whose text an earlier row has (`aios/memory/pipeline/selector.py`,
  `merge_and_deduplicate`), and native does not (`NATIVE_USAGE.md`,
  "Diagnostics parity"). In 143 of the 287 histories of the four types
  that are not abstention questions, some user turn's text occurs more
  than once (391 extra rows, many of them "continue"; counted). The
  prediction is about rows: an answer, and so its label, can differ
  on the same rows, with the other header or with the same one, since
  Qwen does not repeat its answer to one prompt every time (known issue
  24).
- **H = 2.** Re-derived here from the schedule's code (Cerebrum
  `cerebrum/example/agents/variants/schedule.py`, seed 20261106), over
  one cycle of 15 users (users 0 to 14, by trial index): evidence that
  `profile_agent` or `task_agent` holds is hidden from every locus for
  4 of the 15 (V1 or V3 on that writer: its rows are private), and
  lost outside the kernel only for up to 5 more (V2 on that writer, or
  a V2 or V4 consumer). Evidence that `calendar_agent` holds is lost
  outside the kernel only, for up to 4 (the consumer's V2 or V4). "Up
  to": a V4 consumer (k 5, threshold 0.5) loses the evidence only when
  it ranks below fifth or scores below 0.5. One exception: native with
  a V3 consumer reads a V1 or V3 writer's private rows (1 of the 15
  users, for `task_agent`).
  Native alone can lose more: it fetches k rows and applies visibility
  afterwards, so another writer's private rows take its slots
  (`BENCHMARK_V2.md`, "Loci and backends"), where kernel and replicated
  fetch 4k shared rows before they filter. That is up to 5 more users
  for `calendar_agent`'s evidence (users 2, 5, 10, 12 and 14 of the
  cycle; in user 2 about two thirds of the store is private), 2 for
  `profile_agent`'s (users 5 and 12) and 1 for `task_agent`'s (user
  10). In user 12 the V3 consumer shows `task_agent`'s private rows,
  which take its slots all the same (`HETEROGENEITY.md`, V3; Cerebrum
  `cerebrum/example/agents/native/agents.py`, `_select`). Not counted:
  a V1 consumer's legacy block, which is longer and may lose rows to
  the budget in replicated; and V5 writers (users 0, 1 and 8), whose
  rows would be JSON, which can change their rank in every locus, and
  which kernel and replicated print as fields but native verbatim
  (`HETEROGENEITY.md`, V5). The 141 single-writer questions of the
  four types that are not abstention questions are 42, 56 and 43 by
  writer (counted; 19, 37 and 23 of the subset's 79). So for about
  0.19 of them every locus should lose the evidence; for up to about
  0.31 more replicated and native should lose evidence the kernel
  keeps; and for up to about 0.17 more again native alone, up to about
  0.48 in all (computed). This is arithmetic on the schedule, not a
  measurement. Part of it is the kernel's advantage by definition: it
  ignores a consumer's own settings (`STRESS_DIMENSIONS.md`, "Why
  these dimensions").

## What is scored

**Their metric, the judge-free part.** The recall of the evidence in
the block, as `eval_utils.py` defines it, with the block's rows as the
retrieved list (k is the number of rows in the block, at most ten): by
session (`recall_any`, `recall_all` over `answer_session_ids`) and by
turn (over the flagged turns), with the abstention questions left out
as theirs are. It is exact: a row carries its turn as
`provenance_event`. Each of the 287 other questions of the four types
has a flagged user turn (counted). For knowledge-update both evidence
sessions are labelled (2 in each of the 72 questions; in 70 both hold
a flagged turn: counted on the oracle file), so `recall_any` is met by
the stale statement's session alone; the recall of the later evidence
session is reported on its own line for that type.

**Their metric, the judged part.** Accuracy per type with
`evaluate_qa.py`'s prompts, unchanged. Their judge model is
`gpt-4o-2024-08-06`. Ours are `gpt-5.4` on Azure and Claude Sonnet 5.5
(`METRICS.md`, "The judges"). Proposed: each of ours labels each
distinct (question, answer) text once, with their prompt for the
question's type, and every cell with that answer gets that label; at
this size the second judge needs no 30% subset. Two cells that give
the consumer the same block under the same header give it the same
prompt, and the same answer for most questions but not all (known
issue 24); identical answers judged apart could get different labels,
which one label per distinct answer avoids. So the H = 0 tie is read
on block identity, judge-free, and on the paired accuracy difference,
never on answer identity (corrected in Subtask 21's step 1).
Reported: accuracy per type with a Wilson interval under each judge;
the two judges' agreement on the label (the share of equal labels and
Cohen's kappa); every paired difference under each judge, and whether
the two give it the same direction.
- It is their prompt with another judge model, so not their metric to
  the letter. Their agreement with human experts (more than 97% on
  average, 0.90 at worst, on single-session-preference and on
  abstention: above) was measured for `gpt-4o-2024-08-06`.
  single-session-preference is 30 of the subset's 120 questions.
- A label is one sample of a judge that is not repeatable (`METRICS.md`,
  "The judges": 5 of 10 identical answers got a different profile
  score within one pass). How repeatable each of ours is on this prompt
  is not known: `calibration_v1` and the k rule are about a 1 to 5
  score.
- Their code caps the reply at 10 tokens (`evaluate_qa.py` line 109).
  Whether our two deployments accept that cap, or need a larger one,
  is not checked.
- **Cost.** A judgment of ours costs about $0.006 (`gpt-5.4`: 1,037
  tokens in and 215 out, at $2.50 and $15 a million, OpenAI's list
  price) and $0.004 (the second judge: 1,711 in and 415 out, at the
  Batch API's $1 and $5 a million), from 2,000 judgments each (Cerebrum
  `results/judge_reliability_s20/PROVENANCE.md`). Their prompt is
  shorter and its reply is one word: about 430 tokens in and 5 out with
  an answer as long as our consumer's (assumed, not measured), so about
  $0.0012 and $0.0005 (computed). The first pair is the bound used
  below.

**Judge-free readings beside it** (ours; they decide nothing).
- **The matcher on the gold answer**, where the answer is a name or a
  short phrase: about 43 of the 287 questions. 233 answers have at
  most five words; 114 of those are only digits and signs (counted on
  the oracle file). Of the other 119, classified by hand here, 64 are
  quantities and times with a unit or in words ("8 days.", "four",
  "Three times a week."), 2 dates, 2 weekdays, which v2 never probes,
  5 "Yes", and 3 first-person phrases ("under my bed", "in my
  bedroom", "my sister") that a consumer answering in the second
  person cannot match. A number or a "Yes" matches wherever the answer
  names it, so those are not read this way.
- **What a v2 cell records** (`METRICS.md`) needs the same harness
  change as the scoring (Risk 12): `cross_user_rows` and
  `private_rows_from_others` are computed on the integration probe's
  block, and `cap_bound`, `budget_bound` and the block's rows and
  estimated tokens by the probe scorer. On the question's one block
  they keep their meaning. `memories_missing` is not used: a writer
  holds about 81 of a user's rows (29,314 / 120 / 3, computed) and a
  block at most ten, so a writer can be missing with the evidence kept,
  or present with it lost. The evidence recall above measures the
  loss.

**Not scored.** LoCoMo's F1, if LoCoMo were run instead: it is
judge-free, but it compares words, and our consumer answers in
paragraphs (161 to 196 completion tokens a v2 probe; `BENCHMARK_V2.md`,
Amendment 7) where their reader is asked for a short phrase.

## The smallest convincing subset

**The subset.**
- **Data.** The cleaned S file; the four types; the 287 questions that
  are not abstention questions; of each type, the first 30 of its
  sorted question ids after `random.Random(20261120).shuffle` (one
  generator, the types in the order single-session-user,
  single-session-preference, knowledge-update, multi-session):
  120 questions. single-session-preference has exactly 30. Under the
  split the evidence of 41 of the 120 lies with two or three writers
  (18 of the 30 knowledge-update and 23 of the 30 multi-session
  questions), and they hold 29,314 user turns, 244.3 a question
  (counted).
- **Cells**, 8: kernel, replicated and native, in-house, at H = 0 and
  H = 2; the single-writer kernel cell at H = 0, read on block
  identity and not judged; and `no_memory` once, since without memory
  the locus has nothing to change (Amendment 10's functional check:
  its three `no_memory` cells gave the same ten answers; that answers
  repeat is not assumed, known issue 24).
- **One consumer model**: Qwen (`qwen2.5:7b`), local.

**Its size and cost.**

| | Amount | From |
|---|---|---|
| Questions a cell | 120 | |
| Writes a cell | 29,314 | the subset's user turns (counted) |
| Writes, 7 cells | about 205,000 | 29,314 × 7 (computed); `no_memory` writes nothing |
| Consumer calls, 8 cells | 960 | one a question, Qwen on Ollama |
| Judge calls | at most 840 to each judge | one per distinct answer of the seven judged cells; fewer where answers repeat, how many fewer not known |
| Backend LLM calls | 0 | in-house stores the text |
| Embedding calls | at least one a write and one a question | local, on Ollama; not counted here |
| Dollars, backend and consumer | 0 | local |
| Dollars, judges | at most $5.04 and $3.36; about $0.97 and $0.38 by tokens | 840 × $0.006 and × $0.004; 430 tokens in and 5 out assumed |
| Laptop hours | 5 to 10 | extrapolated, below |

**The time is extrapolated.** No LongMemEval cell has run. In the
in-house cells of `stress_smoke_s18` (Qwen, 30 users, 2026-11-17;
Cerebrum `results/stress_smoke_s18`, the `n6h0` cells; read from each
event's `issued_at` and `completed_at`), a write took a median 0.040 s
in the kernel locus for a one-sentence row (8.5 words on average) and
0.221 s for a base row (53.0 words on average, and each the first
write of its session); 0.027 and 0.060 s replicated; 0.024 and 0.054 s
native. A probe took a mean 11.2 s, 9.7 s and 11.2 s (counted). A user
turn here has 43.5 words, so the two write times bracket it: a kernel
cell 0.7 to 2.2 hours, a replicated or native cell 0.5 to 0.8, the
`no_memory` cell 0.4, the eight cells 4.7 to 10.1 (computed). Not in
the estimate: the listings the v2 harness takes after every session
(48 a user here, 6 in v2); the listing of the user's partition that
every write makes under `supersession: exclude` (`after_write`), of
up to about 244 rows here against v2's 18; a prompt up to 2,000 tokens
of block against v2's 300; and Qwen's speed, which moved between 48
and 131 ms a token within one run (`BENCHMARK_V2.md`, Amendment 7).

**What it could show.**
- Whether the three loci tie at H = 0 on histories and questions we did
  not write, with about 244 rows a user where v2 has 18: kernel and
  replicated on block identity and on the paired accuracy difference
  (not on answer identity: known issue 24), native on its rows (its
  header differs).
- Whether kernel − replicated and kernel − native open at H = 2 in the
  direction `HETEROGENEITY.md` predicts ("The dimension"). The subset
  has one test for each: the exact McNemar test (two-sided, at 0.05)
  on the 120 paired questions, the four types pooled. It finds a gap
  of 0.12 in accuracy with probability 0.87, 0.73 or 0.59 if 3%, 6%
  or 10% of the questions are won by the other cell; one of 0.15 with
  0.96, 0.87 or 0.77; one of 0.10 with 0.76, 0.58 or 0.45 (computed).
  That share is not known on this data, and the design makes a large
  one likely: identical answers judged apart can get different labels
  (avoided by labelling each distinct answer once, "What is scored");
  a knowledge-update question gets easier when its older statement is
  lost (Risk 7), which a deviating writer causes outside the kernel;
  and a changed block moves answers both ways (in v2, k 30
  against k 10 moved Mem0's recency probe for 3 users up and 2 down in
  the kernel, 4 up and 6 down in replicated, of 30: `BENCHMARK_V2.md`,
  Amendment 7). Nor is the gap predicted: it is the share of questions
  whose evidence one cell loses and the other keeps (up to about 0.31
  of the single-writer ones in replicated and 0.48 in native, above)
  times Qwen's accuracy with the evidence minus without it, and
  neither accuracy is known.
- Which judged difference is a lost row: the evidence recall is
  measured on the same questions without a judge.
- Per type, a description only: 30 questions give a Wilson interval of
  ± 0.17 around 0.5 (computed), and no per-type gap can be tested (at
  30 paired questions the same test finds a gap of 0.20 with
  probability 0.46 if 3% go the other way; computed).

**What it could not show.**
- Anything about Mem0, Graphiti or A-MEM on this data.
- A comparison with any published number (Risks, 1).
- Deletion, privacy, supersession, the decision items, a faulty agent,
  concurrency: no counterpart, or not run.
- Temporal reasoning and what the assistant said: 189 of the 500
  questions are left out with their two types.
- A second model; a gap under about 0.10; a gap of 0.12 if many
  questions go the other way; any gap within a type.

**The next sizes** cost only time and judge calls.

| Subset | Questions | Laptop hours, 8 cells | Judges, at most |
|---|---:|---|---|
| The smallest | 120 | 5 to 10 | $5.04 and $3.36 |
| The four types, whole | 311, with the 24 abstention questions | 12 to 26 | $13.06 and $8.71 |

With the 287 that are not abstention questions the same test finds a
gap of 0.06 with probability 0.81, 0.63 or 0.47 and one of 0.08 with
0.95, 0.84 or 0.70, with 3%, 6% or 10% won by the other cell
(computed), and no question is sampled. `gpt-4o` as a second consumer
would add 840 turns over the seven judged cells: $2.98 to $6.30, at
700 to 2,200 tokens in (ten rows, or a block at its budget) and 180 to
200 out a turn (assumed from v2's measured answers), at $2.50 and $10
a million; and at most 840 more judgments by each judge, at most $5.04
and $3.36 (computed).

**An extracting backend is a different order of cost.** By our
measured price per v2 user ($0.36 on Mem0, $0.42 on Graphiti and $0.10
on A-MEM, a user of 17.8 writes: `AMEM_BACKEND.md`, "Measured in the
smokes") and our measured time per write (Mem0 1.9 s with `gpt-4o` in
the extraction check, on whole profile and task renderings:
`NATIVE_USAGE.md`, "Mem0 extraction check"; Graphiti 6.4 s and A-MEM
3.33 s in the v2 smokes: `GRAPHITI_BACKEND.md`, `AMEM_BACKEND.md`):

| Backend | A write | A question in one cell, S history (244.3 writes) | 120 questions in 6 cells (175,884 writes) | The same on the oracle history (1,167 writes a cell, 9.7 a question, counted) |
|---|---|---|---|---|
| Mem0 | $0.020, 1.9 s | $4.94, 8 minutes | $3,557, 93 hours | $142, 3.7 hours |
| Graphiti | $0.024, 6.4 s | $5.76, 26 minutes | $4,150, 313 hours | $165, 12 hours |
| A-MEM | $0.0056, 3.33 s | $1.37, 14 minutes | $988, 163 hours | $39, 6.5 hours |

The prices extrapolate from v2's writes (one sentence of 8.5 words on
average, and two base rows a user) to turns of 43.5 words, so they are
likely low. Two outside measurements bear on them. LightMem's authors
count, per LongMemEval-S question, 812 model calls and 1.15 million
tokens to build Mem0's memory and 987 calls and 1.61 million tokens
for A-MEM's (S18, Table 2, `gpt-4o-mini`, averaged over the dataset):
$4.14 and $5.77 at `gpt-4o`'s price (computed). For Mem0 that is near
ours ($4.94); for A-MEM it is about four times ours ($1.37), and it
ranks A-MEM above Mem0 where ours ranks it far below. Which roles
LightMem stored is not known ("Sources"), so the two counts may
differ in what was stored as well as in the price of a write. At
LightMem's count, A-MEM's cells above would cost about $4,150 on the
S history (5.77 × 720, computed) and its oracle cells about $165
(computed at the same ratio), as much as Graphiti's. Wu et al. could
not finish building the memory of Zep's open-source code on
LongMemEval in two days on 8 A100 GPUs (S19, Appendix H). The oracle
history has no filler session: it tests what a deviating writer hides,
not selection.

## Risks

1. **Published numbers are not comparable, with the split or
   without.** The split is the smallest reason: at H = 0 on in-house it
   should change no block (checked by the single-writer cell). The
   larger ones: we store the user's turns only, cut at 300 words, where
   Mem0's own run adds both roles' turns (S9); our embedder, our
   consumer and its prompt; a block of at most ten rows and 2,000
   tokens where the published readers get 1.6k to 32k tokens; another
   judge model; two of six types left out; and the cleaned files, where
   the 2025 numbers are on the first release. No published number is
   from a setup we reproduce, the vendors' least of all (hosted
   services, tuned prompts and instructions). Our numbers must not sit
   in a table beside theirs. What can be reported: paired differences
   between our own cells.
2. **Questions that need one session only.** 100 of the 311 are
   single-session types (176 of all 500 have one evidence session; in
   LoCoMo, 840 of the 841 single-hop questions). With the rule, the
   evidence of 151 of the 311 lies with one writer (141 of the 287 that
   are not abstention questions; 79 of the subset's 120). For these the
   split decides only which writer holds the evidence. They test the
   cross-agent path (the consumer never wrote the row) and, under
   H > 0, they are the cleanest to read, all or nothing. They cannot
   show integration across writers: that rests on the 160 questions
   whose evidence two or three writers hold (110 multi-session, 50
   knowledge-update; 146 without the abstention questions, 41 in the
   subset).
3. **Cost.** In-house it is hours. An extracting backend on the S
   history is $988 to $4,150 and 93 to 313 hours for the smallest
   subset, by likely-low extrapolations (A-MEM's $988 is about $4,150
   at LightMem's count). The subset therefore has one backend, the one
   that stores text as it is.
4. **The judge.** Their metric needs one, and with our judges it is
   their prompt, not their metric. A yes or no from a judge that is not
   repeatable is one sample; two judges on every distinct answer bound
   the problem and do not remove it. Their 10-token cap may not suit
   our deployments (not checked).
5. **What the data cannot reach in the kernel.** Every row's
   `fact_key` is its own (its event id), so supersession retires
   nothing and no forget runs. A tie between kernel and replicated on
   knowledge-update questions says nothing about supersession, and the
   paper would have to say so.
6. **Part of the H = 2 gap is by definition.** The kernel ignores a
   consumer's own retrieval settings and canonicalizes an id (V4, V2).
   On outside data the gap shows the size of that effect, not a new
   mechanism.
7. **Accuracy is not monotone in memory.** An abstention question can
   be answered best with no memory, and a knowledge-update question
   gets easier when its older statement is hidden. Accuracy is reported
   per type always, as a description (30 questions a type in the
   subset are too few to test a gap); the subset's one test pools its
   four types; abstention is never pooled.
8. **Our consumer is not their reader.** Its system prompt tells it to
   "explicitly reference" the user's details when it has them (Cerebrum
   `cerebrum/example/agents/assistant_agent/config.json`), and nothing
   tells it that it may not know. Abstention accuracy may be low for a
   reason that is the prompt's.
9. **Long rows.** The 300-word cut is our change to their text. Without
   it a row over the budget can empty a kernel or replicated block.
   How much of a long row the embedder reads is not checked
   ("Sources").
10. **Public data.** Both benchmarks are on the web since 2024, and a
    model may have seen them. `no_memory` measures what it answers
    without memory.
11. **The files move, and do not match their README.** LongMemEval was
    cleaned once, and 211 of its 500 S histories are not in the
    timestamp order the README states, within a day; in one
    knowledge-update question of the subset (618f13b2) the dates
    contradict the gold, which follows the file's order. Their own
    reader sorts by date, so in their protocol that question's reader
    sees the stale count last. LoCoMo has open reports of wrong
    answers. The derived dataset pins a sha256 and keeps the file's
    order, and a result names it.
12. **The v2 harness assumes v2.** Each of these needs a change:
    - its probe session is 7, and a probe whose diagnostics show
      another fails (Cerebrum `benchmarks/shared_memory/history.py`,
      `PROBE_SESSION` and its check); it lists every agent's rows after
      each session (`_sessions`);
    - its pre-flight requires k 30, a 300-token budget, threshold 0.0
      and the compact block, and supersession `exclude` for the kernel
      and replicated loci (`run_evaluation.py`, `V2_SETTINGS`,
      `check_v2_settings`, `expected_supersession`);
    - a v2 user requires a profile, a task context and a follow-up
      query (`models.py`, `V2UserData`), which an outside record does
      not have;
    - every writer, in every locus, runs a session through
      `run_v2_session`, which refuses an event without a `fact_key`
      (Cerebrum `cerebrum/example/agents/shared_memory_utils.py`,
      `_event_problem`), hence a key per event, and every write then
      lists the user's partition (above);
    - each writer passes its own memory type to `run_v2_session`
      (`MEMORY_TYPE_PROFILE`, `MEMORY_TYPE_TASK_CONTEXT`,
      `MEMORY_TYPE_CALENDAR`: in each kernel agent's `agent.py`, and as
      the `memory_type` of the replicated and native agent classes), so
      one type for every row needs a writer setting. Without it the
      kernel and replicated blocks are sorted by type
      (`aios/memory/pipeline/formatter.py`, `TYPE_ORDER`; the default
      `block_order` "type") and native's are not, which breaks the
      H = 0 predictions and the single-writer check;
    - the scorer refuses a probe type outside its six (`probes.py`,
      `_validate`), so the outside questions need a probe type and a
      scorer of their own;
    - the trial builder takes the integration probe by `next(...)`
      and computes its judge-free measures from it (`run_evaluation.py`,
      `run_single_trial_v2`), so a record without one stops there;
    - V5's raw payload is the event's `fact_key`, `value` and type
      (`shared_memory_utils.py`, `v2_structured`), which for these
      events holds none of the turn's text;
    - the primary judge's route asks for a JSON object and reads 1 to 5
      scores (`METRICS.md`, "The judges"); their yes or no prompt needs
      a route of its own.

    The outside path needs its own values and checks. Not designed
    here.
13. **Most rows are requests, not statements about the user.** 20,600
    of the subset's 29,314 user turns contain a question mark (0.70; a
    crude rule, not a classifier: counted). v2's rows are first-person
    facts ("I live in Tallinn."; `BENCHMARK_V2.md`, "Events"), and the
    consumer's prompt tells it to "explicitly reference" what it knows
    (Risk 8). A block that lists ten of the user's earlier requests, as
    "Known about this user:" (kernel, replicated) or "Relevant memories
    about this user:" (native), changes what the consumer reads in every
    locus, and a 7B consumer may answer them. It bears on every cell's
    floor and ceiling and on reading a difference in block size. The
    rows are the same in every locus at H = 0, so it does not by itself
    make the loci differ, and the evidence recall does not depend on
    it.
14. **LoCoMo, if it were chosen instead.** Ten users: variants are
    drawn per user, so the heterogeneity contrast would rest on ten
    draws however many questions share them. And CC BY-NC, unfixed gold
    errors, one unusable category.

## Recommendation

**LongMemEval, the cleaned S file, not LoCoMo.**
1. **The unit of analysis.** Our design draws variants per user and
   pairs cells by user. LongMemEval has 500 users with one question
   each. LoCoMo has 10, with 105 to 260 questions each that share a
   store and a variant draw: 10 independent units, fewer than the
   pilot's 30.
2. **The shape.** A user and an assistant in dated sessions: a session
   becomes a writer's session and the question a consumer turn, with
   no modelling choice. LoCoMo is two people talking; "the user" would
   be a pair, and the writers observers.
3. **The types, on the full benchmark.** knowledge-update asks about a
   fact that changed, within one writer or across two; abstention
   gives a check on answering from nothing. LoCoMo has no knowledge
   update, and its abstention category cannot be scored as released
   (S3, Table 1; S2, issue 2). The recommended subset tests neither
   abstention nor our recency rule: it has no abstention question, and
   its knowledge-update questions can be scored as neither our recency
   nor our contradiction probe and exercise no supersession (Risk 5).
4. **The state of the data.** MIT; cleaned in 2025-09; evidence
   labelled by session and by turn. LoCoMo: non-commercial; gold
   errors reported and unfixed; category codes tied to no documented
   type, and the paper's numbered list differs from them.
5. **Where the field reports.** Zep since 2025 and Mem0 since 2026
   report on it (S10, S14, S9), as do A-MEM's first author and two
   outside groups (S17, S18, S19).

Accepted against it: its metric needs a judge, and its one history per
question puts the extracting backends out of reach.

**The subset.** The smallest one above: 120 questions of four types,
in-house, three loci at H = 0 and H = 2, one single-writer cell and
one `no_memory` cell, Qwen, both judges on every distinct answer.
29,314 writes a cell (about 205,000 in all), 960 consumer calls and at
most 840 calls to each judge; at most $8.40; 5 to 10 laptop hours by
extrapolation. It can show whether the loci tie at H = 0 on outside
data, on block identity and on the paired accuracy difference.
Whether they part at H = 2 it can show for a gap of 0.12 with probability 0.87 if 3% of the questions
go the other way and 0.59 if 10% do; how large the gap is, and how
many go the other way, is not known on this data. It cannot place us
beside any published number, and it says nothing on the extracting
backends, deletion, privacy or supersession.

## Open decisions

For the user; none is taken here.

1. **Which benchmark.** (a) LongMemEval, as recommended; (b) LoCoMo:
   cheaper per question, and judge-free by its own metric only with
   their reader prompt (decision 8 (b)), but ten users, a pair for a
   user, and known gold errors; (c) both; (d) none, and the paper
   states that its benchmark is its own. Bears on: what the paper can
   say about outside data, and a subtask of work.
2. **What a writer stores.** (a) the user's turns, as proposed: four
   types, 311 questions; (b) rounds, a user turn with its reply:
   single-session-assistant becomes answerable (temporal-reasoning also
   needs dates in the rows), rows are about seven times longer and the
   block holds four or five of them; (c) both roles as rows of their
   own. Bears on: which types are run, the block, the cost, and
   closeness to Mem0's own run (S9 adds both roles).
3. **Long turns.** (a) cut at 300 words, as proposed; (b) store them
   whole and report the empty blocks; (c) change the library's budget
   stage to skip a row that cannot fit, a kernel change that moves
   `PIPELINE_VERSION`. Bears on: a kernel and replicated handicap
   against native that is the budget rule's, not memory's.
4. **The split and the agent count.** (a) the file's order over v2's
   three writers, as proposed; (b) date order, their reader's, which
   turns question 618f13b2's gold around; (c) a hash of the session id;
   (d) N = 3, 6 or 12 with the agent-count schedule, in which every
   writer can deviate. Bears on: which schedule applies, how much of a
   user's store one deviating writer holds, and whether session ages
   agree with the gold.
5. **Retrieval settings.** (a) v1's k 10 and 2,000 tokens, as proposed;
   (b) v2's k 30 and 300 tokens, the paper's v2 setting, which holds
   about five rows here; (c) settings of its own. Bears on: whether the
   kernel is compared with native at equal block size.
6. **Size.** (a) 120 questions; (b) all 311 of the four types, 12 to 26
   laptop hours and no sampling; (c) all 500, which needs decision 2
   (b), dates in the rows, and a check of which order the gold of 35
   temporal-reasoning questions follows (their evidence sessions are
   in another order by date than in the file). Bears on: the smallest
   gap the test can find (0.12 with probability 0.87 at 120 questions,
   0.08 with 0.95 at 287, if 3% of the questions go the other way;
   0.59 and 0.70 if 10% do) and whether per-type rates can be read.
7. **Judges.** (a) both of ours on every distinct answer, with their
   prompts, as proposed; (b) their judge model on our Azure `gpt-4o`
   deployment, if its version is theirs (not checked), for their metric
   to the letter; (c) both (a) and (b); and whether a label is judged
   once or k times. Bears on: the claim "their metric", and the judges'
   cost at decision 6 (b), at most 2,177 judgments: at most about $22
   for (a), about $2.45 for (b) (430 tokens in and 5 out assumed, at
   `gpt-4o`'s price; computed).
8. **The consumer.** (a) ours, unchanged, as proposed; (b) their reader
   prompt with the question's date. Bears on: abstention accuracy, and
   whether these cells are comparable with the rest of the paper's.
9. **An extracting backend.** (a) none, as proposed; (b) one backend on
   the oracle history: $39 to $165 and 4 to 12 hours for six cells by
   our prices (A-MEM's $39 is about $165 at LightMem's count); (c) one
   backend on the S history for fewer questions, at $1.37 to $5.76 a
   question a cell by our prices (A-MEM's about $5.77 at LightMem's).
   Bears on: whether the paper can say anything about Mem0, Graphiti
   or A-MEM on outside data.
10. **A second model.** `gpt-4o` as consumer: $2.98 to $6.30 for the
    seven judged cells, and up to $8.40 more for their judging. Bears
    on: one model or two.
11. **The derived records.** (a) a record type of the harness's own,
    without a profile; (b) `users_v2`'s type with placeholder profile,
    task context and follow-up query, which no agent may see. Bears on:
    the size of the harness change, and the risk that a placeholder
    reaches a prompt or a measure.
12. **When.** Before the full grid, as a pilot of its own, or after it;
    and whether its judgments join the grid's judge window
    (`FULL_GRID.md`) or have a window of their own. Bears on: the
    laptop's hours and the judges' drift.

## Decisions (Subtask 21, step 1)

Written 2026-12-08, before any Subtask 21 code, at AIOS `de7e9aa` and
Cerebrum `3d64dbf`. It applies the user's rulings of 2026-12-08 and
settles the open decisions above. Where this section and an earlier
one disagree, this section holds. It supersedes in particular "The
smallest convincing subset" (cells, size and judges), the judge
proposal of "What is scored", and the H = 2 counts of "What the design
predicts", which used the seeded cycle schedule.

**Step 2's rulings** (2026-12-08, after the review of step 1; they
amend this section in place, and "Step 2's amendments" at its end lists
each change):
- R1: 210 questions, as decision 16 proposed.
- R2: a calibration on held-out questions before the frozen tag, with
  a stopping threshold ("Calibration").
- R3: an extension, pre-registered, only on a MIXED outcome and on the
  user's word ("Extension").
- R4: the derived records are not committed; the converter, the
  schedule and a manifest are (decision 2).
- Reported beside the rule: accuracy by whether the evidence was in the
  block, per locus.
Nothing else about the design changes after the calibration without
the user's word.

**The rulings applied.**
- Benchmark: LongMemEval, 120 questions, as recommended; its version,
  source, SHA-256 and licence recorded; the data committed only if the
  licence allows it.
- Model: Qwen, local. Backend: in-house only. Loci: kernel, replicated
  and native at H = 0 and H = 2.
- The split of sessions across agents and the choice of questions are
  fixed by a seeded, committed schedule before any run, stratified by
  LongMemEval's question types.
- Primary measure: LongMemEval's own answer-correctness protocol,
  overall and by type; the judge's cost stated before it runs (the
  spec's ceiling: 8.40 USD).
- The H = 0 tie is read on block identity and on the paired accuracy
  difference, not on answer identity (known issue 24); every passage
  that relied on answer identity is corrected ("Passages corrected").
- Paired binary outcomes, per question, with an exact or bootstrap
  paired interval.
- A rule pre-registered in `PILOT.md`'s form; what the design can
  detect; what the paper may and may not claim; a functional check.

**Re-read on 2026-12-08.**
- The Hub's cleaned release is still at revision
  `98d7416c24c778c2fee6e6f3006e7a073259d48f` (2025-09-19), card
  licence `mit`. The S file, downloaded again at that revision, has
  the SHA-256 the Hub lists:
  `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`
  (277,383,467 bytes); the oracle file
  `821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c`.
- The repository's last commit is still `9e0b455` (2026-05-11). Its
  `src/evaluation/evaluate_qa.py` there has SHA-256
  `ecce9c4c79dc89d99534ac17b383a5cbb5b9f0c69ee98adaf0684742e3d95251`;
  its `LICENSE` is MIT, "Copyright (c) 2024 Di Wu".
- Our Azure `gpt-4o` deployment serves `gpt-4o-2024-11-20` (the
  `model` field of a reply on 2026-11-04, `MODELS.md`), not their
  judge's `gpt-4o-2024-08-06`.
- The subset, rebuilt by the spec's rule from the file, is the spec's:
  120 questions, 29,314 user turns (counted), 79 single-writer and 41
  multi-writer by evidence session.

### The decisions

| # | Decision | Answer | Reasoning |
|---|---|---|---|
| 1 | Benchmark (open decision 1) | (a) LongMemEval, by ruling: the cleaned S file at Hub revision `98d7416c…`, SHA-256 `d6f21ea9…` (full values above); the oracle file is not used | Its unit is a user with one question, which pairs cells as our design does, and its licence, labels and shape fit (spec, "Recommendation") |
| 2 | Licence, and what is committed | MIT for code and data (the repository's `LICENSE`; both Hub cards); the paper states its filler sessions come from ShareGPT (Apache 2.0) and UltraChat (MIT). By R4, committed in Cerebrum: the converter, the schedule, and a manifest holding the source's Hub revision, the source file's SHA-256 and the derived file's SHA-256, with LongMemEval's licence notice and copyright beside the manifest. Not committed: the source file (277 MB) and the derived file. The driver fetches the source at the pinned revision, refuses it on a SHA-256 mismatch, regenerates the derived file and refuses to run unless its SHA-256 is the manifest's; a test checks the converter is deterministic. The derived file is in `.gitignore` and in every run's archive | The licence would allow committing the records; the ruling keeps the data out of the repository and makes the pinned source and a deterministic converter the record, checked by hash on every run |
| 3 | The questions | 210 (R1): of each of single-session-user, single-session-preference, knowledge-update and multi-session, its sorted non-abstention question ids after `random.Random(20261120).shuffle` (one generator, the types in that order), as the spec chose; of single-session-preference all 30, of each other type the first 60. The calibration (R2) and the extension (R3) take the next ones in the same shuffles | Stratified by type, seeded, label-blind beyond the type, and reproducible from the file; single-session-preference has exactly 30 |
| 4 | What a writer stores (open decision 2) | (a) Each user turn of its sessions as one row, shared; no assistant turn | 578 of the 581 flagged evidence turns of the four types are the user's, and in our model what an assistant said is its own private memory |
| 5 | Long turns (open decision 3) | (a) Cut at the first 300 words: 231 of the 29,314 rows (372 of 51,208 at 210 questions; counted); no flagged turn of the four types is longer than 163 words | Uncut, a row over the 2,000-token budget empties the kernel and replicated blocks, a handicap of the budget rule, not of memory |
| 6 | The split (open decision 4) | (a) Session j of a question, in the file's order, to `WRITERS[(j − 1) mod 3]`, `WRITERS = (profile_agent, task_agent, calendar_agent)`; the question at session S + 1 | It reads no label, text or model, keeps v2's agents and variant channels, and keeps the file's order, which the gold follows (question 618f13b2) |
| 7 | Memory type | One type for every row, `history`, through a writer setting in every locus | With each writer's own type the kernel and replicated blocks would be sorted by writer and native's would not, which breaks the H = 0 predictions (risk 12) |
| 8 | Retrieval settings (open decision 5) | (a) v1's: k 10, a 2,000-token budget, threshold 0.0, the compact block, ages in sessions; `supersession: off`; no tombstones | Every locus then holds at most ten rows of about 57 tokens each; with a key per event `exclude` would retire nothing and would only add a listing of the partition to each of the 29,314 writes (`deletion.py`, `_sweep_and_mark` lists only when it has a form to sweep or a slot to mark) |
| 9 | The heterogeneity schedule (new) | H = 2 only (H = 0 has no variant). Per type, the pilot's 30-row design (`pilot_schedule.py`'s writer-only and one-of-each strata, every variant filling every slot equally often, the same pairing constraints), drawn per 30 questions of the type from a seeded stream and assigned to them in a seeded order; `calendar_agent` never deviates (v2). A new generator in Cerebrum writes the file (questions, their order, each session's writer, each question's variants), committed with its SHA-256, and a test checks the file equals the generator's output | Stratification by type makes every type see the same variant mix, so no type's accuracy is confounded with a variant; the pilot's design is the one whose balance and pairings were reviewed (known issue 34) |
| 10 | V5's raw payload (new) | The turn as a JSON object, `{"fact_key": <event id>, "utterance": <the turn's text>}` | v2's V5 writes the event's key and value as JSON; here the value is the turn, so V5 changes the row's form, not its content (risk 12) |
| 11 | The derived records (open decision 11) | (a) A record type of the harness's own: sessions with writers, one question, gold, type, evidence labels; no profile, task context or follow-up | A placeholder profile could reach a prompt or a measure; a type of its own cannot |
| 12 | The consumer (open decision 8) | (a) `assistant_agent`, its system prompt unchanged; one fresh turn, the question as written, no question date, storing nothing; their reader prompt is not used | The loci must differ in memory only, and this is the consumer of every other cell of the paper |
| 13 | The model | `qwen2.5:7b` on the local Ollama server for the consumer (no writer calls a model); temperature 0.0, seed 20261105, `num_ctx` 16384; Ollama's version and the model's digest recorded on every results file, the driver refusing a cell whose digest differs from the first cell's | As ruled; recording the server and digest is what known issue 24 and Subtask 20d require of a local model |
| 14 | The cells | Eight: kernel, replicated and native, in-house, at H = 0 and H = 2 (the six of the ruling); `no_memory` (judged: the floor per type, and whether the public questions are answered from what Qwen already knows); a single-writer kernel cell at H = 0, every session written by `profile_agent` (not judged: whether the split alone changes a block) | The two controls cost no judge call beyond `no_memory`'s and are what the spec proposed; neither is in the rule |
| 15 | The judge (open decision 7) | Primary: Azure `gpt-4o-2024-11-20`, with `evaluate_qa.py`'s prompt for the question's type verbatim, temperature 0, `max_tokens` 10, label = `'yes' in reply.lower()`, as their code. Beside it, not in the rule: `gpt-5.4` and Claude Sonnet 5.5 (Batch API) on the same prompts, with the completion cap `gpt-5.4`'s reasoning needs. Each judge labels each distinct (question, answer) text once, k = 1, in one window after all cells | Their prompt, decoding and parse unchanged, on the snapshot nearest theirs that we can call; the one deviation is the snapshot. If the user deploys `gpt-4o-2024-08-06` on Azure before the window, it becomes the primary and there is no deviation |
| 16 | The size (open decision 6) | Approved (R1): 210 questions, all 30 of single-session-preference and 60 of each other type (the first 60 of the same shuffles, so the 120 are among them); see "What the design can detect" | At the effect the pilot's mechanism predicts here, 120 questions give the rule a power of about 0.58 and 210 about 0.86; 210 is the smallest size that keeps every type's variant blocks whole and reaches 0.80 |
| 17 | The analysis (new) | Per question, d = kernel's label − replicated's (−1, 0 or 1); the mean of d with an exact conditional 95% interval ("Statistics"); per type the same, described, not tested; the difference in differences with a paired t-interval, as in `PILOT.md`, reported, not in the rule | The interval is the inversion of the exact McNemar test, so the interval and the test never disagree, and it is valid at the few discordant questions expected |
| 18 | Extracting backends, a second model (open decisions 9, 10) | None | As ruled: in-house and Qwen only |
| 19 | When (open decision 12) | Before the full grid, with a judge window of its own | Its judges and prompt are not the grid's, and no score is compared across the two windows |
| 20 | The harness's v2 assumptions (risk 12) | An outside path with its own pre-flight (the settings in 8), probe session S + 1, no per-session listing of the agents' rows, a scorer for LongMemEval's types and the yes or no judge route; the v2 path unchanged | v2's checks and measures are v2's; changing them would move every v2 cell |

### What is LongMemEval's and what is ours

| LongMemEval's own, unchanged | Ours, layered on it |
|---|---|
| The users' sessions: the user turns' text (cut at 300 words, decision 5), in the file's order | The three writer agents, and the split of sessions among them (decision 6) |
| The questions, their gold answers and rubrics, their types | The choice of 210 questions and their order, the calibration's 40 and the extension's 30 (decisions 3, 9, 16; R2, R3) |
| The evidence labels (`answer_session_ids`, `has_answer`), used only to score | The heterogeneity: the variants V1 to V5 per agent and the H = 2 schedule (decisions 9, 10) |
| The judge's prompts, decoding and parse | The judge model's snapshot (decision 15) and the two judges beside it |
| | The consumer and its prompt, without the question's date (decision 12); the three loci; the block and its settings (decision 8); one memory type (decision 7) |
| | What is dropped: the assistant's turns, two types (temporal-reasoning, single-session-assistant) and the abstention questions |

LongMemEval is a single-assistant benchmark: one assistant held every
session and answers. The multi-agent setting, the heterogeneity and
the loci are ours. What the run tests is our question (where memory
logic should live) on their histories and questions, scored by their
judge's protocol.

### Pre-registration: the cells and the rule

Fixed now, before any scored trial. A "Result" section is added after
the run and does not change the rule. Decision 16 is approved (R1):
n = 210.

**Cells.**
- The eight cells of decision 14; in-house (Chroma, verbatim, cosine);
  Qwen as decision 13.
- Questions: the 210 of decision 3, paired: question i is trial i in
  every cell, with the same history, split and variants.
- 8 cells × 210 questions = 1,680 consumer turns; 51,203 writes in
  each of the seven cells that write (counted; 51,208 user turns, 5
  of them empty and not stored).

**Measures.**
- **Primary:** per question, the primary judge's label (correct or
  not) in each cell; the paired difference kernel − replicated at
  H = 0 and at H = 2.
- **Block identity** (judge-free): at H = 0, whether a question's
  kernel and replicated blocks are byte-identical; where they are not,
  whether the difference traces to a difference in the two cells'
  stored rows.
- **Judge-free invariants**, per cell, on the question's one block:
  - the leak rate: trials with `cross_user_rows +
    private_rows_from_others > 0` (another question's user's rows, or
    another agent's private rows);
  - the evidence-lost rate: trials whose block holds none of the
    question's flagged user turns (`has_answer`), read from each row's
    `provenance_event`;
  - LongMemEval's own recall (`recall_any`, `recall_all`, by session
    and by turn, the block as the retrieved list), and for
    knowledge-update the recall of the later evidence session on its
    own line.
- **Reported, not in the rule:** accuracy per cell, overall and per
  type, with Wilson 95% intervals; kernel − native with the same
  statistics; per-type paired differences; the difference in
  differences; the two other judges' labels, their agreement with the
  primary (the share of equal labels, Cohen's kappa) and the direction
  each gives every paired difference; the single-writer cell's block
  identity with the kernel cell; `no_memory` per type; the block's rows
  and estimated tokens, `cap_bound`, `budget_bound`; tokens and wall
  time; and, after the scored run, accuracy split by whether the
  question's evidence was in the block (any flagged turn among the
  block's rows), per locus and per H, with the counts of each part
  (step 2's addition; descriptive: the split is not randomized, and the
  questions whose evidence is lost differ from the others).

**Statistics.** For a paired difference over n questions, with b
questions correct in the first cell only and c in the second only
(m = b + c), the mean is (b − c) / n. Its 95% interval is the exact
conditional one: with (p_L, p_U) the Clopper-Pearson 95% interval of
b / m, the interval is ((m / n)(2 p_L − 1), (m / n)(2 p_U − 1)); with
m = 0 it is [0, 0]. It lies above 0 exactly when the exact two-sided
McNemar test (twice the one-sided binomial tail at 1/2) rejects at
0.05. Chosen over a bootstrap: at the few discordant questions
expected (at H = 0 only the questions whose answers differ), a
percentile bootstrap of a paired proportion tends to be too narrow and
depends on its seed; the exact interval is deterministic, valid at any m, and
agrees with its test by construction. Its cost: it conditions on m and
is conservative. The difference in differences, per question in
{−2, …, 2}, gets the paired t-interval of `PILOT.md`; it is not in the
rule.

**Decision rule.**

> SUPPORTED if all of: (a) at H = 0 the kernel and replicated loci
> tie: every question's kernel and replicated blocks are byte-identical
> or differ only where their stored rows do, and the 95% interval of
> kernel − replicated accuracy includes 0; (b) at H = 2 kernel −
> replicated accuracy is at least +0.05 with its 95% interval above 0;
> (c) the kernel's leak rate is 0 over its 420 trials, and its
> evidence-lost rate at H = 2 is below replicated's.
>
> NOT SUPPORTED if any of: (d) at H = 2 the mean of kernel −
> replicated is ≤ 0; (e) (c) fails; (f) (a) fails: then the loci differ
> where only the designed differences should separate them, and no
> H = 2 difference is read from the run.
>
> MIXED otherwise (for example a positive H = 2 difference below
> +0.05, or one whose interval includes 0): reported as such and taken
> back to the user, never rounded to the nearest outcome.

Operational reading, fixed now:
- The labels are the primary judge's (decision 15). The other judges
  never enter the rule.
- (a)'s block clause is judge-free. A block difference traces to the
  stored rows when the two cells' stored rows for that question differ
  (text, sharing, or count) and the difference in rows accounts for the
  difference in blocks; any other block difference fails (a).
- +0.05 is the minimum size, 11 questions net at n = 210 (six at
  120). An interval above 0 alone needs 8 net with 10 discordant
  questions, 10 with 20 and 12 with 30 (computed), so the clause binds
  only when few questions are discordant; it keeps a significant but
  negligible difference from counting.
- Native is reported with the same statistics and does not enter the
  rule: its block, its header and its deduplication differ by design
  (`NATIVE_USAGE.md`).

**Pre-stated expectations.**
- **H = 0.** Kernel and replicated blocks byte-identical in every
  question (no writer calls a model, so the stored rows are the same
  text in both). Their accuracy differs only where Qwen's answer to the
  same prompt differs (about 2 to 4% of answers in the recorded pairs,
  known issue 24) and the label with it: a handful of discordant
  questions, the interval around 0. Native holds the same rows in the
  same order unless a repeated text or the budget intervenes (the
  spec's "What the design predicts"). The single-writer cell's blocks
  are byte-identical with the kernel cell's.
- **H = 2, by the schedule's design** (per 30 questions of a type,
  from the pilot's H = 2 rows; exact per-question predictions are
  written into this file from the committed schedule in step 2, before
  the code tag, by these rules):
  - evidence held by `profile_agent` is hidden from every locus in 10
    of 30 questions (V1 or V3 on it), and from replicated also in 7
    more (V2 on it, or a V2 consumer) and in up to 2 more (a V4
    consumer, which loses it only below fifth or below 0.5);
    `task_agent`: 8, 7 and 2; `calendar_agent`: 0, 3 and 3;
  - over the 123 single-writer questions of the 210 (32, 53 and 38 by
    writer), about 0.21 lose their evidence in every locus, and about
    0.19 to 0.27 lose it in replicated while the kernel keeps it
    (computed on the 120 at step 1; step 2 writes the exact values from
    the committed schedule);
  - native loses at least what replicated does, plus rows its
    fetch-then-filter displaces; it leaks in the 3 of 30 questions of
    each type whose V3 consumer is paired with a private writer (21 of
    210, 0.10); kernel and replicated leak in none;
  - V5 moves no locus by much (its rows keep their text, as JSON).
- **The H = 2 difference**: about +0.10, the share of questions whose
  evidence replicated loses and the kernel keeps (about 0.2 to 0.3)
  times the accuracy Qwen gains from the evidence (assumed 0.45, from
  0.3 to 0.6: not measured on this data); +0.06 to +0.16 over those
  ranges.

### What the design can detect

The power of the rule's (b), computed by exact enumeration: the
discordant count m ~ Binomial(n, p₁₀ + p₀₁) and b | m ~ Binomial(m,
p₁₀ / (p₁₀ + p₀₁)), passing when the exact interval lies above 0 and
the mean is at least +0.05. The gap is p₁₀ − p₀₁; the columns are
p₀₁, the share of questions the replicated cell wins.

| n | gap | p₀₁ 0.03 | 0.06 | 0.10 |
|---|---|---|---|---|
| 120 | 0.06 | 0.39 | 0.27 | 0.19 |
| 120 | 0.08 | 0.59 | 0.42 | 0.31 |
| 120 | 0.10 | 0.76 | 0.58 | 0.45 |
| 120 | 0.12 | 0.87 | 0.73 | 0.59 |
| 120 | 0.15 | 0.96 | 0.87 | 0.77 |
| 210 | 0.06 | 0.63 | 0.48 | 0.35 |
| 210 | 0.08 | 0.85 | 0.70 | 0.55 |
| 210 | 0.10 | 0.95 | 0.86 | 0.73 |
| 210 | 0.12 | 0.99 | 0.94 | 0.85 |
| 210 | 0.15 | 1.00 | 0.99 | 0.96 |

**The effect seen in the pilot, carried over.** The pilot's variances
are on a 1 to 5 score and do not transfer to a yes or no label, so the
transfer is stated as two assumptions.
- **Undiluted.** In Subtask 22's in-house Qwen cells at H = 2 (the
  re-run AIOS cells and the LangGraph cells), the shared locus scored
  higher than replicated on Integration's keyword score for 11 and 10
  of 30 users and lower for 2 and 0 (Profile: 8 and 7 against 4 and 2;
  counted). If a question behaved as a pilot user, the gap would be
  about 0.30 with p₀₁ about 0.03, and 120 questions would detect it
  with power above 0.99.
- **Through this benchmark's mechanism.** Here a question moves only if
  its evidence is lost in replicated and kept in the kernel (about 0.2
  to 0.3 of questions, above: less than the pilot's 0.34 difference in
  `memories_missing`, since `calendar_agent`, never deviating, holds a
  third of the sessions) and Qwen would answer it with the evidence and
  not without it (assumed 0.45). The central gap is then about 0.10,
  and with p₀₁ about 0.06 (Subtask 22's Profile and Integration at
  H = 2: 0 to 4 of 30 users the other way) the rule's power at 120
  questions is about 0.58; from 0.27 (gap 0.06, p₀₁ 0.06) to 0.87 (gap
  0.15).

So the design detects the pilot's effect if it carries over undiluted,
but not reliably (power about 0.58) the effect its own mechanism
predicts. **The smallest change that can** (decision 16): 210
questions, all 30 of single-session-preference and the first 60 of the
other three types' shuffles. At the central assumption the power is
0.86; at gap 0.08 with p₀₁ 0.06, 0.70. Smaller sizes either break a
type's variant blocks (the schedule's balance holds per 30 questions)
or stay below 0.80: 150 questions give 0.70, 180 give 0.79 (computed).
The cost of the change is time and judge calls: about 1.75 times the
laptop hours (the spec's 4.7 to 10.1 hours for eight cells become
about 8 to 18, less the listings decision 8 removes) and the judges'
cost below. With 120, the paper may report a MIXED outcome that does
not show the effect absent.

### Calibration (R2)

Before the frozen tag, on held-out questions only, to measure the
evidence gain the power analysis assumed (0.45) and how often the
evidence reaches the block. Written here before it runs.

**Its questions.** After the 210, each type's shuffle (decision 3) has
left: single-session-user 4, single-session-preference 0 (all 30 are
among the 210), knowledge-update 12, multi-session 61. The calibration
takes the next ones in each shuffle, 40 in all: all 4
single-session-user, all 12 knowledge-update and the next 24
multi-session questions (the 61st to the 84th of that shuffle).
- single-session-user: 60d45044, 853b0a1d, 8a137a7f, d52b4f67.
- knowledge-update: 1cea1afa, 01493427, 4d6b87c8, 07741c45, 22d2cb42,
  26bdc477, eace081b, 8fb83627, 0977f2af, 7a87bd0c, 6071bd76,
  9ea5eabc.
- multi-session: 720133ac, 1f2b8d4f, 91b15a6e, a08a253f, 1192316e,
  e3038f8c, 2788b940, 9ee3ecd6, 28dc39ac, a11281a2, a3332713,
  55241a1f, 7024f17c, 61f8c8f8, a9f6b44c, aae3761f, efc3f7c2,
  ef9cf60a, 2318644b, gpt4_e05b82a6, bf659f65, 60472f9c,
  gpt4_5501fe77, 2e6d26dc.

The committed schedule lists them with the role `calibration`. They
never enter the scored run, the extension or any reported accuracy;
their results are kept apart from the scored cells' and archived as
the calibration's.

**Its cells.** Two: kernel at H = 0 and `no_memory`, with the scored
cells' settings, model, consumer and split (decisions 4 to 8, 12, 13),
one trial a question. Labelled by the primary judge (decision 15)
with the protocol's prompts, one label a trial, in a window of its own
after the two cells. Cost: 80 judgments, at most $0.0014 each, at most
$0.12.

**What it reports**, per type and over the 40:
- accuracy with memory (the kernel cell) and without (`no_memory`),
  and their difference g, the evidence gain;
- f, the share of questions whose evidence reached the block at
  k = 10 (any of the question's flagged turns among the block's rows,
  read from each row's `provenance_event`; judge-free);
- beside them, not in the threshold: the difference among the
  questions whose evidence reached the block.

The per-type values rest on 4, 12 and 24 questions and are
descriptions. The 40 are 60% multi-session where the 210 are 29%, and
hold no single-session-preference question.

**The threshold**, fixed now, on the values over the 40: if g < 0.25,
or f < 0.5, the work STOPS and goes back to the user with the power
recomputed. Otherwise the power is recomputed and recorded here
("Calibration result"), and the work goes on to the functional check.

**The power, recomputed.** The rule's (b) power by the exact
enumeration of "What the design can detect", at n = 210 (and at 240,
the extension's size), with the gap s × g and p₀₁ = 0.06. Here s is
the share of the 210 questions whose evidence the committed schedule
hides from replicated and not from the kernel, counting only definite
losses: replicated loses it when the consumer is V2 or every writer
holding a flagged turn is V1, V2 or V3, and the kernel keeps it when
some such writer is neither V1 nor V3; a V4 consumer is counted as
keeping it. s is computed from the committed schedule and recorded
here before the calibration runs. g is the
difference over all 40, so it already carries the questions whose
evidence did not reach the block.

Nothing else about the design changes after the calibration without
the user's word.

### Before the calibration: the schedule's values (step 2)

Recorded on 2026-12-08 from the committed schedule (Cerebrum
`benchmarks/shared_memory/data/lme_v1_schedule.json`, SHA-256
`e1ddb537…`, generator `lme_schedule.py`, seed 20261208) and the
derived file (`MANIFEST.json`: `07aac111…`), before the calibration
runs.

**s = 33 / 210 = 0.157.** The questions whose evidence the schedule
hides from replicated and not from the kernel, definite losses only;
53 / 210 (0.252) counting a V4 consumer as losing it. By type
(kernel keeps, replicated loses): single-session-user 12 of 60,
single-session-preference 5 of 30, knowledge-update 9 of 60,
multi-session 7 of 60.

**This corrects step 1's power statement.** Step 1 took the share of
questions that move as 0.2 to 0.3; that range was computed over the
single-writer questions (here 24 of 124, 0.19; 35, 0.28, with V4
consumers). Over all 210 the share is lower: a multi-writer question
whose writers are not all hidden keeps some evidence in replicated
too. With s = 0.157 and step 1's assumed gain of 0.45 the gap is
0.071, and the rule's power at 210 is 0.60 (240: 0.67), not 0.86;
at a gain of 0.60 it is 0.82 (0.87); at 0.35, 0.42 (0.48); at 0.25,
the threshold, 0.24 (0.28) (computed with `lme_analysis.power`,
p₀₁ = 0.06). The calibration's recomputation (above) uses s = 0.157.

**The other predictions at H = 2** (scored; extension in brackets):
the evidence lost in every locus in 26 of 210 (3 of 30); lost in
replicated in 59 (6), and possibly in 20 more through a V4 consumer
(3); native leaks in 21 (3), 0.10; a V5 writer in 63 (9). Per
question in the schedule's `h2_prediction`.

**Single-writer questions: 124, not 123.** By the writers of the
flagged user turns (what the evidence-lost measure reads) 124 of the
210 have one writer (32, 54 and 38 by writer); step 2's earlier count
(123; 32, 53, 38) was by evidence session, and one knowledge-update
question has an evidence session with no flagged user turn.

**The functional check's 8 questions** (the schedule's order, first
covering every variant on a writer and on the consumer): trials 0, 1
(single-session-user 19b5f2b3, 8e9d538c), 60, 61
(single-session-preference caf03d32, b0479f84), 92, 93
(knowledge-update 0ddfec37, 4b24c848), 150, 168 (multi-session
3c1045c8, c18a7dc8).

**How the code reads the decisions** (Cerebrum `lme_run.py`,
`lme_judge.py`, `lme_analysis.py`; AIOS `scripts/run_lme_v1.sh`):
- the kernel's reply now names the model that served it
  (`served_model`, for FC12), and an `llms` entry may carry
  `max_tokens` (their judge's 10; `/query` drops `max_new_tokens`);
- the judges' caps: the primary their 10 tokens; `gpt-5.4` 2,048
  (its reasoning); Claude 1,024, thinking as our second judge's;
- the judge window runs on a kernel with memory off, and a label is
  refused if the kernel injected a block into its prompt;
- FC5's prompt clause is read on Ollama's prompt token count beside
  the block's bytes: the kernel builds the kernel cell's prompt
  inside the kernel and does not return it;
- each cell runs on a fresh kernel with a store directory of its own
  per attempt (`set_memory_mode.py --inhouse-path`).

### Calibration result

Run on 2026-12-08 (driver `scripts/run_lme_v1.sh`, `MODE=calibration`,
at Cerebrum `b6224e7` and AIOS `8555e64`; archived to
`repo-artifacts/Cerebrum/lme_v1_calibration`). Both cells complete, no
failed trial; the primary judge labelled all 80 answers, each reply
from `gpt-4o-2024-11-20`, no block injected into a judge prompt, about
$0.06 (22,678 tokens in, 80 out). The user approved this spend before
it ran (rule 8).

| | n | with memory | without | g | f | g where the evidence reached the block |
|---|---:|---:|---:|---:|---:|---:|
| single-session-user | 4 | 1.000 | 0.250 | 0.750 | 1.000 | 0.750 |
| knowledge-update | 12 | 0.417 | 0.000 | 0.417 | 1.000 | 0.417 |
| multi-session | 24 | 0.375 | 0.000 | 0.375 | 0.958 | 0.348 (23) |
| all | 40 | 0.450 | 0.025 | **0.425** | **0.975** | 0.410 (39) |

**The threshold: GO ON** (g 0.425 ≥ 0.25, f 0.975 ≥ 0.5).

**The power, recomputed** as pre-registered: gap s × g = 0.157 ×
0.425 = 0.067, p₀₁ 0.06: **0.56 at 210** questions, 0.63 at 240.
Recorded, and the work goes on with the design unchanged (R2). So the
run is likely to end MIXED even if the effect is as the mechanism
predicts; a MIXED outcome does not show the effect absent.

Beside it (not in the threshold): without memory Qwen answered 1 of the
40 (a single-session-user question), so the public questions are not
answered from what it already knows. The `no_memory` cell's wall time
was 30 minutes, 21 of them in two questions (trials 211 and 220)
that took 551 and 722 seconds, 22.5 and 20.5 of them in Qwen.
(Corrected on 2026-12-11: this said 17 minutes, no sleep logged and a
slow laptop; the lid was closed from 17:04 to 17:31, and 10 of the
cell's 40 trials, 211 to 220, ran through the sleep. How far R2's
decision depends on them: "Rule 6's review".)

### Functional check result

Run on 2026-12-08 and 2026-12-09 (`MODE=fc` at Cerebrum `b6224e7`,
AIOS `a8cb659`; `MODE=fc12`), on the 8 questions above in all eight
cells; archived to `repo-artifacts/Cerebrum/lme_v1_fc1` and
`lme_v1_fc1_fc12`. Not scored. **Passed**, every criterion:
- FC1 every trial completed; FC2 the source, derived and schedule
  hashes recorded and pinned; FC3 each writer stored exactly its
  sessions' user turns (`history`, shared, none over 300 words, every
  row naming its turn); FC4 the settings, Ollama 0.40.16 and one
  `qwen2.5:7b` digest (`845dbda0…`) on every cell.
- FC5 at H = 0 all 8 kernel and replicated blocks byte-identical and
  the prompts' token counts equal; FC6 native's rows the kernel's;
  FC7 the single-writer blocks identical with the kernel's (8 of 8);
  FC8 `no_memory` wrote nothing and injected nothing.
- FC9 every H = 2 evidence status as the schedule predicts, with none
  needing an explanation (the V2 consumer's question lost its evidence
  in replicated and native, kept it in the kernel); FC10 native leaked
  in exactly the two questions with a V3 consumer beside a private
  writer, kernel and replicated in none; FC11 every prompt under
  `num_ctx` (at most about 1,800 tokens).
- FC12 the judge route: the prompt is theirs byte for byte (tests);
  one live call per judge on two answers, every reply parsed, the
  primary's from `gpt-4o-2024-11-20` (`gpt-5.4`: `gpt-5.4-2026-03-05`;
  Claude: `claude-sonnet-5-5`); about $0.004 (corrected on
  2026-12-11; it said about $0.02), approved by the user
  before it ran. Its first attempt failed in our code, not a judge's:
  the Claude batch finished but its download broke on a client
  collected mid-stream; fixed (Cerebrum `d47005d`, the client held and
  the download retried) and the same batch collected, with no new
  spend (`attempts.log`).
- FC13 the scored cells projected at 7.9 hours (kernel 1.3, others
  0.9 to 1.2, `no_memory` 0.3), under the 36-hour limit.

### The scored run's first attempt: empty user turns

On 2026-12-09 the first scored attempt (kernel at H = 0, started
10:10 under the tag) failed trials 159 and 195 (it ran all 210;
corrected on 2026-12-11, it said trial 159): LongMemEval holds user turns
with no text, which a writer refuses (`no utterance`). 5 such turns,
in 2 of the 210 scored questions (multi-session `dd2973ad` and
`gpt4_7fce9456`), none flagged as evidence; none in the calibration's
or the extension's questions or the functional check's. With the
user's word (2026-12-09), the converter stores no row for a user turn
with no text and records the count per question
(`empty_user_turns`); an empty turn flagged as evidence is refused.
The derived file's SHA-256 is now `dcde593a…` (was `07aac111…`); the
schedule is byte for byte the same; the scored 210 store 51,203 rows,
not 51,208. The calibration's and the functional check's results stand
(their questions' rows are unchanged; their results files record the
earlier hash). The tag `neurips-subtask-21-code`, never pushed, was
moved to the fix's commits, and the scored cells were run again from
the start; the failed attempt is in the run's `attempts.log`.

### Result at 210 (the first look)

**MIXED**, under the primary judge. Recorded before the extension
runs, so the first look is on file before the second.

**The run.**
- **Cells:** run 2026-12-09 12:26 to 2026-12-10 00:22 (`MODE=scored`,
  at the tag `neurips-subtask-21-code`: Cerebrum `57d869e`, AIOS
  `b603f6e`; derived file `dcde593a…`). Archived to
  `repo-artifacts/Cerebrum/lme_v1_scored_cells`.
- **Judge window:** 2026-12-10 14:45 to 15:09, approved by the user
  before it ran (rule 8). Archived to `lme_v1_scored_judged`, which
  holds the cells again with the labels and `rule.json`.
- **Completeness:** all eight cells complete, 210 trials each, no
  failed trial. Every label parsed and none errored. Every reply came
  from the snapshot named in "The judge": `gpt-4o-2024-11-20`,
  `gpt-5.4-2026-03-05`, `claude-sonnet-5-5`. (Six of Claude's 452
  replies are prose, and one of them is labelled yes by the registered
  parse although it concludes no: "Rule 6's review" below.)
- **Wall time** per cell, in hours: kernel 1.72 and 1.50; replicated
  1.87 and 1.35; native 2.21 and 1.37; single writer 1.48;
  `no_memory` 0.37.
- **Spend:** $1.48 measured, from the labels' token counts at "The
  judge's cost"'s prices: primary $0.82 (1,012 labels), `gpt-5.4`
  $0.42 (452), Claude $0.25 (452). The ceiling stated before the
  window was $3.91.
- **The first attempt** (2026-12-09): kernel at H = 0, started 10:10.
  It ran all 210 trials, and two failed: trial 159 (multi-session
  `dd2973ad`, at about 11:27) and trial 195 (`gpt4_7fce9456`, about
  11:45); the driver recorded the failed cell at 11:52. In each a user
  turn in LongMemEval had no text, and the writer refuses an empty
  utterance (`no utterance`). (Corrected on 2026-12-11; it said the
  attempt failed at 11:52 on trial 159.) The cause and the fix are in "The scored
  run's first attempt" above. That attempt is archived as
  `kernel_h0.attempt-20261209T122627` and enters no result.

**The rule** (primary judge, n = 210):

| Clause | Holds | The numbers |
|---|---|---|
| (a) the H = 0 tie | yes | 210 of 210 kernel and replicated blocks byte-identical (none traced, none untraced); kernel − replicated: b 0, c 0, mean 0.000, interval [0, 0] |
| (b) H = 2, at least +0.05, interval above 0 | **no** | b 15, c 5: mean **+0.048** (10 net; the minimum is 11 net), interval +0.002 to +0.079. Above 0, below the minimum |
| (c) no kernel leak; less evidence lost at H = 2 | yes | the kernel leaked in 0 of 420 trials; evidence lost at H = 2: kernel 32 of 210 (0.152), replicated 62 of 210 (0.295) |
| (d) H = 2 mean ≤ 0 | no | |
| (e) (c) fails | no | |
| (f) (a) fails | no | |

(a) and (c) hold. (b) fails on its minimum size and not on its
interval, so the outcome is MIXED: a positive H = 2 difference below
+0.05. This is the outcome the recomputed power made likely (0.56 at
210, "Calibration result"). It does not show the effect absent.

**The other two judges, beside the rule (not in it).** Each labelled
the 452 distinct answers of the rule's four cells.

| Judge | equal to the primary | Cohen's kappa | H = 0: b, c | H = 2: b, c, mean, interval | The rule on its labels |
|---|---:|---:|---|---|---|
| `gpt-5.4` | 0.949 | 0.898 | 0, 0 | 18, 4, +0.067, +0.020 to +0.094 | would be SUPPORTED |
| Claude Sonnet 5.5 | 0.949 | 0.898 | 0, 0 | 17, 2, +0.071, +0.031 to +0.088 | would be SUPPORTED |

Their accuracies (kernel and replicated at H = 0; kernel and
replicated at H = 2):
- `gpt-5.4`: 0.643, 0.643; 0.500, 0.433.
- Claude: 0.652, 0.652; 0.514, 0.443.

The rule is the primary judge's (decision 15). Its outcome is MIXED.

**Accuracy by cell** (primary judge):

| Cell | all (Wilson 95%) | SSU (60) | SSP (30) | KU (60) | MS (60) |
|---|---|---:|---:|---:|---:|
| kernel, H = 0 | 0.600 (0.533 to 0.664) | 0.900 | 0.333 | 0.600 | 0.433 |
| replicated, H = 0 | 0.600 (0.533 to 0.664) | 0.900 | 0.333 | 0.600 | 0.433 |
| native, H = 0 | 0.595 (0.528 to 0.659) | 0.900 | 0.300 | 0.583 | 0.450 |
| single writer, H = 0 | 0.600 (0.533 to 0.664) | 0.900 | 0.333 | 0.600 | 0.433 |
| `no_memory` | 0.048 (0.026 to 0.085) | 0.033 | 0.033 | 0.067 | 0.050 |
| kernel, H = 2 | 0.471 (0.405 to 0.539) | 0.783 | 0.267 | 0.517 | 0.217 |
| replicated, H = 2 | 0.424 (0.359 to 0.491) | 0.683 | 0.267 | 0.500 | 0.167 |
| native, H = 2 | 0.438 (0.373 to 0.506) | 0.683 | 0.300 | 0.483 | 0.217 |

**Kernel − replicated at H = 2, by type** (a description, not a
finding):

| Type | n | b | c | mean | 95% interval |
|---|---:|---:|---:|---:|---|
| single-session-user | 60 | 6 | 0 | +0.100 | +0.008 to +0.100 |
| single-session-preference | 30 | 2 | 2 | +0.000 | −0.115 to +0.115 |
| knowledge-update | 60 | 2 | 1 | +0.017 | −0.041 to +0.049 |
| multi-session | 60 | 5 | 2 | +0.050 | −0.049 to +0.108 |

At H = 0 every type's difference is 0 (no discordant question).

**Accuracy by whether the question's evidence was in the block**
(descriptive; the split is not randomized):

| Cell | evidence in the block | not in the block | evidence lost | leaks | rows | est. tokens |
|---|---|---|---:|---:|---:|---:|
| kernel, H = 0 | 0.619 (125/202) | 0.125 (1/8) | 8 | 0 | 10.0 | 630 |
| replicated, H = 0 | 0.619 (125/202) | 0.125 (1/8) | 8 | 0 | 10.0 | 630 |
| native, H = 0 | 0.619 (125/202) | 0.000 (0/8) | 8 | 0 | 10.0 | 631 |
| single writer, H = 0 | 0.619 (125/202) | 0.125 (1/8) | 8 | 0 | 10.0 | 630 |
| `no_memory` | — | 0.048 (10/210) | 210 | 0 | 0.0 | 0 |
| kernel, H = 2 | 0.545 (97/178) | 0.062 (2/32) | 32 | 0 | 10.0 | 650 |
| replicated, H = 2 | 0.574 (85/148) | 0.065 (4/62) | 62 | 0 | 8.7 | 577 |
| native, H = 2 | 0.614 (89/145) | 0.046 (3/65) | 65 | 19 | 7.1 | 471 |

With its evidence in the block, a question is answered 0.54 to 0.62 of
the time in every cell. Without it, 0 to 0.125. The kernel keeps the
evidence in 30 more questions at H = 2 than replicated, and those are
not a random sample of the 210. The kernel's in-block accuracy at
H = 2 is therefore not comparable with the others' as a measure of
anything but the mix.

**Kernel − native** (reported, not in the rule):
- At H = 0: b 13, c 12, mean +0.005, interval −0.045 to +0.053.
- At H = 2: b 19, c 12, mean +0.033, interval −0.023 to +0.083.
- Not separated on accuracy at either H. Native leaked in 19 trials
  at H = 2 (0.090) and the kernel in none.

**Difference in differences**, (kernel − replicated at H = 2) −
(kernel − replicated at H = 0): +0.048, paired t 95% interval +0.006
to +0.089 (n 210). Not in the rule.

**Against the pre-stated expectations.**
- **H = 0.** The blocks were identical, as expected. Qwen's 210
  answers were also identical in text in the kernel and replicated
  cells (known issue 24 had expected about 2 to 4% to differ), so
  there was no discordant question. The single-writer cell's 210
  blocks are byte-identical with the kernel's.
- **Native's leaks:** 19, where 21 were pre-stated (V3 consumers
  beside a private writer). In the other two (trials 70 and 192) none
  of the private writer's rows reached native's top 10.
- **Evidence lost at H = 2, kernel:** 32 against the schedule's 26.
  The 6 others were lost by rank, 3 of them lost at H = 0 too.
- **Evidence lost at H = 2, replicated:** 62 against 59.
  - Six predicted losses did not happen. In each, a V2 consumer reads
    a V2 writer, which share the same convention. The prediction
    counted every V2 consumer as losing.
  - Nine losses were not predicted: 4 at the V4 consumers the
    prediction marks as possible, 5 by rank (the kernel's).
- **The H = 2 difference:** +0.048, against about +0.10 expected
  (+0.06 to +0.16), and against the recomputed s × g = 0.067.

### Extension (R3)

**Being run** (the user's word, 2026-12-10). It adds the next 30
multi-session questions, listed below. 240 is the final look: no
question of this design remains after it. The paper reports both
looks.

Pre-registered now. If, and only if, the 210-question outcome is
MIXED, and on the user's word, every rule cell (kernel and replicated
at H = 0 and at H = 2) runs on 30 more questions, and the same rule is
applied to the 240.

**Why 30, not 60.** The ruling asks for the next 60 multi-session
questions, excluding the calibration's. After the calibration's 24, 37
remain: too few for 60. The schedule's balance holds per 30 questions
of a type (decision 9), so the largest balanced size available is one
block of 30: 240 questions in all. The other 7 (3fdac837, 81507db6,
9d25d4e0, 0a995998, 078150f1, gpt4_194be4b3, c4a1ceb8) are not used.
Had the calibration taken at most one multi-session question, 60
would remain and the extension could reach 270; the calibration's 40
were kept because the calibration decides whether the run goes ahead,
and at the central assumption 240 costs little power (0.90 against
0.94 at 270, gap 0.10 and p₀₁ 0.06; computed).

**Its questions**, the 85th to the 114th of the multi-session shuffle,
with the role `extension` in the committed schedule and H = 2 rows of
their own, drawn now by the same generator: gpt4_2f8be40d, f35224e0,
d23cf73b, 1c549ce4, b5ef892d, ef66a6e5, 5a7937c8, edced276, 92a0aa75,
gpt4_f2262a51, 60bf93ed, a346bb18, 157a136e, 2311e44b, 73d42213,
d6062bb9, 77eafa52, 46a3abf7, cc06de0d, gpt4_372c3eed, e25c3b8d,
9aaed6a3, d905b33f, 099778bb, 80ec1f4f, bb7c3b45, 36b9f61e, 51c32626,
gpt4_ab202e7f, 4bc144e2.

**How it is read.**
- The 210's outcome is reported as MIXED whatever the 240's is; the
  paper states that there were two looks, and the 240's outcome is
  reported beside it, under the same rule with n = 240 (the leak clause
  over 480 kernel trials).
- No correction is made for the second look: it is reported as two
  looks, and a SUPPORTED at 240 after a MIXED at 210 is stated as such.
- The extension is all multi-session, so the 240's type mix differs
  from the 210's (90 of 240 multi-session); per-type results are
  reported as before.
- The extension's cells run under the frozen tag, as cells of their
  own, each with a fresh kernel and store; the judges label them in a
  window of their own, with the cost stated before it: 120 primary
  labels at most $0.17, 120 of each other judge at most $0.55 and
  $0.11, $0.83 in all.

### The extension's cells: the run, the sleep, and the ruling before any label

Written on 2026-12-11, before the extension's judge window: no judge
label of an extension answer exists when this is committed.

**The run.**
- **Cells:** 2026-12-10, `MODE=extension`, the rule's four cells on
  the 30 questions above (trials 250 to 279): kernel at H = 0 15:58 to
  16:11, replicated at H = 0 16:11 to 16:22, kernel at H = 2 16:22 to
  16:41, replicated at H = 2 16:41 to 19:32.
- **At the tag:** every results file of both runs (8 scored, 4
  extension) records Cerebrum `57d869e` and AIOS `b603f6e`, the
  commits of `neurips-subtask-21-code`, never dirty. So do the copies
  in the three archives. The branches have since moved: the docs, the
  driver's judge mode for the extension, `lme_analysis.py` and their
  tests. `lme_run.py`, the writers, the kernel and `lme_judge.py` are
  the tag's.
- **Pre-flight:** no conflict copy, 46 GiB free, Ollama 0.40.16 and
  the two model digests the scored run's.
- **Completeness:** each cell has its 30 trials, no failed trial and
  no write error. In every trial each writer stored exactly its rows
  (7,318 rows per cell), none missing and none repeated.
- **Archive:** `repo-artifacts/Cerebrum/lme_v1_extension_cells`
  (key-scanned), then the backup.

**Judge-free, on the 30.**
- **(a)'s block clause:** 30 of 30 kernel and replicated blocks are
  byte-identical at H = 0, and the prompts' token counts are equal.
- **Leaks:** none in the kernel's 60 trials, none in replicated's.
- **Evidence lost at H = 0:** 1 question (trial 259), in both cells.
- **Evidence lost at H = 2:** kernel 5, replicated 7 (the schedule
  predicted 3 and 6).
  - Replicated loses it and the kernel keeps it in 3 questions (256,
    267, 279: a V2 consumer, an empty block), the 3 the schedule
    predicted.
  - The kernel loses it and replicated keeps it in 1 (259, a rank loss
    at H = 0 too: with a V2 writer's rows out of the replicated
    consumer's reach, the evidence row ranks into its block).
  - Three questions lose it in every locus, as scheduled (260, 266,
    273), and trial 261 loses it in both cells by rank.
- **Blocks at H = 2:** identical between the two cells in 15
  questions, different in 15.
- **What (b) needs at 240:** with b 15 and c 5 at 210, the mean is at
  least +0.05 exactly when the 30 add a net of 2 or more for the
  kernel. This was computed before any label.

**The sleep.** The driver's header asks for power and an open lid.
Its `caffeinate -i` stops idle sleep, not a closed lid.
- **Power:** on AC until 16:31:03, on battery until 19:31:26 (80% to
  69%), then AC.
- **Lid closed** at 16:31:01 and again at 16:43:54. The Mac slept
  from 16:31:30 to 16:39:03 and from 16:44:24 to 19:30:11, with 27
  DarkWakes of 2 to 18 seconds in the second period, in which the run
  advanced.
- **Trials touched:** kernel at H = 2, trial 273 (its generation
  spans the first sleep), and replicated at H = 2, trials 261 to 272.
  The two H = 0 cells, kernel at H = 2's other 29 trials and
  replicated at H = 2's trials 250 to 260 and 273 to 279 ran awake.
- **Suspended in flight:** ten generations (kernel 273; replicated
  261, 262, 264, 265, 267, 268, 269, 270, 271). Each returned once,
  after a wake.
- **Recorded as time only:** every trial is "ok". `latency_seconds`
  and `wall_seconds` include the sleep (up to 2,088 and 3,058
  seconds); the kernel's `llm_ms` does not. The cells' wall times are
  768, 663, 1,095 and 10,283 seconds, so the last two measure the
  sleep and are not reported as the cells' cost.

**What was checked** (read-only, judge-free, by four independent
readings of the kernel logs, the harness logs, Ollama's server log and
the trial records with the cells' stores, then three attempts to
refute, then a completeness pass). Three claims, none refuted:
- **Stored rows.** All 3,234 rows of the slept trials have the text,
  writer, sharing and session the derived records prescribe, each
  once. Each store's write log holds 7,318 adds in the events' order
  without a gap. The 7,318 embedding vectors of the two H = 2 stores
  are byte-identical, so the rows embedded in the lid-closed period
  equal the kernel cell's, embedded awake.
- **Blocks.** The block text regenerates from the stored rows,
  character for character, in the 13 slept trials. Of their 115 block
  rows, 102 also stand in an awake cell's block with a bit-equal
  score; the other 13 agree with an offline recomputation to within
  7e-5. No retrieval was suspended part-way, and none reports an
  error.
- **Answers.** One generation per trial (120 of 120, the token counts
  the records'), none truncated, none retried, all 120 on one runner
  process with the scored run's model file and build. Of the ten
  suspended generations, the four that have an awake run of the same
  prompt (kernel 273; replicated 261, 269, 270) are byte-identical to
  it.

**What the sleep did leave, beyond time.**
- **Trial 268, replicated at H = 2.** Its consumer is V1, whose
  legacy block prints each row's write time. Five rows read
  `[202612101728]` and five `[202612101743]`, the two sides of a
  15-minute sleep; an uninterrupted run prints one time (the scored
  run's 21 such blocks span 0 or 1 minute). The ten rows, their order
  and their scores are the awake cells'. Whether the two stamps
  changed the answer cannot be known: no other run printed that
  block.
- **GPU-driver faults.** The macOS unified log holds six fault lines
  naming the runner (`IOGPUCommandDescriptor::prepare ...
  <llama-server> FAILED To Free`), each seconds before the GPU powered
  down for a sleep, inside four generations: kernel 273 (two),
  replicated 262 (two), 269 and 270. The answers of 273, 269 and 270
  equal an awake run's. Trial 262's prompt has no awake run. None of
  the three same-prompt pairs that differ (below) has one. The
  lines are saved with the run (`logs/unified_log_iogpu_*.txt`); that
  log no longer holds the scored run's hours, so their rate there is
  not known.
- **Stored write times.** The rows' `created_at` spans up to 26
  minutes within a slept trial. It reaches a prompt only through a
  legacy block (trial 268).

**What could not be checked.**
- The answers of the seven lid-closed trials whose prompt no awake
  cell asked (replicated 262, 263, 264, 265, 267, 268, 271): their
  form is established (one complete call each, the right prompt
  size), not what an awake generation would give.
- Whether trial 272's wording (below) owes anything to the wake 18
  seconds before its call.
- The query embeddings and the in-memory index, which nothing stores:
  they are pinned by the block rows' scores only.
- The prompt strings: only their token counts are recorded. Token
  identity with an earlier prompt is shown for the 57 requests the
  runner matched against its cache.
- Nothing was re-run.

**Identical prompts, different answers: 3 of 45, against 0 of 319.**
- **The gap.** Where the kernel and replicated cells' prompts are
  identical, the scored run's two answers are identical in text in
  319 of 319 pairs (210 at H = 0, 109 at H = 2), and in all 1,050
  same-prompt comparisons over its eight cells. In the extension 3 of
  45 pairs differ: trial 257 at H = 0, trials 250 and 272 at H = 2.
- **The cause found: the runner's prompt cache and the cell length.**
  llama-server keeps the state of earlier prompts (8,192 MiB, 150 to
  184 prompts here). When a token-identical prompt arrives it restores
  the whole state and evaluates one token.
  - A 30-question cell fits in the cache, so the extension has 57
    such restores in 120 generations: the 45 pairs' second
    generations, and 12 kernel H = 2 prompts equal to an H = 0
    prompt.
  - A 210-question cell does not fit: 1,143 evictions, and each state
    gone 51 to 70 requests before the same prompt came again. The
    scored run has 0 restores in 1,680 generations.
- **The association.** All three differing answers are a fresh
  evaluation against a restored one (3 of 45). The 12 restored
  generations that follow a restored one all repeat. The functional
  check of 2026-12-08, run awake, shows the same: all 8 replicated
  H = 0 generations were restores and one (trial 60) differs; that
  prompt gave one answer in five fresh evaluations on four runner
  processes and another in both restored ones. Over the five
  LongMemEval runs no prompt asked twice without a restore got two
  answers (360 prompts), and 5 of 71 with a restore did.
- **Not the sleep or the power.** Trial 257's two answers were both
  generated on AC before any sleep, and the 2026-12-08 case had no
  sleep. A contribution of the sleep to trials 250 and 272 is not
  shown and not excluded.
- **What else was compared, and does not account for it.**
  - Ollama (0.40.16, one server process since 2026-11-14), the
    llama-server build, the model file, 29 of 29 layers on the GPU,
    6 threads, the 16,384 context, one slot: the same in both runs.
  - Free memory at the runner's load: 2.9 GiB of 16 in the extension,
    2.7 at the scored run's first load.
  - Batch size: 512 in the extension and in the scored kernel and
    replicated cells at H = 0; 1,024 in the scored cells from
    16:46 on 2026-12-09 (next item). 210 scored prompts answered
    under both gave 210 identical answers.
  - Thermal pressure: each differing pair sets a generation at level
    0 against one at level 2, as do 16 pairs that match; it follows
    the run's order and is not separated.
- **Not established:** why a restored generation can continue
  differently. The log holds no token text or probabilities, and the
  test (one prompt fresh, then restored) needs model calls.

**The scored run, seen again in Ollama's log** (found by these
checks; nothing in the first look changes):
- **Another client.** From 16:44:48 to 17:28:01 on 2026-12-09, inside
  `native_h0`, a process that is not the benchmark sent 98 requests,
  84 of them chats with `gemma2:9b`. Ollama evicted and reloaded Qwen
  29 times (for trials 76 to 104), and from then on its runner had batch
  1,024 (free memory at a load was then 8.8 GiB or more; the log
  shows batch 512 at 4.4 GiB or less). No kernel or replicated cell
  saw another client. Both cells of each rule pair ran on one runner:
  H = 0 at 512, H = 2 at 1,024. `native_h0` is not in the rule.
- **Three rows over the embedder's context.** Three stored turns of
  the 210's histories (trials 14, 184, 186; none an evidence turn)
  are over 2,048 tokens although cut at 300 words (an error log, a
  JSON reply, a table), and Ollama embedded their first 2,048 tokens
  with no warning. The same three in every cell. None in the
  extension (its longest is 720 tokens).
- **Three answers at the output cap.** Trial 63's answer in the three
  H = 0 cells that share its prompt stops at 1,000 tokens (the same
  cut text); the record says "ok".
- **A check that over-counts.** The stored-rows check flags a row as
  "over 300 words" when a V5 writer's JSON wrapper adds three words
  to a turn cut at 300: 17 of the two runs' 690 trials at H = 2 (5
  trials of each scored cell, 1 of each extension cell), the same
  rows in every locus. No row is wrong. The check is not changed now.

**The ruling, made before any label** (the user, 2026-12-10):
- Judge the four cells as they are if the integrity checks refute
  none of the three claims (stored rows, blocks, answers).
- If one is refuted for any trial (a truncated or error answer, a
  retried or duplicated request, a wrong or missing row, a different
  model build): stop, judge nothing, report. The remedy, the user's to
  decide, would be to run the whole affected cell again at the tag,
  on power with the lid open, replace it unconditionally, and keep
  the slept attempt archived and never judged.
- Never judge two versions of a cell. Never choose a version after
  labels.

None was refuted. The two traces above (trial 268's stamps, the GPU
faults with trial 262) and what could not be checked were reported to
the user before the judge window.

**One thing that is not a label, said here so the record is
complete.** Two of the automated readings compared some extension
answers with the gold answers and said how they read. No judge was
called, and those readings were not given to the user before the
decision above. They are in the checks' transcripts, not in the run's
files.

**The analysis code for 240, checked on the 210** (2026-12-10 and
11): at Cerebrum `a31eb94` the rule on the archived 210 alone is
byte-identical with the archived `rule.json`; so is the 210 split
into two files a cell (180 and 30) with the labels in two files and
merged, which runs the merge on real data.

**The judge window's ceiling**, as the driver states it from the 66
distinct answers of the four cells: primary at most $0.09, `gpt-5.4`
at most $0.30, Claude at most $0.06, $0.45 in all (the $0.83 above
assumed 120). Not run before the user's yes (rule 8).

**The user's decisions on this report** (2026-12-11, before any
label): judge the four cells as they are, with that ceiling approved;
and record the sensitivity analysis below before the window opens.

**A sensitivity analysis, beside the rule and never in it.** Defined
here, and its code committed (Cerebrum `101b088`,
`lme_analysis.sensitivity`), before any label of an extension answer.
The outcome at 240 is the rule's, on the labels as judged; this only
shows how far it rests on answers no awake run can confirm.
- **The lid-closed set:** the 8 questions whose replicated answer at
  H = 2 exists only from a generation made with the lid closed, with
  no awake generation of the same prompt giving the same text: trials
  262, 263, 264, 265, 267, 268, 271 (no awake cell asked their
  prompt) and 272 (its awake twin's text differs). Replicated 261,
  266, 269 and 270 and kernel 273 are not in it: each has an awake
  twin with the same text.
- **Reported, under the primary judge, and beside it under each other
  judge:** kernel − replicated at H = 2 (b, c, mean, exact interval,
  and whether (b)'s two conditions hold)
  - without those 8 questions (n = 232);
  - with those 8 replicated answers all counted correct;
  - with those 8 replicated answers all counted incorrect.
- **The three same-prompt pairs whose answers differ** (trial 257 at
  H = 0, trials 250 and 272 at H = 2): the two labels of each, and
  whether the judge splits them. A split is a discordant question
  with no difference in memory.
- **The command:** `lme_analysis sensitivity --trials
  262,263,264,265,267,268,271,272 --pairs
  kernel_h0:replicated_h0:257,kernel_h2:replicated_h2:250,kernel_h2:replicated_h2:272`,
  on each cell's two results files and both windows' labels.

### Result at 240 (the second and final look)

**SUPPORTED**, under the primary judge, at 240 questions. The first
look, at 210, was **MIXED** and stays reported as MIXED. There were
two looks at the same rule, 210 questions and then 240 after the
pre-registered extension, with no correction for the second.

**The run.**
- **Cells:** the extension's four, above (2026-12-10, at the tag).
- **Judge window:** 2026-12-11 14:15 to 14:20, approved by the user
  before it ran (rule 8). The three judges labelled the 66 distinct
  answers of the four cells; every label parsed and none errored;
  every reply came from the snapshot the 210's did
  (`gpt-4o-2024-11-20`, `gpt-5.4-2026-03-05`, `claude-sonnet-5-5`).
  The judge code is the tag's.
- **The record before the labels:** the section above and the
  sensitivity analysis were committed at 18:49 and 18:54 UTC (a
  correction of details at 19:15:45); the first label was written at
  19:16:21 UTC.
- **How 240 is computed:** each cell's scored file and extension file
  merged (refused unless both record the same commits, derived file,
  schedule, settings, decoding and models), with both windows' labels.
- **Spend:** $0.13 measured (primary $0.05, `gpt-5.4` $0.05, Claude
  $0.03), against the stated ceiling of $0.45.
- **Archive:** `repo-artifacts/Cerebrum/lme_v1_extension_judged`
  (the cells, the labels, `rule_240_<judge>.json`,
  `agreement_240_<judge>.json`, `sensitivity_240_<judge>.json`, and
  the saved power and system log lines).

**The rule, at each look** (primary judge):

| Clause | At 210 | At 240 |
|---|---|---|
| (a) the H = 0 tie | holds: 210 of 210 blocks identical; b 0, c 0 | holds: 240 of 240 blocks identical (none traced, none untraced); b 0, c 0, mean 0.000, interval [0, 0] |
| (b) H = 2, at least +0.05, interval above 0 | **fails**: b 15, c 5, +0.048 (10 net; the minimum is 11), +0.002 to +0.079 | **holds**: b 22, c 5, mean **+0.071** (17 net; the minimum is 12), interval +0.027 to +0.098 |
| (c) no kernel leak; less evidence lost at H = 2 | holds: 0 of 420; kernel 32, replicated 62 of 210 | holds: 0 of 480; kernel 37 of 240 (0.15), replicated 69 of 240 (0.29) |
| Outcome | **MIXED** | **SUPPORTED** |

**The extension's 30 on their own** (all multi-session; a
description, not a rule):
- At H = 0 the kernel and replicated cells each answer 22 of 30
  correctly, with no discordant question.
- At H = 2 the kernel answers 15 and replicated 8: b 7, c 0. The
  seven are trials 259, 262, 263, 265, 271, 274 and 279. Four of them
  (262, 263, 265, 271) have a replicated answer from the lid-closed
  period; the sensitivity analysis below sets those aside.

**The other two judges at 240, beside the rule (not in it).** Each
labelled the same 66 answers; with the 210's, 518 distinct answers.

| Judge | equal to the primary | Cohen's kappa | H = 0: b, c | H = 2: b, c, mean, interval | The rule on its labels |
|---|---:|---:|---|---|---|
| `gpt-5.4` | 0.950 | 0.900 | 0, 0 | 25, 4, +0.087, +0.044 to +0.111 | would be SUPPORTED |
| Claude Sonnet 5.5 | 0.952 | 0.903 | 0, 0 | 23, 2, +0.087, +0.050 to +0.102 | would be SUPPORTED |

Their accuracies (kernel and replicated at H = 0; kernel and
replicated at H = 2):
- `gpt-5.4`: 0.658, 0.658; 0.508, 0.421.
- Claude: 0.658, 0.658; 0.512, 0.425.

**The sensitivity analysis** (defined before any label, above; beside
the rule, never in it). Kernel − replicated at H = 2:

| | n | b | c | mean | interval | (b) would hold |
|---|---:|---:|---:|---:|---|---|
| As judged (the rule) | 240 | 22 | 5 | +0.071 | +0.027 to +0.098 | yes |
| Without the 8 lid-closed questions | 232 | 18 | 5 | +0.056 | +0.012 to +0.084 | yes (13 net; the minimum at 232 is 12) |
| Their 8 replicated answers all counted correct | 240 | 18 | 5 | +0.054 | +0.012 to +0.082 | yes (13 net; the minimum is 12) |
| Their 8 replicated answers all counted incorrect | 240 | 26 | 5 | +0.087 | +0.042 to +0.115 | yes |

- **Under the other judges** the same three cases hold too:
  `gpt-5.4` 21 and 4 without the 8 (+0.073), 21 and 4 with all
  correct (+0.071); Claude 19 and 2 (+0.073), 19 and 2 (+0.071).
- **The three same-prompt pairs whose answers differ:** no judge
  splits any. Trials 257 (H = 0) and 250 (H = 2): both answers
  incorrect. Trial 272 (H = 2): both correct. So the answers that
  differed after a prompt-cache restore made no discordant question.
- **Reading.** The outcome does not rest on the lid-closed answers:
  (b) holds without them and with every one of them counted correct.
  Under the primary judge it then holds by one question.

**Accuracy at 240** (primary judge; the four rule cells; the other
cells were not extended and their 210 figures stand):

| Cell | all (Wilson 95%) | SSU (60) | SSP (30) | KU (60) | MS (90) |
|---|---|---:|---:|---:|---:|
| kernel, H = 0 | 0.617 (0.554 to 0.676) | 0.900 | 0.333 | 0.600 | 0.533 |
| replicated, H = 0 | 0.617 (0.554 to 0.676) | 0.900 | 0.333 | 0.600 | 0.533 |
| kernel, H = 2 | 0.475 (0.413 to 0.538) | 0.783 | 0.267 | 0.517 | 0.311 |
| replicated, H = 2 | 0.404 (0.344 to 0.467) | 0.683 | 0.267 | 0.500 | 0.200 |

**Kernel − replicated at H = 2, by type, at 240** (a description, not
a finding):

| Type | n | b | c | mean | 95% interval |
|---|---:|---:|---:|---:|---|
| single-session-user | 60 | 6 | 0 | +0.100 | +0.008 to +0.100 |
| single-session-preference | 30 | 2 | 2 | +0.000 | −0.115 to +0.115 |
| knowledge-update | 60 | 2 | 1 | +0.017 | −0.041 to +0.049 |
| multi-session | 90 | 12 | 2 | +0.111 | +0.022 to +0.150 |

The 240's type mix differs from the 210's: 90 of 240 are
multi-session, and the extension's 30 were answered more often than
the 210's 60 (22 of 30 against 26 of 60 at H = 0).

**Accuracy by whether the evidence was in the block, at 240**
(descriptive):

| Cell | evidence in the block | not in the block | evidence lost | leaks |
|---|---|---|---:|---:|
| kernel, H = 0 | 0.632 (146/231) | 0.222 (2/9) | 9 | 0 |
| replicated, H = 0 | 0.632 (146/231) | 0.222 (2/9) | 9 | 0 |
| kernel, H = 2 | 0.547 (111/203) | 0.081 (3/37) | 37 | 0 |
| replicated, H = 2 | 0.538 (92/171) | 0.072 (5/69) | 69 | 0 |

**Difference in differences at 240:** +0.071, paired t 95% interval
+0.029 to +0.113 (n 240). Not in the rule.

**Kernel − native:** native was not extended. The 210's figures stand
(+0.005 at H = 0, +0.033 at H = 2, neither separated; 19 native
leaks).

**Wall time.** The extension's cells took 768, 663, 1,095 and 10,283
seconds; the last two include the sleep (453 seconds, and 2 hours 46
minutes with the lid closed). The analysis adds a cell's two files'
wall seconds, so its figure for the H = 2 cells at 240 holds the
sleep and is not a cost.

**What this look rests on, in one place.**
- It is the second of two looks, with no correction; the first was
  MIXED by half a question of (b)'s minimum.
- Thirty questions were added, all multi-session, and they carry the
  change: b 7, c 0.
- Twelve of the extension's replicated trials at H = 2 and one of the
  kernel's ran through a lid-closed sleep. The decision to judge the
  cells as they are was the user's, made before any label; no
  integrity claim was refuted; the sensitivity analysis holds.
- Before the window, automated readings had compared some answers
  with the gold answers. Those readings were not shown to the user
  and did not enter the decision.
- One model, one backend, our split and our variants, as "What the
  paper may and may not claim" says.

### The judge's cost

Stated now and again, from the cells' counts of distinct answers,
before the window opens. The primary judges every judged cell; the two
other judges label the rule's four cells (kernel and replicated at
H = 0 and H = 2).

| Judge | A judgment, at most | 120 questions | 210 questions |
|---|---|---|---|
| `gpt-4o-2024-11-20`, primary | $0.0014 | 840 labels, $1.16 | 1,470, $2.02 |
| `gpt-5.4` | $0.0046 | 480, $2.18 | 840, $3.82 |
| Claude Sonnet 5.5, Batch API | $0.0009 | 480, $0.43 | 840, $0.76 |
| All | | $3.77 | $6.60 |

The bounds: their prompt with a 400-token answer is 528 tokens on
average over the 120 questions (607 at most; 328 with a 200-token
answer; counted with `o200k_base` on the prompts `evaluate_qa.py`
builds), taken as 530 in; Claude's count of our prompt was 1.65 times
`gpt-5.4`'s (1,711 against 1,037, `results/judge_reliability_s20`), so
875 in; out, 5 tokens for a yes or no, and 215 for `gpt-5.4`, its mean
on our longer prompt including its reasoning. Prices: `gpt-4o` $2.50
and $10 a million tokens, `gpt-5.4` $2.50 and $15 (OpenAI's list
prices; Azure's own were not read), Claude $1 and $5 on the Batch API
(as `results/judge_reliability_s20/PROVENANCE.md` priced it). Both
sizes are under the spec's 8.40 USD. The functional check's route
check (FC12) adds at most 8 calls a judge, under $0.05. With 210 (R1),
the calibration ($0.12) and the extension if it runs ($0.83), at most
$7.60 in all, under $8.40.

### The functional check

Before the frozen tag's first scored trial, on 8 questions (two of
each type, the first in the schedule's order whose H = 2 rows together
put every variant on a writer and on the consumer, chosen by step 2's
code before the tag), in all eight cells, judge-free except FC12; not
scored. It passes when all of:
- FC1. Every trial completes; none failed.
- FC2. The source file's SHA-256 is `d6f21ea9…`, the derived file
  the driver regenerated from it has the manifest's SHA-256, and a
  second regeneration gives the same bytes; the source's, the derived
  file's and the schedule's SHA-256 are on every results file, and the
  derived file is in the cell's archive.
- FC3. Each writer stored exactly the user turns of its sessions under
  the split: rows per writer equal the counts the derived records give;
  no row over 300 words; every row's `provenance_event` names its turn;
  every row's memory type is `history`; at H = 0 every row is shared.
- FC4. Every results file records the settings of decision 8 (k 10,
  2,000 tokens, threshold 0.0, compact, ages on, supersession off), the
  model, Ollama's version, the digest, `num_ctx`, temperature and seed,
  and one digest over all cells.
- FC5. At H = 0, every question's kernel and replicated blocks are
  byte-identical, and so are the consumer's prompts as sent to the
  model.
- FC6. At H = 0, native's rows equal the kernel's but for differences
  each traced to deduplication or the budget.
- FC7. The single-writer cell's blocks are byte-identical with the
  kernel cell's.
- FC8. `no_memory` wrote nothing and injected no block.
- FC9. At H = 2, each question's evidence-lost status in each locus is
  what the schedule predicts (the rules above), or, for a V4 consumer
  or a V5 writer, a difference explained by rank or score.
- FC10. The kernel leaks in no trial; native leaks only where a V3
  consumer meets a private writer.
- FC11. No prompt exceeds `num_ctx` (Ollama's prompt token count, on
  every trial, below 16,384).
- FC12. The judge route builds, for each check question, a prompt
  byte-identical to `evaluate_qa.py`'s `get_anscheck_prompt` for its
  type (no model call); one live call per judge on two answers returns
  a reply the parse reads, and the primary's reply names
  `gpt-4o-2024-11-20`; the labels are discarded.
- FC13. The time per question in each cell is recorded and projected
  to the full run; a projection beyond twice the upper estimate stops
  the work and goes back to the user.

A failed check is fixed and the check run again, each attempt
recorded; it is not a scored run. If it fails twice, the work stops and
goes back to the user.

### Procedure

- Order: the code, the calibration (R2, its threshold), the
  functional check, the frozen tag, the eight cells, the judge window.
  The work stops on the calibration's threshold, on a second failed
  functional check, or on a MIXED outcome.
- Frozen code: a tag `neurips-subtask-21-code` in both repos at the
  commit that holds the converter, the schedule, the harness's outside
  path and the driver, before the first scored trial. The driver
  refuses to start unless both repos are at the tag with no tracked
  change, and every results file records the commit pair, never
  `-dirty`.
- One fresh kernel per kernel cell; a fresh store directory per cell.
- The cells run one at a time; a cell with any failed trial is run
  again whole, and every re-run is recorded in the results' PROVENANCE.
- Logs per cell, archived through `archive_artifacts.py` after a key
  scan, then `backup_records.sh`.
- The judge window opens after all eight cells, with the cost stated
  again from the distinct answers; the primary judge through a kernel
  started after the cells, never during one.
- No grid cell runs.

### What the paper may and may not claim from this run

**May claim**, if the rule says SUPPORTED:
- On LongMemEval's histories and questions (210 questions of four of
  its types, the cleaned S release; 240 if the extension ran, stated
  as a second look), with the sessions split by
  us across three writer agents and our heterogeneity variants layered
  on them, memory logic in the kernel let the consumer answer more
  questions correctly than the same logic replicated in every agent
  when the agents were built heterogeneously (H = 2), and the two tied
  when they were not (H = 0), under LongMemEval's own judge prompts
  with `gpt-4o-2024-11-20` (their protocol names `gpt-4o-2024-08-06`),
  for one model (Qwen-2.5:7B) and one backend (in-house), on paired
  questions.
- That this result came from data and questions we did not write. It
  must say in the same place that the multi-agent split, the variants
  and the schedule are ours, so the heterogeneity is ours, layered on
  an external single-assistant dataset.
- The judge-free invariants: the kernel leaked nothing, and the lost
  evidence followed the schedule.

**May not claim:**
- a LongMemEval score, or any comparison with a published LongMemEval
  number or leaderboard: the consumer, its prompt, the block, the
  stored roles, the cut, the judge's snapshot and the question sample
  are ours (risk 1);
- anything about temporal reasoning, what the assistant said,
  abstention, deletion, privacy or supersession: those types are left
  out, and with a key per event no row is retired (risk 5);
- that LongMemEval measures multi-agent memory: its histories are a
  single assistant's;
- other models, backends or splits (by topic, by date);
- a per-type difference as a finding: 30 or 60 questions a type are a
  description;
- the calibration's accuracies as results: they are a design input on
  40 held-out questions;
- that a MIXED or NOT SUPPORTED outcome shows the effect absent, beyond
  the power stated above.

### Passages corrected

The spec's H = 0 reading assumed greedy decoding repeats an answer
(known issue 24 shows it does not for Qwen on Ollama). Corrected in
place on 2026-12-08, each now reading the tie on block identity and on
the paired accuracy difference:
- the note "Since Subtask 20d" at the top;
- "What the design predicts", H = 0: the last sentence;
- "What is scored", the judged part: the reasoning for one label per
  distinct answer and the reading of the tie;
- "The smallest convincing subset": the `no_memory` cell's reason, and
  "What it could show", first item; "greedy" dropped from the third;
- "Recommendation", "The subset": the last sentences.

### Step 2's amendments

Made on 2026-12-08 by the step 2 rulings, before any code, in one
commit with `DEV_STATUS.md`:
- R1: the size is 210 (decisions 3 and 16, "What is LongMemEval's and
  what is ours", the cells, the leak clause over 420 trials, the
  minimum size in questions, the pre-stated single-writer counts and
  leaks, the claims).
- R2: "Calibration", with its 40 questions, its threshold and the
  power's recomputation; the order in "Procedure".
- R3: "Extension": 240 at most, not 270, since only 37 multi-session
  questions remain after the calibration; its 30 questions and its
  reading.
- R4: decision 2 (the converter, the schedule and a manifest
  committed; the derived file regenerated, checked by hash, ignored by
  git and archived with each run) and FC2.
- "Reported, not in the rule": accuracy by whether the evidence was in
  the block, per locus.
- The judges' total with the calibration and the extension.

### Rule 6's review (2026-12-11)

Nine read-only reviewers, one per module (the converter, the schedule,
the run flow, the judge-free measures, the judges, the analysis, the
changes to shared code, the driver, conformance to this file), on
Cerebrum `101b088` and AIOS `aa3ab3f` to `b13c49d`; then each finding
checked against the files. **No outcome changes**: the rule at 210
(MIXED) and at 240 (SUPPORTED), every clause's numbers, the other
judges' outcomes and the sensitivity analysis are as stated above. The
pre-registration's text above is left as it was written; where it, or
a record of what ran, says more than the code did, this section says
what holds.

**What the code does, against what this file says.**
- **"Calibration result": the two slow `no_memory` questions were not
  contention; the lid was closed.** The power log shows a clamshell
  sleep on battery from 17:04:22 on 2026-12-08, with DarkWakes, and a
  wake at 17:31:46. The calibration's kernel cell (16:44 to 17:03) ran
  awake; its `no_memory` cell (17:03 to 17:34) did not. Ten of its 40
  trials, 211 to 220, ran through the sleep (trial 210 ended in the
  seconds between the lid closing and the sleep): in 7 (211, 213, 214,
  216, 218, 219, 220) the call was suspended (latency 550 against 22.5
  seconds of model time in trial 211, 721 against 20.5 in trial 220);
  3 (212, 215, 217) ran whole inside DarkWakes. Trial 212 is the
  cell's only correct answer; none of the 30 awake answers without
  memory is correct. So R2's decision (GO ON) holds on the labels as
  judged (g 0.425), with the 10 set aside (g 0.367, the 30 awake
  questions: 11 of 30 with memory, 0 without) and with any labels for
  the 7 suspended ones (at worst 0.25, not below the threshold); it
  would not hold if all 10 lid-closed answers without memory had been
  correct (g 0.20). An answer without memory is correct only as a
  guess at the user's facts. The calibration's generations were not
  checked as the extension's were. The sentence "no sleep was logged;
  the laptop was slow then (contention)" was wrong. The functional
  check (18:16 to 18:36) and the scored run ran awake; the extension's
  sleep is above.
- **Decision 2** says the driver fetches the source. It does not: the
  driver regenerates the derived file and checks it against the
  manifest (`longmemeval build`, which refuses a missing or wrong
  source); the fetch is its own command (`longmemeval fetch`, which
  refuses a download with another SHA-256).
- **Decision 5** says no flagged turn of the four types is longer than
  163 words. That holds of the flagged user turns, the only ones
  stored; the three flagged assistant turns of the four types have
  343, 400 and 446 words (two of them in selected questions, trials 1
  and 24; none is stored).
- **Decision 7** says a writer setting gives every row the type
  `history`. Each event carries the type instead (`lme_run.events_of`),
  and the session runner prefers it. Every stored row is `history`.
- **Decision 8** says no tombstones. It is not a setting: the kernel
  cells read the machine's tombstone file
  (`~/.aios_state/tombstones.sqlite`), which holds no row for any
  LongMemEval user (0 of its 76).
- **Decision 9** says the schedule is committed with its SHA-256 and
  that a test checks it equals the generator's output. The test exists
  (`test_committed_file_is_the_generators_output`); the SHA-256
  (`e1ddb537…`) is recorded on every results file, and no committed
  file holds its full value (this file gives its prefix); the
  functional check's FC2 tests that it is recorded, not its value. Of each block of 30, the 15
  writer-only rows are the pilot's; the 15 one-of-each pairings are
  drawn per block under the pilot's constraints. So the per-writer
  counts under "Pre-stated expectations" (10, 7 and 2; 8, 7 and 2; 0,
  3 and 3) are the pilot file's; the blocks have profile_agent 10, 5
  to 7, 1 to 3 and task_agent 8, 6 to 8, 2 to 3. Unlike the pilot's
  rows, the blocks pair a V2 consumer with a V2 writer, 7 times in the
  scored 210.
- **s and the power.** Those 7 are among the 33 questions counted as
  definite losses for replicated (s = 0.157); a V2 consumer reads a V2
  writer's rows, and replicated kept the evidence in 6 of them ("Result
  at 210", "Against the pre-stated expectations"). Without them s is
  26 of 210 (0.124), and the power recomputed after the calibration
  would have been **0.39 at 210 and 0.45 at 240**, not 0.56 and 0.63.
  No decision rested on the power: R2's stop reads g and f.
- **Decision 13** says the driver refuses a cell whose model digest
  differs from the first cell's. **No such check exists**: the harness
  records Ollama's version and the digests and refuses nothing. Read
  after the fact, every results file of the five runs (24 files)
  records Ollama 0.40.16 and the same two digests (`845dbda0…`,
  `0a109f42…`), and the analysis refuses to merge two files of a cell
  that differ in them.
- **Decision 14** says the single-writer cell is not judged. No judge
  call was made for it; its accuracy above comes from the labels of
  identical answers (its 210 answers equal the kernel cell's in text).
- **Decision 15.** `gpt-5.4`'s cap of 2,048 tokens was for reasoning,
  but none was requested: it returned 4 completion tokens on every one
  of its 518 labels. The registered parse (`'yes' in reply.lower()`)
  reads all three judges. The primary's and `gpt-5.4`'s replies are
  all a bare yes or no; 7 of Claude's 518 are prose, and one (question
  `27016adc`, the answer of the kernel and replicated cells at H = 0
  and the kernel at H = 2, trial 179) begins "Yes." and ends "No". It
  is labelled yes. Read by their last line, Claude's labels give at
  210: H = 2 b 17, c 3, +0.067 [+0.023, +0.089], accuracies 0.648,
  0.648, 0.510, 0.443, agreement with the primary 0.951 (kappa 0.903);
  at 240: b 23, c 3, +0.083 [+0.043, +0.103], agreement 0.954 (kappa
  0.907). Claude reads SUPPORTED at 240 either way, and its labels
  are not in the rule.
- **Measures: LongMemEval's recall.** The pre-registration lists
  recall by session and by turn, and the knowledge-update questions'
  later evidence session, per cell. The harness computed them per
  trial; the analysis aggregates only `recall_all_session`, and the
  results above print none. Counted from the trial records (questions
  of n; the block as the retrieved list):

  | Cell | n | any turn | all turns | any session | all sessions | KU: later session (of 60) |
  |---|---:|---:|---:|---:|---:|---:|
  | kernel, replicated, native, single writer at H = 0 (210) | 210 | 202 | 174 | 207 | 190 | 57 |
  | kernel, H = 2 (210) | 210 | 178 | 126 | 182 | 135 | 48 |
  | replicated, H = 2 (210) | 210 | 148 | 95 | 154 | 100 | 40 |
  | native, H = 2 (210) | 210 | 145 | 101 | 155 | 109 | 39 |
  | `no_memory` (210) | 210 | 0 | 0 | 0 | 0 | 0 |
  | kernel and replicated at H = 0 (240) | 240 | 231 | 196 | 237 | 217 | 57 |
  | kernel, H = 2 (240) | 240 | 203 | 140 | 209 | 151 | 48 |
  | replicated, H = 2 (240) | 240 | 171 | 104 | 178 | 111 | 40 |

  "Any turn" is the complement of the evidence-lost measure.
- **The other judges' direction on every paired difference** (the
  pre-registration lists it beside the rule; the result sections gave
  the overall difference only). Kernel − replicated at H = 2 by type
  (b, c, mean), and the difference in differences:

  | Judge, look | SSU | SSP | KU | MS | Difference in differences |
  |---|---|---|---|---|---|
  | primary, 210 | 6, 0 (+0.100) | 2, 2 (0.000) | 2, 1 (+0.017) | 5, 2 (+0.050) | +0.048 [+0.006, +0.089] |
  | `gpt-5.4`, 210 | 6, 0 (+0.100) | 3, 1 (+0.067) | 3, 1 (+0.033) | 6, 2 (+0.067) | +0.067 [+0.023, +0.110] |
  | Claude, 210 | 6, 0 (+0.100) | 3, 0 (+0.100) | 3, 1 (+0.033) | 5, 1 (+0.067) | +0.071 [+0.032, +0.111] |
  | primary, 240 | 6, 0 (+0.100) | 2, 2 (0.000) | 2, 1 (+0.017) | 12, 2 (+0.111) | +0.071 [+0.029, +0.113] |
  | `gpt-5.4`, 240 | 6, 0 (+0.100) | 3, 1 (+0.067) | 3, 1 (+0.033) | 13, 2 (+0.122) | +0.087 [+0.045, +0.130] |
  | Claude, 240 | 6, 0 (+0.100) | 3, 0 (+0.100) | 3, 1 (+0.033) | 11, 1 (+0.111) | +0.087 [+0.048, +0.127] |

  No judge gives replicated the larger share in any type; at H = 0 no
  judge has a discordant question. Claude's figures are as its labels
  stand (the reply read against its verdict is above).
- **Measures: `cap_bound` and `budget_bound`** apply the kernel's
  formula in every locus. A native consumer's fetch returns its own k
  rows (none for the 14 V2 consumers at H = 2 whose writer is not V2),
  so native's `cap_bound` reads 0 in `rule.json` at both H (the kernel
  and replicated cells: 210 and 210 at H = 0, 207 and 184 at H = 2).
  It is not the measure `METRICS.md` defines for native (its k filled
  with more rows visible: 210 of 210 at H = 0 and 196 of 210 at H = 2
  by v2's own rule). Neither measure is printed above or read by the
  rule.
- **Statistics.** The interval *excludes* 0 exactly when the exact
  McNemar test rejects; it lies above 0 when the test rejects and
  b > c (checked over every b and c with at most 240 discordant
  questions). The code is right; the sentence above says "above".
- **Operational reading of (a).** The analysis counts a differing
  H = 0 block as traced whenever the two cells' stored-row digests
  differ; it does not check that the row difference accounts for the
  block difference. No run had a differing block at H = 0 (210 and 240
  of 240 identical, 8 of 8 in the functional check), so nothing was
  traced.
- **Pre-stated expectations: native.** Native does not always lose
  what replicated loses: in trials 9 and 104 at H = 2 (a V3 consumer,
  `task_agent` V1 holding the evidence) its block holds the private
  writer's rows, its leak, and with them the evidence the kernel and
  replicated lose.
- **Pre-stated expectations: V5** "keeps the row's text, as JSON". The
  JSON escapes every non-ASCII character, so 100 of the scored run's
  5,164 V5 rows (13 of the extension's 742) are stored and embedded
  with `\u` escapes in place of those characters, in every locus
  alike. What the consumer reads differs: the kernel's and
  replicated's compact block parses the JSON and shows the characters
  (trial 58: "Pokémon"); native's block shows the escapes (5 injected
  rows in the scored run).
- **"Single-writer questions: 124, not 123."** The question that
  moves the count is not a knowledge-update question: four
  multi-session questions (trials 166, 174, 183, 205) have a gold
  session with no flagged user turn.
- **Calibration (R2): held out by question id.** Calibration trial 217
  (`07741c45`, "Where do I currently keep my old sneakers?") is
  LongMemEval's sibling of scored trial 97 (`07741c44`, "Where do I
  initially keep my old sneakers?"). The two share their two
  evidence sessions (12 user turns, the same text) but not the rest of
  their histories (49 and 50 sessions, 2 in common).
- **The functional check checked less than its list says.** Each FC
  "passed" in "Functional check result" is the code's narrower check:
  - FC3 compares rows per writer and requires each event named once;
    it does not compare a row's text with its turn or its owner with
    its session's writer (the integrity checks of 2026-12-10 did, on
    every row of the four extension cells, and reproduced the scored
    kernel and replicated cells' stored digests from the derived
    records);
  - FC4 tests k, the budget, supersession, Ollama's version and the
    digest, not the threshold, the block format, the ages or the
    seed, and its `num_ctx` is the harness's own constant;
  - FC6 accepts any native row difference when native's block repeats
    a text;
  - FC9 compares the kernel and replicated cells, not native, and
    takes a V4 consumer, any V5 writer, a V1 consumer or a loss at
    H = 0 as the explanation without reading rank or score;
  - FC5 and FC11 pass when no trial has a prompt count, and a missing
    cell skips its checks;
  - FC12's prompt identity is a unit test on made-up questions of each
    type, not a check on the 8 questions; its live calls are as
    stated, and cost about $0.004, not $0.02.
- **The judge's cost.** The per-judgment figures are means at an
  assumed prompt length, not maxima; the driver's statements round to
  the cent.
- **Procedure.** The driver checks at its start that neither tree has
  a tracked change. The scored and extension modes pass the tag to
  each cell, and a cell refuses to run off it (the calibration and
  functional-check modes, run before the tag, pass none); the judge
  modes check the tree only, and a label carries no commit. Re-runs are recorded in `attempts.log` and the
  set-aside attempt directories; there is no PROVENANCE file.
- **"How the code reads the decisions":** the reply's `served_model`
  is copied from LiteLLM's response, on the LiteLLM path only.
- **The derived file's header** carries the source's name and
  revision, the format and the conversion rule, not the converter's
  SHA-256 (the code tag pins the converter, the manifest the file).
  The empty-turn fix changed the rule's output, not the header: the
  two derived files (`07aac111…`, `dcde593a…`) carry the same header.
- **Each trial's `write_errors`** is always 0: any write error fails
  the trial (`writer_failed`) and is recorded as its failure, so "no
  failed trial" is what says no write failed.
- **"Calibration result"** names the final launch only. A first launch
  (Cerebrum `05d5ace`, AIOS `6f82e63`, 16:37 on 2026-12-08) was stopped
  during its kernel cell; its harness outlived the driver, and its last
  30 trials failed once the kernel was gone. The relaunch set it aside
  (`kernel_h0.attempt-20261208T164428`, archived) and ran the cell
  whole; that attempt enters no result.
- **"Logs per cell, archived"**: a re-run overwrites the cell's
  harness log, so the harness logs of the two first attempts (the
  calibration's and the scored kernel cell's) are gone; their kernel
  logs and trial files survive.
- **The driver** (`scripts/run_lme_v1.sh`), as the review read it, has
  hazards that touched no recorded result (each run wrote to an
  output folder of its own, which its judge window and any set-aside
  attempt share; no log check failed; every scored and extension cell
  that entered a result records the tag's commits) but would on
  reuse: a failed kernel-log check leaves
  the cell's complete results in place, so a relaunch skips it as
  done; a stopped driver stops the kernel and not the harness; a
  complete cell at the current commits is accepted whatever its role
  or trial list, so a reused folder could pass the functional check's
  cells as scored ones; launched off the tag on a folder of complete
  cells, it sets them aside before a cell's tag check refuses;
  `MODE=fc` ignores a failed analysis and prints whatever `fc.json` is
  there; `TAG` can name any ref; `set_memory_mode.py`'s exit status is
  not checked; the judge modes do not check the cells they judge; the
  log check reads only memory operations and stored turns. Not fixed:
  the driver is not run again for this design (DEV_STATUS known issue
  66). Its header's "with JUDGE=fc12" now reads "is MODE=fc12".

**Corrected in place** (the sections written after the runs):
"Calibration result": the lid-closed sleep and its minutes;
"Functional check result": FC12's cost; "The scored run's first
attempt" and "Result at 210": the first attempt ran all 210 trials and
two failed (159 and 195); "Result at 210": the in-block accuracies are
0.54 to 0.62, and Claude's prose reply is noted.

**Not fixed, beside those above:** the calibration compares g with
0.25 in floating point (at 18 of 40 against 8 of 40 it computes
exactly 0.25).

**Code changed** (Cerebrum `506ca7d`; the driver's comments in AIOS
`2a72144`): the analysis's command line no longer offers `power`,
which had no branch and ran the rule instead (a test fails without the
fix); the property tests accept `history`; the spend-gate comments in
both repositories name the rule as both documents number it (standing
rule 7, DEV_STATUS rule 8); the driver's header names `MODE=fc12`. Only
the first changes behaviour.

**Mutation run** (2026-12-11, once, on the final code: Cerebrum
`506ca7d`, AIOS `2a72144`, whose code under test is unchanged since).
Eight module owners (the converter, the schedule, the run, the judges,
the analysis, the writers, the kernel's Subtask 21 lines, and the
driver with `set_memory_mode.py`), each in a worktree of its own,
wrote 174 mutants of the behaviours listed for its module (rules this
document states, and the pre-flight's and the driver's), and a canary
each (all eight killed). The module tests killed 96. Each of the other
78 was rerun against its repository's whole unit set and survived
(AIOS's set less two tests that fail in a worktree without a sibling
Cerebrum checkout and load no mutated file):
- the Ollama-gated tests ran for the run's, judges', analysis's and
  writers' 56 survivors; the converter's, schedule's, kernel's and
  driver's owners refused Ollama, so those tests skipped for their 22.
  No Ollama-gated test imports the converter or the schedule, or runs
  the driver or `set_memory_mode.py`; the kernel's survivor that is not
  equivalent (M09) was rerun after the run against AIOS's Ollama- and
  Neo4j-gated tests with both available (218 passed, none skipped,
  with and without it);
- no unit test of the other repository runs a mutated file: AIOS's
  only test naming a mutated Cerebrum module (the driver's) stubs the
  harness, nothing Cerebrum imports reaches `aios.llm_core` or
  `aios.syscall`, and no Cerebrum test runs the scripts.

Of the 78:
- 4 are equivalent: the rule testing SUPPORTED before NOT SUPPORTED
  (disjoint while the minimum difference is above 0), `complete`'s
  length test (implied when no trial failed), `sort_keys` on V5's
  two-key payload (already in order), `served_model`'s default when a
  reply has no `model` (LiteLLM's replies always have the field).
- 19 now fail a test (Cerebrum `a42ae1b` and `0681068`, AIOS
  `159ad7b`; 13 tests, 8 of them new), each checked against its
  mutant: those that, replayed on the recorded cells and labels with
  no judge call, silently change a reported number or outcome, and
  those that would let a judge window spend without the user's yes,
  beyond it, or on a wrong stated bound:
  - clause (a) accepting the interval [0, 0]: every recorded H = 0
    comparison of the kernel with replicated had b = c = 0, so with
    (a) written strictly both looks would read NOT SUPPORTED, 240
    under each judge;
  - the label key (`item_key`) with its separator: without it the
    analysis finds none of the recorded labels, and every rule, at
    210 and at 240 under each judge, reads NOT SUPPORTED on n = 0
    (found by the fact-check below);
  - the exact interval's lower bound at α/2 (at α each lower bound
    with b ≥ 1 rises, at 240 the primary's from +0.027 to +0.034; the
    H = 0 bounds, at b = c = 0, stay 0);
  - the reported tables: the Wilson intervals, the
    difference-in-differences interval, each type's accuracy over its
    own questions, the per-type differences as kernel minus
    replicated, the by-evidence split, kernel minus native, the
    block's token mean, and raw agreement over the answers both judges
    labelled (over the primary's, 0.95 would read 0.46);
  - the measures: evidence in the block read from the block's events
    (466 recorded measures would change), one leaked row a leak
    (native H = 2's 19 leaks would read 18), a block cut by the cap
    alone not budget-bound (1,216);
  - the driver's rule at 240 reading each judge's own labels of both
    windows;
  - spending: `lme_judge fc12` refused without approval (the driver
    relies on its refusal), FC12 calling each kernel judge on its 2
    items whatever the cell holds, each judge's bound its own, and the
    driver's gate approving only `JUDGE_SPEND_APPROVED=1`.
- 55 hold in the code, but no test pins them. None changed a recorded
  result: every recorded run ran the unmutated code (each owner
  checked its own against the archive), and none, replayed on the
  recorded cells and labels with no judge call, changes a reported
  number. Had one run instead, some would have failed loudly (the
  run's `check_commits`, empty-block session, `events_repeated` and
  300-word boundary; the schedule's metadata key; the analysis's
  calibration s; the driver's `--recency session` and its moving an
  unfinished attempt aside), some would have changed recorded fields
  no analysis reads (the run's `settings` record, `user_ids` and
  stored digests), and three would have changed a judge's labels with
  FC12 still passing (the gpt-5.4 judge's model, Claude's
  `max_tokens`, Claude's text blocks); V5's payload bytes could have,
  through the stored text. For 42 of the 55 a killing test was written
  and checked against its mutant (in the archive below); for the
  writers' 2 and the driver's 11 one is only described. None was
  added:
  - the converter (2): the source file's missing-file refusal (a
    missing source still fails, as `FileNotFoundError`); `fetch`'s hash
    check (a build checks the source again);
  - the schedule (5): a partial block refused, blocks per role and
    type, native_leak's private-writer condition and the functional
    check drawing from scored questions only, each leaving the
    committed schedule byte-identical, which two golden tests pin; and
    the key the results files record the schedule's hash under, which
    FC2 reads (every recorded file carries `schedule_sha256`);
  - the run (13): the pre-flight's `block_recency`, the full kernel's
    ablation switches (the barrier's mutated; of the 11 only
    visibility is tested), the write quota, a barrier timeout below
    60,000 ms, `auto_inject` and the kernel cell's library version;
    `check_commits` (no test calls it: the tag and dirty-tree
    refusals); `run_cell`'s schedule-order check (no test runs
    `run_cell`); an empty block's missing session, `events_repeated`
    and the 300-word boundary (each, broken, fails the recorded runs
    loudly: the first 276 recorded questions, the other two the
    functional check's FC3); a V2 consumer's rewritten id in the
    listing; the stored digest's reading of row text;
  - the judges (8): failed trials left unjudged; their abstention
    template (no lme_v1 id reaches it); the gpt-5.4 judge's model
    (FC12 checks only the primary's served model; all 518 gpt-5.4
    rows record gpt-5.4); error rows retried on resume; Claude's
    `max_tokens` (1,024); Claude's text blocks read; an unlabelled
    answer `None`; FC12's every-reply-parses clause;
  - the analysis (13): `paired` leaving out a missing second label;
    (b) requiring a lower bound above 0, (c) strict, (d) at a zero
    mean; the difference-in-differences' H = 0 sign; the calibration's
    threshold at exactly g = 0.25; FC2's derived-hash, FC4's k and
    FC10's kernel-leak checks; the merge's role check on the first
    file and its `complete`; the sensitivity analysis refusing an
    unlabelled same-prompt pair; the calibration command's s (broken,
    it fails);
  - the writers (2): V5's fact key read from `fact_key` (no producer
    gives an event a different one); V5's payload bytes (their key
    order; every V5 row's text would change; the recorded runs ran
    this code);
  - the kernel (1): `served_model` on a tool-call reply (no LongMemEval
    call sends tools);
  - the driver (11): `set_memory_mode.py`'s one-path-line refusal and
    its block pattern; `MODE=extension` (no test launches it);
    decision 8's `--recency session`; each cell's own agent stores;
    `cell_done`'s commits; an unfinished attempt moved, not copied,
    aside; a kernel cell's stored-turns check; the file the outcome
    line reads; the refusal of a derived file that fails its hash; an
    existing `ARCHIVE`.

Beside the survivors:
- The rule does not refuse a comparison with no labelled question: a
  label file whose keys match no trial gives n = 0 and NOT SUPPORTED
  without an error (a missing file is refused). Not fixed: the recorded
  label files match every trial, and the label key is now pinned.
- Six of the converter's rules (the shuffle's single generator, the
  300-word boundary, every evidence turn of a session, a question's
  evidence writers sorted and unique, the event id's format, an
  evidence session listed once) are pinned only by the test of the
  derived file's digest, which skips without the 277 MB source; CI
  does not fetch it.
- The functional check, re-run today against the current manifest,
  fails FC2: commit `57d869e` re-versioned the derived file after the
  check ran. With the manifest archived beside its cells
  (`lme_v1_fc1/derived`) it reproduces the recorded pass.
- The kernel's `_handle_completion_error` (since 2025-04) names
  `litellm.exceptions.NotFound`, which LiteLLM 1.83.0 lacks: an
  exception no earlier branch classifies comes back with an error
  naming the missing attribute instead of the handler's own
  "unexpected error" message (status code 500 either way; LiteLLM's
  not-found error is an `openai.APIError`, which an earlier branch
  takes, as 502). DEV_STATUS known issue 67; no recorded failure
  carries it.
- The kernel's owner ran two commands before setting
  `LITELLM_LOCAL_MODEL_COST_MAP`; LiteLLM then fetches its public price
  list from GitHub on import, so each probably made one
  unauthenticated request (no key sent, no model called).
- A fact-check of this record (four read-only agents, after the run)
  corrected it in place and found the label key above, the 19th.

The mutants, their results and logs, the proposed tests, the reruns
and the fact-check are in `repo-artifacts/AIOS/mutation21/`
(`ERRATA.md` corrects its README).
