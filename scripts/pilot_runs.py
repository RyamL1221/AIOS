#!/usr/bin/env python3
"""Batch-loop milestone pilot runs (Subtask 16, Step 6).

Pre-registered in docs/BATCH_LOOP.md ("Milestone pilot"). One model per
invocation; pm_v1 dev, all 20 users x 12 interactions, GPT-5.4 judge.
Runs, in this order:

  A   kernel_shared (gates off)
  T   kernel_shared_tuned (the baseline config's per-model thresholds)
  C   oracle: Headroom condition C (conversation similarity 1.01,
      conversation novelty rejects all, everything else open)
  L1, L2, L3  kernel_shared_learner from T's thresholds, default
      batch-loop config; one learner sidecar shared by the three passes
      (settings and statistics carry over; the kernel restarts between
      passes and reloads them); each pass has its own run id, so fresh
      memory stores.

One kernel per run (own process group, reaped after). Resumable: a
finished run has a ``done_<run>.json`` marker and is skipped; a failed
or interrupted run is re-run from its start on the next invocation: its
partial episode log is set aside and, for a learner pass, the learner
sidecar is rebuilt by replaying the finished passes' logs
(``prepare_resume``). A learner pass is only started
when the previous passes are done (they share the sidecar). Refuses to
start a run on battery. The config is backed up once per tag and
restored byte-identical on exit. Run detached:

    nohup caffeinate -dims .venv/bin/python scripts/pilot_runs.py \\
        --tag s16pilot --model gpt-4o >> logs/pilot/s16pilot.out 2>&1 &

Report: ``scripts/pilot_report.py --tag s16pilot``.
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
from typing import Dict, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scripts import e2e_smoke as smoke  # noqa: E402
from scripts import headroom_runs as hr  # noqa: E402

RUNS = ("A", "T", "C", "L1", "L2", "L3")
METHOD = {"A": "kernel_shared", "T": "kernel_shared_tuned",
          "C": "kernel_shared_tuned", "L1": "kernel_shared_learner",
          "L2": "kernel_shared_learner", "L3": "kernel_shared_learner"}
MODEL_ARG = {"gpt-4o": "gpt-4o:azure", "qwen2.5:7b": "qwen2.5:7b:ollama",
             "llama3.1:8b": "llama3.1:8b:ollama"}


def build_run_config(baseline: str, run: str, sidecar: str) -> str:
    """Config text for one pilot run, derived from the baseline."""
    if run == "A":
        text = smoke.build_mode_config(baseline, "none",
                                       sidecar_path=sidecar)
    elif run == "T":
        text = smoke.build_mode_config(baseline, "static",
                                       sidecar_path=sidecar)
    elif run == "C":
        text = hr.build_condition_config(baseline, "C", sidecar)
    elif run in ("L1", "L2", "L3"):
        # Learner with the DEFAULT batch-loop config: only the switches.
        text = smoke.build_mode_config(baseline, "none",
                                       sidecar_path=sidecar, fast_loop=True)
        text = smoke._set_first_key_after(text, "gate_policy", "mode",
                                          '"learner"')
        text = smoke._set_first_key_after(text, "batch_loop", "enabled",
                                          "true")
    else:
        raise ValueError(run)
    text = smoke._set_first_key_after(text, "memory", "auto_inject", "true")
    return text


def check_run_config(text: str, run: str, baseline: str) -> None:
    """Assert the built config is what the pre-registration says."""
    import yaml
    from aios.memory.gating import build_gate_policy
    from aios.memory.learner.batch_loop import BatchLoopConfig

    mem = yaml.safe_load(text)["memory"]
    base = yaml.safe_load(baseline)["memory"]
    mode = build_gate_policy(mem)[1]
    want = {"A": "none", "T": "static", "C": "static"}.get(run, "learner")
    assert mode == want, (run, mode)
    assert mem["auto_inject"] is True
    if run in ("T",) or run.startswith("L"):
        # T and the learner start from the baseline's tuned thresholds.
        for gate in ("novelty_threshold", "similarity_threshold",
                     "redundancy_threshold"):
            assert mem["static_thresholds"][gate] == (
                base["static_thresholds"][gate]), gate
    if run == "C":
        hr.check_condition_config(text, "C")
    if run.startswith("L"):
        assert BatchLoopConfig.from_config(mem) == BatchLoopConfig(
            enabled=True), BatchLoopConfig.from_config(mem)
        assert mem["gate_learner"]["fast_loop"]["enabled"] is True


def harness_cmd(run: str, args, run_id: str, out_dir: str) -> list:
    """The harness command for one pilot run."""
    venv_py = os.path.join(smoke.CEREBRUM_DIR, ".venv", "bin", "python")
    cmd = [venv_py, "-m", "benchmarks.shared_memory.run_evaluation",
           "--method", METHOD[run],
           "--dataset", args.dataset, "--split", "dev",
           "--users", str(args.users),
           "--interactions-per-user", str(args.interactions),
           "--assistant-model", MODEL_ARG[args.model],
           "--judge-model", args.judge,
           "--run-id", run_id, "--output", out_dir, "--csv"]
    if args.missing_facts != "off":
        cmd += ["--missing-facts", args.missing_facts,
                "--missing-facts-model", args.missing_facts_model]
    return cmd


def _sha(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _wait_learner(sidecar: str, run_id: str, rewarded: int,
                  timeout_s: float = 120.0) -> int:
    """Wait for the kernel's fast loop to apply every rewarded trial of
    the run (the batch loop runs right after); returns the rows seen."""
    from aios.memory.learner.store import LearnerStore
    deadline = time.time() + timeout_s
    seen = 0
    while time.time() < deadline:
        store = LearnerStore(sidecar)
        try:
            seen = len(store.list_trial_stats(run_id=run_id))
        finally:
            store.close()
        if seen >= rewarded:
            return seen
        time.sleep(1.0)
    return seen


def run_with_watchdog(cmd, out, episode_log: str, stall_s: float,
                      poll_s: float = 20.0, max_s: float = 12 * 3600):
    """Run the harness; stop it when no trial has finished (no new
    ``reward`` event) for ``stall_s`` seconds, e.g. a provider call that
    hung across a sleep. Returns ``(returncode, stalled)``."""
    proc = subprocess.Popen(cmd, cwd=smoke.CEREBRUM_DIR, stdout=out,
                            stderr=subprocess.STDOUT)
    start = last_change = time.time()
    last_n = -1
    try:
        while proc.poll() is None:
            time.sleep(poll_s)
            n = _rewarded(episode_log) if os.path.exists(episode_log) else 0
            now = time.time()
            if n != last_n:
                last_n, last_change = n, now
            elif now - last_change > stall_s or now - start > max_s:
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return proc.returncode, True
        return proc.returncode, False
    finally:
        if proc.poll() is None:
            proc.kill()


def _rewarded(episode_log: str) -> int:
    n = 0
    with open(episode_log, encoding="utf-8") as fh:
        for line in fh:
            if '"event": "reward"' in line:
                n += 1
    return n


def prepare_resume(run: str, run_id: str, sidecar: str, art: str,
                   slug: str, baseline: str, tag: str) -> Optional[str]:
    """Before (re)starting a run: set aside a partial episode log of an
    earlier attempt, and for a learner pass rebuild the shared learner
    sidecar from the logs of the FINISHED passes (a replay through the
    fast loop with a batch loop attached reproduces the online state
    exactly), so a pass interrupted halfway leaves no trace. Returns
    where the partial log went, or None."""
    import yaml
    from aios.memory.learner.batch_loop import (
        BatchLoop, BatchLoopConfig, LearnerSettings)
    from aios.memory.learner.fast_loop import (
        FastLoopConfig, read_episode_log, replay_events)
    from aios.memory.learner.store import LearnerStore

    ep = os.path.join(smoke.EPISODE_DIR, f"{run_id}.jsonl")
    moved = None
    if os.path.exists(ep):
        # The rerun reuses the run id, hence the user ids: drop the
        # earlier attempt's memory stores so it starts fresh.
        smoke.drop_scratch_collections(run_id, smoke._user_ids_in_log(ep))
        moved = f"{ep}.partial-{int(time.time())}"
        os.rename(ep, moved)
    if not run.startswith("L"):
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(sidecar + suffix):
                os.remove(sidecar + suffix)
        return moved
    done = [p for p in ("L1", "L2", "L3") if p < run]
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(sidecar + suffix):
            os.rename(sidecar + suffix, sidecar + suffix
                      + f".before-{run}-{int(time.time())}")
    if not done:
        return moved
    mem = yaml.safe_load(build_run_config(baseline, run, sidecar))["memory"]
    fl = FastLoopConfig.from_config(mem)
    store = LearnerStore(sidecar, namespace=(mem.get("gate_learner") or {})
                         .get("namespace", "default"))
    try:
        loop = BatchLoop(store, BatchLoopConfig.from_config(mem), fl,
                         LearnerSettings(mem.get("static_thresholds") or {}))
        for p in done:
            log = os.path.join(smoke.EPISODE_DIR,
                               f"pl-{tag}-{slug}-{p}.jsonl")
            replay_events(read_episode_log(log), store, config=fl,
                          trial_hooks=[loop.on_trial_applied])
    finally:
        store.close()
    return moved


def run_one(run: str, args, art: str, baseline: str) -> Dict:
    slug = hr._slug(args.model)
    run_id = f"pl-{args.tag}-{slug}-{run}"
    sidecar = (os.path.join(art, f"learner_{slug}.sqlite")
               if run.startswith("L")
               else os.path.join(art, f"sidecar_{slug}_{run}.sqlite"))
    text = build_run_config(baseline, run, sidecar)
    check_run_config(text, run, baseline)
    partial = prepare_resume(run, run_id, sidecar, art, slug, baseline,
                             args.tag)
    if partial:
        print(f"resume {run}: earlier partial log moved to {partial}",
              flush=True)
    with open(smoke.CONFIG_PATH, "w", encoding="utf-8") as fh:
        fh.write(text)
    with open(os.path.join(art, f"config_{slug}_{run}.yaml"), "w") as fh:
        fh.write(text)
    kernel_log = os.path.join(art, f"kernel_{slug}_{run}.log")
    harness_log = os.path.join(art, f"harness_{slug}_{run}.log")
    out_dir = os.path.join("results", "pilot", args.tag, f"{slug}_{run}")
    ep = os.path.join(smoke.EPISODE_DIR, f"{run_id}.jsonl")
    t0 = time.time()
    proc = smoke.start_kernel(kernel_log)
    ok, msg, applied = False, "kernel did not start", None
    try:
        if smoke.wait_kernel_ready(timeout_s=180):
            cmd = harness_cmd(run, args, run_id, out_dir)
            with open(harness_log, "w", encoding="utf-8") as fh:
                rc, stalled = run_with_watchdog(
                    cmd, fh, ep, stall_s=args.stall_minutes * 60)
            ok, msg = rc == 0 and not stalled, f"harness exited {rc}"
            if stalled:
                msg = (f"stalled: no trial finished for "
                       f"{args.stall_minutes} min (harness stopped)")
            if os.path.exists(ep):
                smoke._wait_for_usage_events(ep, timeout_s=120)
                if run.startswith("L"):
                    want = _rewarded(ep)
                    applied = _wait_learner(sidecar, run_id, want)
                    if applied < want:
                        ok = False
                        msg += (f"; fast loop applied {applied}/{want} "
                                "trials before teardown")
    finally:
        left_ok, left_msg = smoke.stop_kernel(proc)
        users = smoke._user_ids_in_log(ep) if os.path.exists(ep) else []
        dropped = smoke.drop_scratch_collections(run_id, users)
    return {"model": args.model, "run": run, "run_id": run_id, "ok": ok,
            "msg": msg, "no_kernel_leftover": left_ok,
            "leftover_msg": left_msg, "dropped_collections": dropped,
            "episode_log": ep, "sidecar": sidecar,
            "fast_loop_applied": applied,
            "results_dir": os.path.join(smoke.CEREBRUM_DIR, out_dir),
            "seconds": round(time.time() - t0)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--model", required=True, choices=sorted(MODEL_ARG))
    ap.add_argument("--runs", default=",".join(RUNS))
    ap.add_argument("--users", type=int, default=20)
    ap.add_argument("--interactions", type=int, default=12)
    ap.add_argument("--judge", default="gpt-5.4:azure")
    ap.add_argument("--dataset", default=smoke.DEFAULT_DATASET)
    ap.add_argument("--missing-facts", default="all",
                    help="missing-fact judge: off | all | sample:<p> "
                         "(Subtask 16 follow-up: on for every trial)")
    ap.add_argument("--missing-facts-model", default="gpt-5.4:azure")
    ap.add_argument("--stall-minutes", type=float, default=15.0,
                    help="stop a run when no trial finishes for this long")
    ap.add_argument("--retries", type=int, default=2,
                    help="re-run a failed or stalled run this many times")
    ap.add_argument("--dry-run", action="store_true",
                    help="build and check every run's config only")
    args = ap.parse_args(argv)
    # SIGTERM / SIGHUP -> SystemExit, so the finally blocks still stop
    # the kernel and restore the config.
    import signal
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(143))
    art = os.path.join(_ROOT, "logs", "pilot", args.tag)
    os.makedirs(art, exist_ok=True)
    backup = os.path.join(art, "config.yaml.pre")
    if not os.path.exists(backup):
        shutil.copy2(smoke.CONFIG_PATH, backup)
    baseline = open(backup, encoding="utf-8").read()
    want_hash = _sha(backup)
    slug = hr._slug(args.model)
    runs = [r for r in args.runs.split(",") if r]
    if args.dry_run:
        for run in runs:
            text = build_run_config(baseline, run, "/tmp/dry.sqlite")
            check_run_config(text, run, baseline)
            print(f"[PASS] {run}: config builds and matches the design")
        return 0
    status = 0
    try:
        for run in runs:
            marker = os.path.join(art, f"done_{slug}_{run}.json")
            if os.path.exists(marker):
                print(f"skip {run} (done)", flush=True)
                continue
            if run.startswith("L"):
                prev = [p for p in ("L1", "L2", "L3") if p < run]
                missing = [p for p in prev if not os.path.exists(
                    os.path.join(art, f"done_{slug}_{p}.json"))]
                if missing:
                    print(f"STOPPED: {run} needs {missing} first",
                          flush=True)
                    return 4
            if not hr._on_ac():
                print("STOPPED: on battery", flush=True)
                return 3
            for attempt in range(args.retries + 1):
                if not hr._on_ac():
                    print("STOPPED: on battery", flush=True)
                    return 3
                print(f"start {args.model} {run} {time.ctime()}"
                      + (f" (retry {attempt})" if attempt else ""),
                      flush=True)
                res = run_one(run, args, art, baseline)
                print(json.dumps(res), flush=True)
                if res["ok"] and res["no_kernel_leftover"]:
                    break
            if res["ok"] and res["no_kernel_leftover"]:
                with open(marker, "w") as fh:
                    json.dump(res, fh, indent=2)
            else:
                status = 1
                print(f"FAILED {run}: {res['msg']}", flush=True)
                if run.startswith("L"):
                    return status   # later passes need this one
    finally:
        shutil.copy2(backup, smoke.CONFIG_PATH)
        ok = _sha(smoke.CONFIG_PATH) == want_hash
        print(f"config restored, hash ok={ok}", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
