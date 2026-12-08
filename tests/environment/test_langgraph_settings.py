"""The LangGraph cells' settings file (Subtask 22,
scripts/langgraph_settings.py): the kernel's ``memory:`` block after the
same ``set_memory_mode.py`` switches the AIOS reference cells run with,
the keys the library and the in-house provider read, and the Ollama
server and context window; the config itself is left unchanged."""
import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "langgraph_settings.py"
CONFIG = """\
llms:
  context_window: 8192
  models:
    - name: "qwen2.5:7b"
      backend: "ollama"
      hostname: "http://localhost:11434"
memory:
  log_mode: "console"
  provider: "mem0"
  auto_inject: false
  auto_extract: false
  relevance_threshold: 0.0
  max_injected_memories: 5
  max_memory_tokens: 1500
  write_barrier:
    enabled: true
    timeout_ms: 5000
  identity:
    casefold: true
    email_domains: ["users.example"]
  embedding:
    provider: "ollama"
    model: "nomic-embed-text"
    dimension: 768
    ollama_base_url: "http://localhost:11434"
  mem0:
    user_id: "default"
  gate_policy:
    mode: "none"
  ablate:
    budget: "off"
"""


def test_the_settings_are_the_kernels_block_after_the_cells_switches(
        tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    out = tmp_path / "settings.json"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--config", str(config),
         "--out", str(out), "--provider", "in-house",
         "--kernel-memory", "on", "--barrier-timeout-ms", "60000"],
        cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert config.read_text() == CONFIG
    settings = json.loads(out.read_text())
    memory = settings["memory"]
    assert memory["provider"] == "in-house"
    assert memory["auto_inject"] is True and memory["auto_extract"] is True
    assert memory["write_barrier"]["timeout_ms"] == 60000
    assert memory["identity"] == {"casefold": True,
                                  "email_domains": ["users.example"]}
    assert "mem0" not in memory and "gate_policy" not in memory
    assert settings["ollama_base_url"] == "http://localhost:11434"
    # The config's own context window and ablation switches (L01, L02).
    assert settings["num_ctx"] == 8192
    assert memory["ablate"]["budget"] == "off"
    # Every key kept is the switched config's own value.
    switched = tmp_path / "switched.yaml"
    switched.write_text(CONFIG)
    subprocess.run([sys.executable, "scripts/set_memory_mode.py",
                    str(switched), "--provider", "in-house",
                    "--kernel-memory", "on", "--barrier-timeout-ms",
                    "60000"], cwd=ROOT, check=True)
    block = yaml.safe_load(switched.read_text())["memory"]
    assert all(block[key] == value for key, value in memory.items())
