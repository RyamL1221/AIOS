"""Write CI's kernel config (docs/CI.md): aios/config/config.yaml from
config.yaml.example, with ``memory.backend_llm`` on the local model
server (the ``ollama`` provider) instead of Azure. Every other byte is
the example's.

    python scripts/ci/ci_config.py [--model qwen2.5:7b] [--config PATH]

In Tier 1 the server is the stub (tests/ci/stub_server.py) and the model
name is one it lists; in Tier 2 it is Ollama and a pulled model.
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "aios" / "config" / "config.yaml.example"
CONFIG = ROOT / "aios" / "config" / "config.yaml"


def ci_config(text: str, model: str) -> str:
    """``text`` (the example) with backend_llm's provider ``ollama`` and
    model ``model``."""
    block = re.search(r"^  backend_llm:\n((?:    .*\n|\s*#.*\n)+)", text,
                      re.MULTILINE)
    if block is None:
        raise ValueError("no memory.backend_llm block in the config")
    body = block.group(1)
    new = re.sub(r'^(    provider: ).*$', r'\1"ollama"', body, count=1,
                 flags=re.MULTILINE)
    new = re.sub(r'^(    model: ).*$', rf'\1"{model}"', new, count=1,
                 flags=re.MULTILINE)
    if new.count('"ollama"') < 1 or f'"{model}"' not in new:
        raise ValueError("backend_llm has no provider or model line")
    return text[:block.start(1)] + new + text[block.end(1):]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args(argv)
    args.config.write_text(ci_config(EXAMPLE.read_text(), args.model))
    print(f"ci_config: wrote {args.config} (backend_llm ollama/"
          f"{args.model})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
