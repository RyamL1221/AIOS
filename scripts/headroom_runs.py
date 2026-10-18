#!/usr/bin/env python3
"""Headroom runs on pm_v1 (Subtask 16, Step 2).

Replays the same pm_v1 dev users (first ``--users`` x
``--interactions``) per model under four conditions, judged by GPT-5.4:

  A  kernel_shared: gates off.
  B  inject profile + task_context only: static mode, similarity 1.01
     for conversation memories and 0.0 otherwise; writes unchanged
     (novelty and redundancy 1.01).
  C  B plus no conversation writes (conversation novelty 0.0, which
     rejects every conversation write).
  D  no memory injected: gates off, ``memory.auto_inject`` false (lower
     bound).

One kernel per (model, condition), started in its own process group and
reaped after the run. The config is backed up once per tag and restored
(byte-identical) on exit; the learner sidecar goes to a scratch file;
each run's Chroma collections are dropped. Resumable: a finished
(model, condition) has a ``done_<model>_<cond>.json`` marker and is not
re-run. Refuses to start a run on battery. Run detached:

    nohup caffeinate -dims .venv/bin/python scripts/headroom_runs.py \\
        --tag s16 > logs/headroom/s16.out 2>&1 &

Analysis: ``scripts/headroom_report.py``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Dict, List

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scripts import e2e_smoke as smoke  # noqa: E402

CONDITIONS = ("A", "B", "C", "D")
METHOD = {"A": "kernel_shared", "B": "kernel_shared_tuned",
          "C": "kernel_shared_tuned", "D": "kernel_shared"}
MODEL_ARG = {"qwen2.5:7b": "qwen2.5:7b:ollama", "gpt-4o": "gpt-4o:azure"}
OPEN = 1.01      # admits every write / drops no duplicate
KEEP_ALL = 0.0   # keeps every candidate


def _flow(entries: List[Dict]) -> str:
    """A YAML flow list of override entries."""
    parts = []
    for e in entries:
        inner = ", ".join(
            f'{k}: "{v}"' if isinstance(v, str) else f"{k}: {v}"
            for k, v in e.items())
        parts.append("{" + inner + "}")
    return "[" + ", ".join(parts) + "]"


def build_condition_config(baseline_text: str, cond: str,
                           sidecar_path: str) -> str:
    """The config text for one condition, derived from the baseline."""
    if cond not in CONDITIONS:
        raise ValueError(f"unknown condition {cond!r}")
    mode = "static" if cond in ("B", "C") else "none"
    text = smoke.build_mode_config(baseline_text, mode,
                                   sidecar_path=sidecar_path)
    text = smoke._set_first_key_after(
        text, "memory", "auto_inject", "false" if cond == "D" else "true")
    if mode == "static":
        conv = lambda v: [{"llm_core": m, "memory_type": "conversation",
                           "value": v} for m in MODEL_ARG]
        text = smoke._set_first_key_after(
            text, "novelty_threshold", "default", repr(OPEN))
        text = smoke._set_first_key_after(
            text, "novelty_threshold", "overrides",
            _flow(conv(KEEP_ALL)) if cond == "C" else "[]")
        text = smoke._set_first_key_after(
            text, "similarity_threshold", "default", repr(KEEP_ALL))
        text = smoke._set_first_key_after(
            text, "similarity_threshold", "overrides", _flow(conv(OPEN)))
        text = smoke._set_first_key_after(
            text, "redundancy_threshold", "default", repr(OPEN))
        text = smoke._set_first_key_after(
            text, "redundancy_threshold", "overrides", "[]")
    return text


def check_condition_config(text: str, cond: str) -> None:
    """Assert the built config says what the condition means."""
    import yaml
    from aios.memory.static_thresholds import resolve_threshold

    mem = yaml.safe_load(text)["memory"]
    assert mem["auto_inject"] is (cond != "D"), cond
    mode = mem["gate_policy"]["mode"]
    assert mode == ("static" if cond in ("B", "C") else "none"), mode
    if mode != "static":
        return
    st = mem["static_thresholds"]
    assert st["enabled"] is True
    for m in MODEL_ARG:
        for mt in ("profile", "task_context", "conversation"):
            sim = resolve_threshold(st["similarity_threshold"], m, "", mt)
            nov = resolve_threshold(st["novelty_threshold"], m, mt, mt)
            red = resolve_threshold(st["redundancy_threshold"], m, "")
            assert sim == (OPEN if mt == "conversation" else KEEP_ALL)
            assert nov == (KEEP_ALL if cond == "C" and mt == "conversation"
                           else OPEN), (cond, m, mt, nov)
            assert red == OPEN


def _sha(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _on_ac() -> bool:
    out = subprocess.run(["pmset", "-g", "batt"], capture_output=True,
                         text=True).stdout
    return "AC Power" in out


def _slug(model: str) -> str:
    return model.replace(":", "-").replace(".", "")


def run_one(model: str, cond: str, args, art: str, baseline: str) -> Dict:
    run_id = f"hr-{args.tag}-{_slug(model)}-{cond}"
    sidecar = os.path.join(art, f"sidecar_{_slug(model)}_{cond}.sqlite")
    text = build_condition_config(baseline, cond, sidecar)
    check_condition_config(text, cond)
    with open(smoke.CONFIG_PATH, "w", encoding="utf-8") as fh:
        fh.write(text)
    kernel_log = os.path.join(art, f"kernel_{_slug(model)}_{cond}.log")
    harness_log = os.path.join(art, f"harness_{_slug(model)}_{cond}.log")
    out_dir = os.path.join("results", "headroom", args.tag,
                           f"{_slug(model)}_{cond}")
    t0 = time.time()
    proc = smoke.start_kernel(kernel_log)
    ok, msg = False, "kernel did not start"
    try:
        if smoke.wait_kernel_ready(timeout_s=180):
            venv_py = os.path.join(smoke.CEREBRUM_DIR, ".venv", "bin",
                                   "python")
            cmd = [venv_py, "-m", "benchmarks.shared_memory.run_evaluation",
                   "--method", METHOD[cond],
                   "--dataset", args.dataset, "--split", "dev",
                   "--users", str(args.users),
                   "--interactions-per-user", str(args.interactions),
                   "--assistant-model", MODEL_ARG[model],
                   "--judge-model", args.judge,
                   "--run-id", run_id, "--output", out_dir, "--csv"]
            with open(harness_log, "w", encoding="utf-8") as fh:
                rc = subprocess.run(cmd, cwd=smoke.CEREBRUM_DIR, stdout=fh,
                                    stderr=subprocess.STDOUT,
                                    timeout=6 * 3600).returncode
            ok, msg = rc == 0, f"harness exited {rc}"
            ep = os.path.join(smoke.EPISODE_DIR, f"{run_id}.jsonl")
            if ok and cond != "D":
                smoke._wait_for_usage_events(ep, timeout_s=120)
    finally:
        left_ok, left_msg = smoke.stop_kernel(proc)
        ep = os.path.join(smoke.EPISODE_DIR, f"{run_id}.jsonl")
        users = smoke._user_ids_in_log(ep) if os.path.exists(ep) else []
        dropped = smoke.drop_scratch_collections(run_id, users)
    return {"model": model, "condition": cond, "run_id": run_id,
            "ok": ok, "msg": msg, "no_kernel_leftover": left_ok,
            "leftover_msg": left_msg, "dropped_collections": dropped,
            "episode_log": ep,
            "results_dir": os.path.join(smoke.CEREBRUM_DIR, out_dir),
            "seconds": round(time.time() - t0)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--models", default="qwen2.5:7b,gpt-4o")
    ap.add_argument("--conditions", default="A,B,C,D")
    ap.add_argument("--users", type=int, default=4)
    ap.add_argument("--interactions", type=int, default=12)
    ap.add_argument("--judge", default="gpt-5.4:azure")
    ap.add_argument("--dataset", default=smoke.DEFAULT_DATASET)
    args = ap.parse_args(argv)
    art = os.path.join(_ROOT, "logs", "headroom", args.tag)
    os.makedirs(art, exist_ok=True)
    backup = os.path.join(art, "config.yaml.pre")
    if not os.path.exists(backup):
        shutil.copy2(smoke.CONFIG_PATH, backup)
    baseline = open(backup, encoding="utf-8").read()
    want = _sha(backup)
    status = 0
    try:
        for model in args.models.split(","):
            for cond in args.conditions.split(","):
                marker = os.path.join(art, f"done_{_slug(model)}_{cond}.json")
                if os.path.exists(marker):
                    print(f"skip {model} {cond} (done)", flush=True)
                    continue
                if not _on_ac():
                    print("STOPPED: on battery", flush=True)
                    return 3
                print(f"start {model} {cond} {time.ctime()}", flush=True)
                res = run_one(model, cond, args, art, baseline)
                print(json.dumps(res), flush=True)
                if res["ok"] and res["no_kernel_leftover"]:
                    with open(marker, "w") as fh:
                        json.dump(res, fh, indent=2)
                else:
                    status = 1
                    print(f"FAILED {model} {cond}: {res['msg']}", flush=True)
    finally:
        shutil.copy2(backup, smoke.CONFIG_PATH)
        print(f"config restored, hash ok={_sha(smoke.CONFIG_PATH) == want}",
              flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
