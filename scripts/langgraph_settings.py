"""The LangGraph cells' settings file (NeurIPS Subtask 22,
docs/SECOND_RUNTIME.md).

Applies ``set_memory_mode.py``'s switches (the ones the AIOS reference
cells' kernel runs with) to a copy of the kernel's config, and writes a
JSON file with the ``memory:`` keys the library and the in-house
provider read, the Ollama server's URL and ``llms.context_window``. The
LangGraph layer and the replicated and native agents are built from it,
so no setting is typed twice. The config itself is not changed.

    python scripts/langgraph_settings.py --out settings.json \\
        --provider in-house --kernel-memory on --barrier-timeout-ms 60000
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The memory keys the library (PipelineSettings, MemoryHost.configure),
# the embedding and the in-house provider read.
KEYS = ("provider", "auto_inject", "auto_extract", "relevance_threshold",
        "max_injected_memories", "max_memory_tokens", "write_barrier",
        "block_format", "block_recency", "block_recency_unit",
        "supersession", "write_quota", "ablate", "identity", "embedding",
        "backend_llm")


def settings(config_text: str) -> dict:
    config = yaml.safe_load(config_text)
    memory = config.get("memory") or {}
    llms = config.get("llms") or {}
    embedding = memory.get("embedding") or {}
    return {
        "memory": {key: memory[key] for key in KEYS if key in memory},
        "ollama_base_url": embedding.get("ollama_base_url")
        or "http://localhost:11434",
        "num_ctx": int(llms.get("context_window") or 16384),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--config", default=os.path.join(
        ROOT, "aios", "config", "config.yaml"))
    parser.add_argument("--out", required=True)
    args, switches = parser.parse_known_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "config.yaml")
        shutil.copyfile(args.config, copy)
        subprocess.run([sys.executable, os.path.join(
            ROOT, "scripts", "set_memory_mode.py"), copy, *switches],
            check=True)
        with open(copy) as handle:
            result = settings(handle.read())
    with open(args.out, "w") as handle:
        json.dump(result, handle, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
