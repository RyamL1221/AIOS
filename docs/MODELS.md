# Models

The models every reported NeurIPS 2027 result uses (decided in
Subtask 9, 2026-11-04). A run records its assistant and judge model in
the results file and, since Subtask 20d, the Ollama server's version
and the digest of each Ollama model the run can name: the
`--assistant-model` entries, the judge when local, and the embedding
model and backend LLM the kernel reports (`experiment_metadata.
local_models`, read from `GET /api/version` and `GET /api/tags` of the
kernel's embedding server once, when the file is written; Cerebrum
`benchmarks/shared_memory/local_models.py`). A re-judged file keeps
its source's block. Changing an entry here needs a new baseline.

## Decoding

Every assistant and writer call: temperature 0.0, seed 20261105 (Subtask
9d), recorded in `experiment_metadata.decoding` and per trial. Under it
Qwen on Ollama decodes greedily, but its answers are not
byte-reproducible from call to call (Llama's were not compared): of
the answers to one prompt (the same question, block and prompt-token
count) in two recorded runs, 8 of 180 differ between
`bench_v2_functional_f20b` and its sessions-off run, and 4 of 210
between `decision_functional_s20` and `f20b`, some in a few words,
some throughout; and within `f20b`, 5 of the 129 prompts asked in more
than one cell got two answers. No judge-free `passed` and no decision
letter differs in either pair; 3 and 1 of the differing answers are
integration answers, which these unjudged runs do not score (Subtask
20d, `bench_v2_compare.py`; DEV_STATUS known issue 24). Azure GPT-4o
treats the seed as best effort.
Mem0's internal LLM keeps its own setting (below), so Mem0 cells still
vary between runs (DEV_STATUS known issue 26).
Writer retries: see the writer-failure rule below.

## Assistant models

The assistant model also runs the two writers' extraction calls in
every condition.

| Short name | Harness `--assistant-model` | Served by | Exact version |
|---|---|---|---|
| `gpt4o` | `gpt-4o:azure` | Azure OpenAI deployment `gpt-4o` | `gpt-4o-2024-11-20` (the `model` field of a reply on 2026-11-04) |
| `qwen` | `qwen2.5:7b:ollama` | Ollama (versions below) | digest `845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e`, 7.6B, Q4_K_M |
| `llama` | `llama3.1:8b:ollama` | Ollama (versions below) | digest `46e0c10c039e019119339687c3c1757cc81b9da49709a3b3924863ba87ca666e`, 8.0B, Q4_K_M |

All three are the workshop's models and those of NeurIPS Subtasks 3-8,
so the earlier cells stay comparable. Llama is kept although its
writers sometimes return a status payload instead of the schema (known
issue 21): since Subtask 9 such an extraction is retried, and a writer
that still fails stores nothing and its trial is counted, not scored.

**Writer-failure rule.** A cell in which more than 20% of trials (more
than 6 of 30) have a writer failure does not report scores for that
model; it is re-run after a fix or the model is dropped from that cell.
Since the Subtask 9d follow-up a retry samples (temperature 0.3, seed +
n) instead of repeating the greedy first attempt.

## Stress-sweep pair

**GPT-4o and Qwen-2.5:7B.** One API model and the local model whose
writers fail least often, so a sweep measures the memory system rather
than writer failures.

## Other models

| Role | Model | Version |
|---|---|---|
| Judge | `gpt-5.4:azure` | `gpt-5.4-2026-03-05`, judge prompt v2; greedy (temperature 0, seed 20261105) since the Subtask 9d follow-up, recorded as `judge_temperature` / `judge_seed` |
| Mem0's internal LLM (`memory.backend_llm`), every Mem0 condition | Azure `gpt-4o` through LiteLLM | as above, temperature 0.1 |
| Embedding (`memory.embedding`), every backend | `nomic-embed-text` on Ollama | digest `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`, 768 dimensions |
| Dataset generation (`users_v1`) | Azure `gpt-4o` through LiteLLM | as above, seed 20261104 |

Ollama digests are from `GET /api/tags` on 2026-11-04, and were the
same on 2026-12-04. The digest is the registry manifest's digest, whose
first twelve characters `ollama list` shows. It is not always the hash
of the manifest file under `~/.ollama/models/manifests` (Qwen's and
Llama's files were rewritten by a pull on 2026-12-01, the digest
unchanged), and not the weights file's hash.

**The Ollama server's version** on this machine, from its own log
(`~/.ollama/logs/server*.log`, "Listening on ... (version ...)"):
0.40.3 from the log's first line (2026-10-12) until 2026-10-25 20:54
EDT, 0.40.11 until 2026-11-14 13:30 EST (nothing is logged between
12:13 and 13:29), 0.40.16 since then (still on 2026-12-04; it had
downloaded 0.40.21 and takes it at its next restart). This file named
0.40.11 until Subtask 20d, so a run after 2026-11-14 ran on a server
no document named: no results file recorded the version. Every results
file does since Subtask 20d; compare a run's `local_models` with this
table, or check by hand:

```bash
curl -s localhost:11434/api/tags | python3 -c "import json,sys; \
[print(m['name'], m['digest']) for m in json.load(sys.stdin)['models']]"
```
