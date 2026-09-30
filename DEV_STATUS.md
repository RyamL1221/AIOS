# Self-Improving Memory — Development Status

Branch: `feature/self-improving-memory`. Subtasks land as commits (and, from
Subtask 10 on, a `subtask-N` git tag on the final commit of each subtask).

## Subtask progression

| Subtask | Summary | Status |
|---------|---------|--------|
| 6 | Single pluggable `GatePolicy` selector (`memory.gate_policy.mode`: none/static/linucb/learner); behavior-preserving refactor proven by a byte-identical golden across all four modes. | done |
| 7 | Persistent SQLite `LearnerStore` sidecar (`aios/memory/learner/store.py`) — 5 namespace-scoped tables, WAL, schema-versioned, atomic `apply_episode`. NOT wired into any request path. | done |
| 8 | Run-scoped append-only JSONL episode log (`aios/memory/learner/episodes.py`) — one line per event (write / retrieval / injection / response / reward / store_count), `run_id`-scoped, fixed-tiktoken token convention. Off the request path. | done |
| 9 | Answer-to-memory **usage labeler** (`aios/memory/learner/usage.py`) — post-response observer labelling whether each injected memory was used (semantic MiniLM cosine OR distinctive-token lexical overlap); emits a `usage` episode event. Off the request path; never changes prompts/responses/gates. | done |
| 10 | **Re-validated the usage labeler with known negatives.** Rebuilt the validation set with 372 known negatives (different-user controls + retrieved-but-not-injected hard negatives), added a judge-bias check, re-swept thresholds by balanced accuracy, and measured the novelty / redundancy gate distributions. | done |

## Subtask 10 outcome

- **Thresholds re-chosen: `usage_labeler` = `semantic 0.70 / lexical 0.40`**
  (was the base-rate-trivial `0.20 / 0.10`), by max balanced accuracy over
  721 pairs (349 positive, 315 different-user controls, 57 hard negatives).
- **Metrics vs construction truth:** ROC AUC 0.745, balanced accuracy
  0.788, precision 0.736, recall 0.850, specificity 0.726, κ 0.572.
  Reliable per-model rows: gpt-4o (bal acc 0.820, κ 0.629), qwen2.5:7b
  (0.778, κ 0.552). llama3.1:8b marked **insufficient negatives** (9).
- **Judge-bias check:** the GPT-5.4 judge (lenient prompt) marked
  **31.4%** of provably-unusable different-user controls as "used", so
  construction labels are authoritative for negatives.
- **Blind spot:** profile / tone-style is the weakest class (recall 0.55).
- **Novelty `max_sim` distribution** (static all-pass, 1u×5i per model;
  verified against a gates-off run) — genuine (non-exact-dup) mass sits
  ~0.5–0.98; profile memories saturate at `max_sim = 1.0` (verbatim
  re-submission) and can never be re-admitted under the strict-`<`
  novelty comparison.
- **Redundancy grid** proposed **in the gap** between the distinct-memory
  cluster (cos ≤ ~0.37) and the near-duplicate cluster (cos ≥ ~0.64):
  shared `[0.40, 0.50, 0.60, 0.65]`; exact duplicates (cos ≥ 0.99)
  separated out.

Full write-up: `docs/USAGE_LABELER.md`. Distributions are **proposals
only** — not applied to any gate.

## Verification

- Smoke suite (`tests/modules/memory/ tests/modules/llm/test_ollama_context_window.py tests/environment/`):
  **500 passed, 24 skipped**.
- Both golden equivalence tests (`test_gate_policy_golden_equivalence.py`,
  `test_injector_golden_equivalence.py`) unchanged and passing.
- The usage-labeler regression asserts balanced accuracy 0.7884 (±0.05) at
  the config thresholds and proves an always-"used" labeler fails the floor.
