# Fixed Benchmark Dataset (Subtask 13)

Until Subtask 13 the shared-memory harness asked the model under test to
invent its users on every run (temperature 1.0, no seed; Known issue 7).
Two conditions were never compared on the same users, and two runs of
the same condition were not either. The harness now replays a fixed,
versioned dataset file.

## The file

`../Cerebrum/benchmarks/shared_memory/datasets/pm_v1.json` (Cerebrum
`078a886`), written by `benchmarks/shared_memory/dataset.py`:

| | |
|---|---|
| users × interactions | 40 × 12 (480 trials) |
| generator | gpt-4o (Azure), through the kernel, Cerebrum `c37dd24` |
| split | dev 20 / test 20, deterministic (users ordered by the sha256 of their key) |
| size | 831,467 bytes |
| content sha256 | `c88694b251a7ed200296096d883dcc28e155fc7294fe5d9a8676e25085d95415` |
| created | 2026-10-13 21:02 UTC |

Each user has one fixed profile (`user_name`, `preferred_tools`,
`preferred_language`, `response_style`) and, per interaction, an
evolving task context (`current_project`, `active_experiment`, `goals`,
`blockers`, `next_steps`), a vague follow-up query and plausible
actions. The content hash covers what a run replays (`format_version`,
`interactions_per_user`, `users`, `splits`); the loader refuses a file
whose content does not match it.

**Validation at generation time** (re-run by `dataset.py validate`):
no empty field (except `blockers`), every query passes the generator's
vague-query check, the task context changes on every interaction, and
user names are distinct. pm_v1: 0 problems. The task context changes
**3.31 fields per interaction** on average (minimum 1): `next_steps`
on 100% of steps, `active_experiment` 98%, `goals` 67%, `blockers` 66%;
`current_project` never changes within a user.

**Generation report:** 55 attempts for 40 users, 15 rejected, all for a
duplicate user name (gpt-4o reuses a small pool of names); one user
needed its sixth and last allowed attempt. 2,035 model calls, 35
minutes, no resume. The generation kernel ran with gating `none` and
`auto_inject` / `auto_extract` off, so it wrote no memories.

## Use

```bash
# replay (no generation calls); dev for all development
python -m benchmarks.shared_memory.run_evaluation --method kernel_shared \
    --users 2 --interactions-per-user 6 \
    --dataset benchmarks/shared_memory/datasets/pm_v1.json --split dev ...

# verify and describe a file
python -m benchmarks.shared_memory.dataset validate \
    benchmarks/shared_memory/datasets/pm_v1.json
```

A run takes the first `--users` users of the split and their first
`--interactions-per-user` interactions; asking for more than the file
holds is an error. User ids are run-scoped
(`{user_key}_{run_id}_s{index}`), so two runs never share a kernel
collection while the trial data is identical. The results file records
the dataset path, sha256, split and user keys. The smoke suite replays
pm_v1's dev split by default (`--no-dataset` restores generated users).

**Standing rule:** all development, pilots and tuning use `dev`; `test`
is used only for the final evaluation (Subtask 22).

## Generating a new version

```bash
python -m benchmarks.shared_memory.dataset generate --users 40 \
    --interactions 12 --generator-model gpt-4o:azure \
    --out benchmarks/shared_memory/datasets/pm_v2.json
```

Needs a running kernel that serves the generator model. Generation is
resumable: every validated user is appended (flushed, fsynced) to
`<out>.partial.jsonl`, together with a line per rejected candidate; a
killed run is continued by running the same command again, which skips
checkpointed users and discards a cut-short last line. The dataset file
is written only once every user is present, then the checkpoint is
removed. `generation.resumes` records how many times a run continued.
One progress line per attempt (`user k/40 ok|retry|fail`, elapsed time,
model calls) is printed unbuffered. Run it detached (own process group,
under `caffeinate -dims`, with the Mac on power and the lid open — a lid
close on battery sleeps the machine regardless of `caffeinate`).

Never edit a dataset file by hand: make a new version.

## What changed with it

- **Agent upsert (Cerebrum `cb81415`).** ProfileAgent / TaskAgent keep
  one memory of their type per user and update it in place. The
  existence check had returned nothing since Cerebrum `0b217a9`
  (2026-09-15) because the kernel did not dispatch
  `retrieve_memory_raw` (AIOS `209d432`), so every run in that period
  stored a new profile and task_context memory per interaction.
- **Mem0 `get_all` cap (AIOS `f0c6a52`)** and **similarity ranking
  before `k` (AIOS `f46fef6`)** — Known issues 16 and 17.
- **Update events (AIOS `717d7b6`)** — `update` / `noop` write
  decisions.

All results before Subtask 13 used per-run generated users and
storage-order candidates.
