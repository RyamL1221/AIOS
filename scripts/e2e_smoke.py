#!/usr/bin/env python3
"""End-to-end smoke suite (Subtask 9 dev-monitoring).

Runs every gate mode end to end against the REAL kernel and checks every
invariant built so far. THIS script — not the unit-test suite — is "the
smoke suite" from now on.

For each selected mode (``none`` | ``static`` | ``linucb`` | ``native``):

  1. Back up ``aios/config/config.yaml`` and write that mode's config
     (surgical, targeted key edits on the live baseline text).
  2. Start the kernel, wait until ``/status`` is ready, and verify
     ``/memory/gating_status`` matches the mode.
  3. Run the harness for 1 user x 2 interactions with run id
     ``smoke_<mode>_<ts>``, using the method each mode's pre-flight check
     expects: ``kernel_shared`` (none, native), ``kernel_shared_tuned``
     (static), ``kernel_shared_adaptive`` (linucb).
  4. Run the episode invariant checker (``scripts/check_episodes.py``) on
     the run's episode log.
  5. Cross-check the final ``store_count`` against a direct store count
     for the scoped user.
  6. Scan the run's kernel log for ERROR lines / tracebacks.
  7. In a ``finally`` block (so it happens even on failure): stop the
     kernel — it runs in its own process group, which is SIGTERMed, given
     10 seconds, then SIGKILLed, and the ``no_kernel_leftover`` check
     verifies no kernel process from the run remains — drop scratch
     Chroma collections for the run, and restore the config
     BYTE-IDENTICAL.

All artifacts land under ``logs/smoke/<ts>/``. A mode x check table is
printed; the process exits nonzero on any failure.

Every run points ``memory.gate_learner.sidecar_path`` at a scratch file
under the artifacts directory, so smoke runs never write shadow rows into
the development sidecar; the ``shadow_store`` check confirms every
novelty-gate reject's ``shadow_id`` has a row there.

``--probation-pass`` adds one more run after the selected modes: static
mode with ``memory.write_tiers.probation_band`` set, 4 interactions, and
a ``probation_accounting`` check that every memory admitted on probation
is accounted for — promoted to active, still on probation, or expired
into the shadow store — with valid ``tier`` events.

Every run also turns the learner's fast loop on (Subtask 14,
``memory.gate_learner.fast_loop.enabled``; ``--no-fast-loop`` leaves it
as the baseline has it): the episode checker runs its ``fast_loop``
check against the scratch sidecar, and ``fast_loop_replay_equal``
replays the run's log into a second scratch sidecar and requires the two
to hold identical fast-loop statistics.

``--dry-run`` only validates (does not apply) the configs it would write
for each mode — no kernel, no harness, no config mutation.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from typing import Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scripts.check_episodes import check_log, format_report  # noqa: E402

CONFIG_PATH = os.path.join(_ROOT, "aios", "config", "config.yaml")
KERNEL_URL = "http://localhost:8000"
EPISODE_DIR = os.path.join(_ROOT, "logs", "episodes")
CHROMA_DIR = os.path.join(_ROOT, ".mem0", "chroma")

# Default Cerebrum checkout (sibling of the AIOS repo).
CEREBRUM_DIR = os.path.abspath(os.path.join(_ROOT, "..", "Cerebrum"))

# The fixed benchmark dataset every smoke run replays (dev split), so
# runs are compared on the same users (Subtask 13).
DEFAULT_DATASET = os.path.join(
    CEREBRUM_DIR, "benchmarks", "shared_memory", "datasets", "pm_v1.json")
DEFAULT_SPLIT = "dev"
# Memory types the agents keep as ONE memory per user (upsert).
SINGLE_MEMORY_TYPES = ("profile", "task_context")

# Method the harness pre-flight expects per mode.
_METHOD_FOR_MODE = {
    "none": "kernel_shared",
    "native": "kernel_shared",
    "static": "kernel_shared_tuned",
    "linucb": "kernel_shared_adaptive",
    "learner": "kernel_shared_learner",
}

# Expected gating_status fields per mode (mirrors the harness).
_GATING_EXPECT = {
    "none": {"adaptive_policy_enabled": False,
             "static_thresholds_enabled": False},
    "static": {"adaptive_policy_enabled": False,
               "static_thresholds_enabled": True},
    "linucb": {"adaptive_policy_enabled": True},
    "native": {"adaptive_policy_enabled": False,
               "static_thresholds_enabled": False},
    "learner": {"adaptive_policy_enabled": False,
                "static_thresholds_enabled": False,
                "policy_mode": "learner"},
}

MODES = ("none", "static", "linucb", "native", "learner")

# The learner mode (Subtask 16): batch loop on with a batch every
# LEARNER_BATCH_SIZE trials, short guardrail windows and a low evidence
# bar so a 4-interaction run exercises batches, proposals and a guardrail
# verdict; exploration capped at LEARNER_EXPLORE_RATE.
LEARNER_BATCH = {"enabled": "true", "batch_size": "2", "guard_window": "2",
                 "reference_window": "2", "min_evidence": "2",
                 "explore_rate": "0.25"}
LEARNER_EXPLORE_RATE = 0.25
LEARNER_INTERACTIONS = 6
# The learner run always runs the missing-fact judge on every trial
# (Subtask 16 follow-up: misses are the learner's loosening and
# displacement signal), with --missing-facts-model if given, else the
# harness default (the judge model).
LEARNER_MISSING_FACTS = "all"


def missing_facts_for(mode: str, cli_value: str) -> str:
    """The missing-fact setting a mode's run uses: the CLI value, except
    that the learner run never runs without the judge."""
    if mode == "learner" and (not cli_value or cli_value == "off"):
        return LEARNER_MISSING_FACTS
    return cli_value


# --------------------------------------------------------------------------
# Config editing — surgical, targeted, so restore is byte-identical from
# the saved backup (we only ever WRITE a derived variant; RESTORE copies
# the original bytes back).
# --------------------------------------------------------------------------
def _set_first_key_after(text: str, header: str, key: str, value: str) -> str:
    """Replace the first ``<indent><key>: <...>`` line after a ``header:``
    line, preserving indentation and any trailing inline comment."""
    lines = text.splitlines(keepends=True)
    out = []
    seen_header = False
    done = False
    hdr_re = re.compile(r"^(\s*)" + re.escape(header) + r":\s*(#.*)?$")
    key_re = re.compile(r"^(\s*)" + re.escape(key) + r":\s*([^#\n]*)(#.*)?$")
    for line in lines:
        if not seen_header and hdr_re.match(line):
            seen_header = True
            out.append(line)
            continue
        if seen_header and not done:
            m = key_re.match(line)
            if m:
                indent, _old, comment = m.group(1), m.group(2), m.group(3)
                comment = (" " + comment.rstrip()) if comment else ""
                nl = "\n" if line.endswith("\n") else ""
                out.append(f"{indent}{key}: {value}{comment}{nl}")
                done = True
                continue
        out.append(line)
    if not done:
        raise RuntimeError(
            f"could not set {header}.{key} (header or key not found)"
        )
    return "".join(out)


def build_mode_config(baseline_text: str, mode: str,
                      sidecar_path: Optional[str] = None,
                      probation_band: Optional[float] = None,
                      fast_loop: Optional[bool] = None,
                      novelty_threshold: Optional[float] = None) -> str:
    """Return the config text for ``mode``, derived from the live baseline.

    Edits only the gating knobs; everything else (provider, personalization,
    thresholds, model list) is left exactly as the baseline has it.
    ``sidecar_path`` redirects the learner sidecar (shadow store) to a
    scratch file; ``probation_band`` sets the write-tier band (the
    probation pass); ``fast_loop`` sets
    ``memory.gate_learner.fast_loop.enabled``. Each is left as the
    baseline has it when None.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    text = baseline_text
    # gate_policy.mode: native forces the gates off (none).
    gp_mode = "none" if mode == "native" else mode
    text = _set_first_key_after(text, "gate_policy", "mode", f'"{gp_mode}"')
    if mode == "learner":
        # Learner mode needs the fast loop and the batch loop on.
        fast_loop = True
        for key, value in LEARNER_BATCH.items():
            text = _set_first_key_after(text, "batch_loop", key, value)
    # adaptive_policy.enabled (master switch for linucb).
    text = _set_first_key_after(
        text, "adaptive_policy", "enabled",
        "true" if mode == "linucb" else "false",
    )
    # static_thresholds.enabled (master switch for static).
    text = _set_first_key_after(
        text, "static_thresholds", "enabled",
        "true" if mode == "static" else "false",
    )
    # mem0.mode: native vs kernel.
    text = _set_first_key_after(
        text, "mem0", "mode", '"native"' if mode == "native" else '"kernel"'
    )
    # gate_trace.enabled: off for smoke (leftover live-verify flag).
    try:
        text = _set_first_key_after(text, "gate_trace", "enabled", "false")
    except RuntimeError:
        pass  # gate_trace block may be absent; fine.
    if sidecar_path is not None:
        import json
        text = _set_first_key_after(
            text, "gate_learner", "sidecar_path", json.dumps(sidecar_path))
    if probation_band is not None:
        text = _set_first_key_after(
            text, "write_tiers", "probation_band", repr(float(probation_band)))
    if fast_loop is not None:
        text = _set_first_key_after(
            text, "fast_loop", "enabled", "true" if fast_loop else "false")
    if novelty_threshold is not None:
        # A fixed static novelty threshold for every model (default, no
        # per-model overrides): the probation pass tests the mechanism
        # and must not depend on the tuned baseline's values.
        text = _set_first_key_after(
            text, "novelty_threshold", "default", repr(float(novelty_threshold)))
        text = _set_first_key_after(
            text, "novelty_threshold", "overrides", "[]")
    return text


def _assert_config_consistent(text: str, mode: str) -> None:
    """Validate that a built mode config has no gate_policy conflict that
    would fail kernel startup (the derive_mode conflict rules)."""
    def _val(header, key):
        m = re.search(
            r"^\s*" + re.escape(header) + r":\s*$.*?^\s*" + re.escape(key)
            + r":\s*([^\s#]+)",
            text, re.MULTILINE | re.DOTALL,
        )
        return m.group(1).strip().strip('"') if m else None

    gp = _val("gate_policy", "mode")
    adaptive = _val("adaptive_policy", "enabled")
    static = _val("static_thresholds", "enabled")
    mem0_mode = _val("mem0", "mode")
    expected_gp = "none" if mode == "native" else mode
    problems = []
    if gp != expected_gp:
        problems.append(f"gate_policy.mode={gp} (want {expected_gp})")
    if mode == "linucb" and adaptive != "true":
        problems.append(f"adaptive_policy.enabled={adaptive} (want true)")
    if mode != "linucb" and adaptive == "true":
        problems.append(
            f"adaptive_policy.enabled={adaptive} conflicts with mode {mode}"
        )
    if mode == "static" and static != "true":
        problems.append(f"static_thresholds.enabled={static} (want true)")
    if mode != "static" and static == "true":
        problems.append(
            f"static_thresholds.enabled={static} conflicts with mode {mode}"
        )
    want_mem0 = "native" if mode == "native" else "kernel"
    if mem0_mode != want_mem0:
        problems.append(f"mem0.mode={mem0_mode} (want {want_mem0})")
    if problems:
        raise AssertionError(
            f"[{mode}] inconsistent config: " + "; ".join(problems)
        )


# --------------------------------------------------------------------------
# Kernel lifecycle
# --------------------------------------------------------------------------
def _http_json(url: str, timeout: float = 5.0):
    import json
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_kernel_ready(timeout_s: float = 90.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            d = _http_json(f"{KERNEL_URL}/status", timeout=3.0)
            if isinstance(d, dict) and d.get("status") == "ok":
                return True
        except Exception:
            pass
        time.sleep(2.0)
    return False


def _ps_table() -> List[Tuple[int, int, str]]:
    """``(pid, ppid, command)`` for every process."""
    try:
        out = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,command="], capture_output=True,
            text=True, timeout=10,
        ).stdout
    except Exception:
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            rows.append((int(parts[0]), int(parts[1]),
                         parts[2] if len(parts) > 2 else ""))
    return rows


def _process_tree(root_pid: int) -> set:
    """``root_pid`` plus every live descendant (by parent chain) — the
    processes that belong to this run's kernel, including any that left
    its process group."""
    children: Dict[int, List[int]] = {}
    for pid, ppid, _ in _ps_table():
        children.setdefault(ppid, []).append(pid)
    tree, stack = {root_pid}, [root_pid]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in tree:
                tree.add(child)
                stack.append(child)
    return tree


def _alive_pids(pids) -> List[int]:
    live = {pid for pid, _, _ in _ps_table()}
    return sorted(p for p in pids if p in live)


def _kernel_launch_pids() -> set:
    """Pids of processes launched as the kernel app, i.e. with a
    ``runtime.launch:<app>`` argument (``uvicorn runtime.launch:app``).
    Used only to REPORT a leftover, never to pick what to signal."""
    return {
        pid for pid, _, command in _ps_table()
        if any(arg.startswith("runtime.launch:") for arg in command.split())
    }


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_group_gone(proc: subprocess.Popen, pgid: int,
                     timeout_s: float) -> bool:
    """Poll until no process is left in ``pgid`` (reaping the leader so a
    zombie does not keep the group alive). True when the group is gone."""
    deadline = time.time() + timeout_s
    while True:
        proc.poll()
        if not _group_alive(pgid):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def start_kernel(log_path: str,
                 cmd: Optional[List[str]] = None) -> subprocess.Popen:
    """Start the kernel in ITS OWN process group (``start_new_session``
    makes it a session + group leader, so pgid == pid) so teardown can
    signal the kernel and everything it spawned as one unit. ``cmd``
    overrides the launch command (tests use a fake kernel)."""
    preexisting = _kernel_launch_pids()
    log_fh = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd or [sys.executable, "-m", "uvicorn", "runtime.launch:app",
                "--host", "0.0.0.0", "--port", "8000"],
        cwd=_ROOT, stdout=log_fh, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    proc._log_fh = log_fh  # type: ignore[attr-defined]
    # Captured NOW: once the leader exits and is reaped, getpgid(pid)
    # fails, and children it left behind could no longer be signalled.
    proc._pgid = proc.pid  # type: ignore[attr-defined]
    # Kernel processes that were already running are not ours to judge.
    proc._preexisting = preexisting  # type: ignore[attr-defined]
    return proc


def stop_kernel(proc: Optional[subprocess.Popen],
                term_wait_s: float = 10.0) -> Tuple[bool, str]:
    """Reap the kernel's whole process group and verify nothing is left.

    SIGTERM the group, wait up to ``term_wait_s`` for every member to
    exit, then SIGKILL the group. A descendant that left the group (e.g.
    by calling setsid) is SIGKILLed by pid. Only the kernel's own process
    tree is ever signalled. Returns the ``no_kernel_leftover`` check:
    ``(True, ...)`` only when the group is gone, none of the tree's
    processes is alive, and no kernel launch that was not already
    running before this run remains.
    """
    if proc is None:
        return True, "no kernel was started"
    pgid = getattr(proc, "_pgid", proc.pid)
    preexisting = getattr(proc, "_preexisting", set())
    # Snapshot the tree BEFORE signalling: once the leader dies its
    # children are re-parented and can no longer be traced to it.
    tree = _process_tree(proc.pid)
    how = "exited on SIGTERM"
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        how = "already exited"
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    if not _wait_group_gone(proc, pgid, term_wait_s):
        how = f"SIGKILLed after {term_wait_s:g}s"
        try:
            os.killpg(pgid, signal.SIGKILL)
        except Exception:
            pass
        _wait_group_gone(proc, pgid, 5.0)
    try:
        proc.wait(timeout=5)
    except Exception:
        pass
    try:
        proc._log_fh.close()  # type: ignore[attr-defined]
    except Exception:
        pass

    strays = _alive_pids(tree)
    if strays:
        how += f"; {len(strays)} descendant(s) outside the group SIGKILLed"
        for pid in strays:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
        deadline = time.time() + 5.0
        while time.time() < deadline and _alive_pids(tree):
            time.sleep(0.2)
    leftover = sorted(set(_alive_pids(tree))
                      | (_kernel_launch_pids() - preexisting))
    if _group_alive(pgid) or leftover:
        return False, (
            f"kernel processes remain after teardown: pgid {pgid} "
            f"alive={_group_alive(pgid)}, pids={leftover}")
    return True, f"process group {pgid} reaped ({how}); no kernel process left"


def gating_matches(mode: str) -> Tuple[bool, str]:
    try:
        d = _http_json(f"{KERNEL_URL}/memory/gating_status", timeout=5.0)
    except Exception as e:
        return False, f"gating_status unreachable: {e}"
    expect = _GATING_EXPECT[mode]
    mismatch = [
        f"{k}: want {v!r} got {d.get(k)!r}"
        for k, v in expect.items()
        if (d.get(k) is not v if isinstance(v, bool) else d.get(k) != v)
    ]
    if mismatch:
        return False, "; ".join(mismatch)
    return True, f"gating_status matches {mode}: {expect}"


# --------------------------------------------------------------------------
# Harness
# --------------------------------------------------------------------------
def run_harness(mode: str, run_id: str, model: str, judge_model: str,
                log_path: str, out_dir: str,
                missing_facts: str = "off",
                missing_facts_model: Optional[str] = None,
                interactions: int = 2,
                dataset: Optional[str] = None,
                split: str = DEFAULT_SPLIT) -> Tuple[bool, str]:
    method = _METHOD_FOR_MODE[mode]
    venv_py = os.path.join(CEREBRUM_DIR, ".venv", "bin", "python")
    py = venv_py if os.path.exists(venv_py) else sys.executable
    cmd = [
        py, "-m", "benchmarks.shared_memory.run_evaluation",
        "--method", method,
        "--users", "1", "--interactions-per-user", str(interactions),
        "--assistant-model", model,
        "--judge-model", judge_model,
        "--run-id", run_id,
        "--output", os.path.join("results", run_id),
    ]
    if missing_facts and missing_facts != "off":
        cmd += ["--missing-facts", missing_facts]
        if missing_facts_model:
            cmd += ["--missing-facts-model", missing_facts_model]
    if dataset:
        # Replay the fixed dataset: no synthetic-data generation.
        cmd += ["--dataset", dataset, "--split", split]
    with open(log_path, "w", encoding="utf-8") as fh:
        proc = subprocess.run(
            cmd, cwd=CEREBRUM_DIR, stdout=fh, stderr=subprocess.STDOUT,
            timeout=1800,
        )
    if proc.returncode != 0:
        return False, f"harness exited {proc.returncode} (method={method})"
    return True, f"harness ok (method={method})"


# --------------------------------------------------------------------------
# Store-count cross-check + scratch cleanup
# --------------------------------------------------------------------------
def _wait_for_usage_events(episode_log: str, timeout_s: float = 30.0) -> None:
    """Wait until every trial in ``episode_log`` that has a ``response``
    event also has a ``usage`` event (the usage labeler is a post-response
    daemon). Bounded; returns early once satisfied, or on timeout.
    """
    import json
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not os.path.exists(episode_log):
            time.sleep(1.0)
            continue
        resp_trials, usage_trials = set(), set()
        try:
            for line in open(episode_log, encoding="utf-8"):
                d = json.loads(line)
                tid = str(d.get("trial_id"))
                if d.get("event") == "response":
                    resp_trials.add(tid)
                elif d.get("event") == "usage":
                    usage_trials.add(tid)
        except Exception:
            time.sleep(1.0)
            continue
        if resp_trials and resp_trials <= usage_trials:
            return
        time.sleep(1.0)


def _user_ids_in_log(episode_log: str) -> List[str]:
    import json
    users = []
    seen = set()
    for line in open(episode_log, encoding="utf-8"):
        d = json.loads(line)
        u = d.get("user_id")
        if u and u not in seen:
            seen.add(u)
            users.append(u)
    return users


def _collection_name_for_user(user_id: str) -> Optional[str]:
    """Resolve the exact ChromaDB collection name Mem0 uses for
    ``user_id`` via the provider's own sanitizer (handles the 63-char
    truncation + hash suffix), so smoke matches are exact rather than
    substring guesses."""
    try:
        from aios.memory.providers.mem0 import Mem0Provider
        prov = Mem0Provider.__new__(Mem0Provider)
        prov._default_collection_prefix = "mem0_memories"
        return prov._collection_name_for_user(user_id)
    except Exception:
        return None


def direct_store_count(user_id: str) -> Optional[int]:
    """Count stored memories for ``user_id`` directly from ChromaDB
    (ungated). Returns None if the collection can't be read."""
    try:
        import chromadb
        client = chromadb.PersistentClient(path=CHROMA_DIR)
        name = _collection_name_for_user(user_id)
        existing = {c.name for c in client.list_collections()}
        if name and name in existing:
            return client.get_collection(name).count()
        # Fallback: substring match on the sanitized prefix.
        san = re.sub(r"[^A-Za-z0-9_-]", "_", user_id)[:40]
        for cname in existing:
            if san and san in cname:
                return client.get_collection(cname).count()
        return None
    except Exception:
        return None


def direct_store_types(user_id: str) -> Optional[Dict[str, int]]:
    """Stored memories of ``user_id`` per ``memory_type``, read directly
    from ChromaDB. Returns None if the collection can't be read."""
    try:
        import chromadb
        client = chromadb.PersistentClient(path=CHROMA_DIR)
        name = _collection_name_for_user(user_id)
        if not name or name not in {
                c.name for c in client.list_collections()}:
            return None
        got = client.get_collection(name).get(include=["metadatas"])
        counts: Dict[str, int] = {}
        for meta in got.get("metadatas") or []:
            mtype = (meta or {}).get("memory_type") or ""
            counts[mtype] = counts.get(mtype, 0) + 1
        return counts
    except Exception:
        return None


def _check_single_memory_upsert(
    episode_log: str, store_types=direct_store_types,
) -> Tuple[bool, str]:
    """Kernel-mode upsert check (Subtask 13): per user the store holds
    at most one profile and one task_context memory, and once a user has
    one, every later write of that type is an ``update`` or a ``noop``
    (never another memory)."""
    import json
    problems: List[str] = []
    stored: set = set()             # (user, type) with an admitted write
    decisions: Dict[str, int] = {}
    users: List[str] = []
    for line in open(episode_log, encoding="utf-8"):
        d = json.loads(line)
        if d.get("event") != "write":
            continue
        user, mtype = d.get("user_id"), d.get("memory_type")
        if user and user not in users:
            users.append(user)
        if mtype not in SINGLE_MEMORY_TYPES:
            continue
        decision = d.get("decision")
        decisions[decision] = decisions.get(decision, 0) + 1
        key = (user, mtype)
        if key in stored and decision not in ("update", "noop"):
            problems.append(
                f"{str(user)[:24]}: {mtype} write at trial "
                f"{d.get('trial_id')!r} is {decision!r} though one is "
                "already stored")
        if decision == "admit":
            stored.add(key)
    if not users:
        return False, "no write events"
    readable = 0
    for user in users:
        counts = store_types(user)
        if counts is None:
            continue
        readable += 1
        for mtype in SINGLE_MEMORY_TYPES:
            if counts.get(mtype, 0) > 1:
                problems.append(
                    f"{user[:24]}: {counts[mtype]} {mtype} memories "
                    "in the store")
    if not readable:
        problems.append("no user's store could be read")
    if problems:
        return False, "; ".join(problems[:4]) + (
            f" (+{len(problems) - 4} more)" if len(problems) > 4 else "")
    summary = ", ".join(f"{k}={v}" for k, v in sorted(decisions.items()))
    return True, (f"{len(users)} user(s): at most one profile and one "
                  f"task_context stored; profile/task writes: {summary}")


def store_count_crosscheck(episode_log: str) -> Tuple[bool, str]:
    import json
    # final store_count per user from the log
    final: Dict[str, int] = {}
    for line in open(episode_log, encoding="utf-8"):
        d = json.loads(line)
        if d.get("event") == "store_count":
            u = d.get("user_id")
            if u is not None:
                final[u] = d.get("stored_count")
    if not final:
        return False, "no store_count events to cross-check"
    msgs = []
    ok = True
    for user, logged in final.items():
        direct = direct_store_count(user)
        if direct is None:
            msgs.append(f"{user[:30]}: logged={logged} direct=UNREADABLE")
            # Unreadable store is not a hard failure of the invariant;
            # flag it but keep going.
            continue
        if direct != logged:
            ok = False
            msgs.append(f"{user[:30]}: logged={logged} direct={direct} MISMATCH")
        else:
            msgs.append(f"{user[:30]}: logged={logged}==direct")
    return ok, "; ".join(msgs)


def _check_miss_pass(episode_log: str) -> Tuple[bool, str]:
    """Confirm the missing-fact pass exercised the miss path: some reward
    reported missing_facts and the matching miss events are present and
    count-consistent, every miss event carries a STRING trial_id, and
    every miss carries the value evidence (the fact's ``fact_value`` and,
    when it matched something, a valid ``match_rule``). If NO trial had
    any missing facts (the judge found none this short run), that's an
    acceptable no-op pass."""
    import json
    from aios.memory.learner.attribution import MATCH_RULES
    total_missing = 0
    misses = []
    try:
        for line in open(episode_log, encoding="utf-8"):
            d = json.loads(line)
            if d.get("event") == "reward":
                total_missing += len(d.get("missing_facts") or [])
            elif d.get("event") == "miss":
                misses.append(d)
    except Exception as e:
        return False, f"could not read episode log: {e}"
    if total_missing == 0:
        return True, "judge ran; no missing facts found this run (no-op ok)"
    if len(misses) != total_missing:
        return False, (
            f"{len(misses)} miss events but {total_missing} missing "
            "facts reported")
    problems = []
    rules: Dict[str, int] = {}
    for m in misses:
        if not isinstance(m.get("trial_id"), str):
            problems.append(f"non-string trial_id {m.get('trial_id')!r}")
        if not m.get("fact_value"):
            problems.append(f"fact {m.get('fact_id')!r} has no fact_value")
        rule = m.get("match_rule")
        if m.get("attribution") == "never_written":
            if rule is not None:
                problems.append(f"never_written with match_rule {rule!r}")
        elif rule not in MATCH_RULES:
            problems.append(f"invalid match_rule {rule!r}")
        rules[str(rule)] = rules.get(str(rule), 0) + 1
    if problems:
        return False, "; ".join(problems[:5])
    return True, (
        f"{len(misses)} miss events for {total_missing} missing facts; "
        "string trial_ids; fact_value on all; match_rule "
        + ", ".join(f"{k}={v}" for k, v in sorted(rules.items())))


def _shadow_setting(config_text: str) -> bool:
    """``memory.write_tiers.shadow`` in a config text (default True)."""
    try:
        import yaml
        memory = (yaml.safe_load(config_text) or {}).get("memory", {}) or {}
        return bool((memory.get("write_tiers", {}) or {}).get("shadow", True))
    except Exception:
        return True


def _check_shadow_store(episode_log: str, sidecar_path: str,
                        shadow_on: bool) -> Tuple[bool, str]:
    """Every novelty-gate reject's ``shadow_id`` has a ``rejected`` row
    in the run's scratch sidecar, holding the rejected text."""
    import json
    rejects = []
    for line in open(episode_log, encoding="utf-8"):
        d = json.loads(line)
        if (d.get("event") == "write" and d.get("decision") == "reject"
                and d.get("max_sim") is not None):
            rejects.append(d)
    if not shadow_on:
        return True, "shadow store off"
    if not rejects:
        return True, "no novelty-gate rejects this run"
    if not os.path.exists(sidecar_path):
        return False, f"{len(rejects)} rejects but no sidecar at {sidecar_path}"
    from aios.memory.learner.store import LearnerStore
    store = LearnerStore(sidecar_path)
    try:
        bad = []
        for r in rejects:
            row = store.get_shadow(r.get("shadow_id") or "")
            if row is None:
                bad.append(f"no shadow row for reject in trial "
                           f"{r.get('trial_id')!r}")
            elif row.text != (r.get("memory_text") or "") or (
                    row.reason != "rejected"):
                bad.append(f"shadow row {row.shadow_id} does not match "
                           "its write event")
    finally:
        store.close()
    if bad:
        return False, "; ".join(bad[:5])
    return True, f"{len(rejects)} novelty rejects, all in the shadow store"


def _check_probation_accounting(episode_log: str,
                                sidecar_path: str) -> Tuple[bool, str]:
    """Every memory admitted on probation is accounted for: promoted
    (store tier ``active``), still on probation, or expired (store tier
    ``expired`` with a ``probation_expired`` shadow row) — and its tier
    event agrees with the sidecar. Fails if the pass admitted nothing on
    probation (it would have exercised nothing)."""
    import json
    probation, tier_events = [], {}
    for line in open(episode_log, encoding="utf-8"):
        d = json.loads(line)
        if (d.get("event") == "write" and d.get("decision") == "admit"
                and d.get("tier") == "probation"):
            probation.append(d.get("memory_id"))
        elif d.get("event") == "tier":
            tier_events[d.get("memory_id")] = d
    if not probation:
        return False, "no write was admitted on probation"
    if not os.path.exists(sidecar_path):
        return False, f"no sidecar at {sidecar_path}"
    from aios.memory.learner.store import LearnerStore
    store = LearnerStore(sidecar_path)
    counts = {"active": 0, "probation": 0, "expired": 0}
    bad = []
    try:
        for mid in probation:
            stat = store.get_memory_stats(mid)
            event = tier_events.get(mid)
            tier = stat.tier if stat else None
            if tier not in counts:
                bad.append(f"{mid}: sidecar tier {tier!r}")
                continue
            counts[tier] += 1
            want = {"active": "promote", "expired": "expire",
                    "probation": None}[tier]
            got = event.get("action") if event else None
            if got != want:
                bad.append(f"{mid}: sidecar tier {tier} but tier event "
                           f"{got!r}")
            if tier == "expired":
                row = store.get_shadow((event or {}).get("shadow_id") or "")
                if row is None or row.reason != "probation_expired":
                    bad.append(f"{mid}: expired but no probation_expired "
                               "shadow row")
        extra = set(tier_events) - set(probation)
        if extra:
            bad.append(f"tier events for non-probation ids {sorted(extra)}")
    finally:
        store.close()
    if bad:
        return False, "; ".join(bad[:5])
    return True, (
        f"{len(probation)} probation memories: {counts['active']} promoted, "
        f"{counts['probation']} still on probation, {counts['expired']} "
        "expired into shadow")


def drop_scratch_collections(run_id: str, user_ids: Optional[List[str]] = None) -> int:
    """Delete Chroma collections created by this smoke run.

    Resolves exact collection names from the run's ``user_ids`` (via the
    provider sanitizer, which truncates+hashes long names so the run_id
    is NOT a literal substring of the collection name), and also matches
    any collection whose name contains the run_id's early, non-truncated
    segment as a fallback. Returns the number dropped.
    """
    try:
        import chromadb
        client = chromadb.PersistentClient(path=CHROMA_DIR)
        existing = {c.name for c in client.list_collections()}
        targets = set()
        for uid in (user_ids or []):
            name = _collection_name_for_user(uid)
            if name and name in existing:
                targets.add(name)
        # Fallback: the first ~30 chars of the sanitized run_id usually
        # survive truncation (the hash lands at the tail).
        run_frag = re.sub(r"[^A-Za-z0-9_-]", "_", run_id)[:30]
        for cname in existing:
            if run_frag and run_frag in cname:
                targets.add(cname)
        dropped = 0
        for cname in targets:
            try:
                client.delete_collection(cname)
                dropped += 1
            except Exception:
                pass
        return dropped
    except Exception:
        return 0


# --------------------------------------------------------------------------
# Kernel-log error scan
# --------------------------------------------------------------------------
def scan_kernel_log(log_path: str) -> Tuple[bool, str]:
    if not os.path.exists(log_path):
        return False, "kernel log missing"
    errors = 0
    tracebacks = 0
    examples: List[str] = []
    for line in open(log_path, encoding="utf-8", errors="replace"):
        if "Traceback (most recent call last)" in line:
            tracebacks += 1
            if len(examples) < 3:
                examples.append(line.strip()[:160])
        elif re.search(r"\bERROR\b", line) and "ERROR:" not in line[:6]:
            # count log-level ERROR lines (not the string in a message
            # start). Keep simple: any ' - ERROR - ' style.
            if " ERROR " in line or "- ERROR -" in line:
                errors += 1
                if len(examples) < 3:
                    examples.append(line.strip()[:160])
    if errors or tracebacks:
        return False, (
            f"{errors} ERROR lines, {tracebacks} tracebacks; "
            + " | ".join(examples)
        )
    return True, "no ERROR lines or tracebacks"


# --------------------------------------------------------------------------
# Per-mode run
# --------------------------------------------------------------------------
def _check_learner(episode_log: str, report) -> Tuple[bool, str]:
    """At least one batch ran, and the checker's learner checks
    (batch_events, explore_share, batch_loop) passed."""
    import json
    batches = explores = 0
    with open(episode_log, encoding="utf-8") as fh:
        for line in fh:
            ev = json.loads(line).get("event")
            batches += ev == "batch"
            explores += ev == "explore"
    by_name = {r.name: r for r in report.results}
    problems = [f"{n}: {by_name[n].detail}" for n in
                ("batch_events", "explore_share", "batch_loop")
                if n not in by_name or not by_name[n].passed]
    if batches == 0:
        problems.insert(0, "no batch events")
    if problems:
        return False, "; ".join(problems)
    return True, (f"{batches} batch(es), {explores} exploring trial(s); "
                  + by_name["batch_loop"].detail)


CHECK_NAMES = (
    "config_consistent", "gating_status", "harness", "episode_invariants",
    "store_count_crosscheck", "kernel_log_clean", "miss_events_present",
    "upsert_single_memory", "shadow_store", "probation_accounting",
    "fast_loop_replay_equal", "learner_batch_loop", "no_kernel_leftover",
)

# The probation pass (--probation-pass): static mode with this band and a
# fixed novelty threshold of 0.6 (the value the pass was designed under):
# the band then reaches exact_duplicate_sim, so every non-duplicate
# novelty reject goes to probation. Pinned since Subtask 15, when the
# tuned qwen novelty became 0.99 and nothing reached the band.
PROBATION_LABEL = "probation"
PROBATION_BAND = 0.4
PROBATION_NOVELTY = 0.6
PROBATION_INTERACTIONS = 4


def run_mode(mode: str, model: str, judge_model: str, ts: str,
             artifacts_dir: str, missing_facts: str = "off",
             missing_facts_model: Optional[str] = None,
             label: Optional[str] = None,
             probation_band: Optional[float] = None,
             interactions: int = 2,
             dataset: Optional[str] = None,
             split: str = DEFAULT_SPLIT,
             fast_loop: bool = True,
             ) -> Dict[str, Tuple[bool, str]]:
    """Run one mode end to end. Returns {check_name: (passed, detail)}.
    Restores the config in a finally block.

    ``label`` names the run's artifacts and run id (defaults to the
    mode); ``probation_band`` turns the run into the probation pass."""
    results: Dict[str, Tuple[bool, str]] = {}
    label = label or mode
    run_id = f"smoke_{label}_{ts}"
    kernel_log = os.path.join(artifacts_dir, f"kernel_{label}.log")
    harness_log = os.path.join(artifacts_dir, f"harness_{label}.log")
    # Scratch learner sidecar for this run (never the dev sidecar).
    sidecar = os.path.join(artifacts_dir, f"gate_learner_{label}.sqlite")

    with open(CONFIG_PATH, encoding="utf-8") as fh:
        baseline = fh.read()

    proc = None
    try:
        # 1. Build + validate + write mode config.
        try:
            mode_cfg = build_mode_config(
                baseline, mode, sidecar_path=sidecar,
                probation_band=probation_band,
                novelty_threshold=(PROBATION_NOVELTY
                                   if probation_band is not None else None),
                fast_loop=True if fast_loop else None)
            _assert_config_consistent(mode_cfg, mode)
            results["config_consistent"] = (True, f"{mode} config built + consistent")
        except Exception as e:
            results["config_consistent"] = (False, str(e))
            return results
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            fh.write(mode_cfg)

        # 2. Start kernel + verify gating.
        proc = start_kernel(kernel_log)
        if not wait_kernel_ready():
            results["gating_status"] = (False, "kernel did not become ready")
            return results
        results["gating_status"] = gating_matches(mode)
        if not results["gating_status"][0]:
            return results

        # 3. Harness (optionally with the missing-fact judge pass so the
        #    miss events + miss_events invariant are exercised).
        results["harness"] = run_harness(
            mode, run_id, model, judge_model, harness_log, artifacts_dir,
            missing_facts=missing_facts,
            missing_facts_model=missing_facts_model,
            interactions=interactions,
            dataset=dataset, split=split,
        )
        if not results["harness"][0]:
            return results

        # Settle: the usage labeler runs on a post-response daemon
        # thread, so give it (and any other post-response writer) time to
        # flush its episode events before we read/teardown. Without this,
        # a fast teardown can race the daemon and the `usage` event is
        # missing from the log (observed intermittently in the baseline).
        _wait_for_usage_events(
            os.path.join(EPISODE_DIR, f"{run_id}.jsonl"), timeout_s=30.0
        )

        # 4. Episode invariants.
        episode_log = os.path.join(EPISODE_DIR, f"{run_id}.jsonl")
        if not os.path.exists(episode_log):
            results["episode_invariants"] = (
                False, f"episode log not found: {episode_log}")
        else:
            shadow_on = _shadow_setting(mode_cfg)
            if fast_loop:
                # The fast loop applies on a background worker; let it
                # catch up with the last trial before reading.
                _wait_for_fast_loop(episode_log, sidecar)
            import yaml
            memory_cfg = (yaml.safe_load(mode_cfg) or {}).get("memory") or {}
            report = check_log(
                episode_log, mode, expect_shadow=shadow_on,
                fast_loop_sidecar=sidecar if fast_loop else None,
                explore_rate=LEARNER_EXPLORE_RATE,
                memory_config=memory_cfg)
            # Save the per-check report alongside artifacts.
            with open(os.path.join(artifacts_dir, f"invariants_{label}.txt"),
                      "w", encoding="utf-8") as fh:
                fh.write(format_report(report) + "\n")
            # Copy the episode log into the artifacts dir.
            try:
                shutil.copy(episode_log,
                            os.path.join(artifacts_dir, f"{run_id}.jsonl"))
            except Exception:
                pass
            detail = "; ".join(
                f"{r.name}:{'ok' if r.passed else 'FAIL'}"
                for r in report.results)
            results["episode_invariants"] = (report.ok, detail)

            # 5. store_count cross-check.
            results["store_count_crosscheck"] = store_count_crosscheck(
                episode_log)

            # 5b. Miss-events pass (Subtask 11): only when the missing-fact
            # judge ran. The miss_events invariant (count == missing_facts,
            # valid categories) is already asserted inside episode_invariants
            # above; here we additionally confirm the pass actually exercised
            # the path — i.e. some trial reported missing_facts and the
            # subscriber emitted the matching miss events.
            if missing_facts and missing_facts != "off":
                results["miss_events_present"] = _check_miss_pass(episode_log)

            # 5b'. Upsert (Subtask 13): kernel modes keep one profile
            # and one task_context memory per user. Native mode writes
            # every update as a new memory for Mem0's own extraction.
            if mode != "native":
                results["upsert_single_memory"] = (
                    _check_single_memory_upsert(episode_log))

            # 5c. Write tiers (Subtask 12): rejected writes are in the
            # scratch shadow store; on the probation pass every probation
            # memory is accounted for.
            results["shadow_store"] = _check_shadow_store(
                episode_log, sidecar, shadow_on)
            if probation_band is not None:
                results["probation_accounting"] = (
                    _check_probation_accounting(episode_log, sidecar))

            # 5d. Fast loop (Subtask 14): the online sidecar equals an
            # offline replay of the run's log.
            if fast_loop:
                results["fast_loop_replay_equal"] = (
                    _check_fast_loop_replay(episode_log, sidecar,
                                            artifacts_dir, label))

            # 5e. Learner (Subtask 16): batches ran; batch events valid,
            # settings history consistent with them (and with a replay),
            # exploration within the cap.
            if mode == "learner":
                results["learner_batch_loop"] = _check_learner(
                    episode_log, report)

        # 6. Kernel-log error scan.
        results["kernel_log_clean"] = scan_kernel_log(kernel_log)

        return results
    finally:
        # 7. Teardown — always: reap the kernel's process group (and
        # verify nothing of it is left), drop scratch collections, restore
        # config byte-identical.
        if proc is not None:
            results["no_kernel_leftover"] = stop_kernel(proc)
        try:
            episode_log = os.path.join(EPISODE_DIR, f"{run_id}.jsonl")
            uids = (_user_ids_in_log(episode_log)
                    if os.path.exists(episode_log) else [])
            dropped = drop_scratch_collections(run_id, uids)
            results.setdefault("_cleanup", (True, f"dropped {dropped} collections"))
        except Exception:
            pass
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            fh.write(baseline)


def _rewarded_trials(episode_log: str) -> int:
    from scripts.check_episodes import load_events
    return len({(e.get("run_id"), str(e.get("trial_id")))
                for e in load_events(episode_log)
                if e.get("event") == "reward"})


def _wait_for_fast_loop(episode_log: str, sidecar: str,
                        timeout_s: float = 30.0) -> None:
    """Wait until the kernel's fast-loop worker has a trial row for every
    rewarded trial in the log (or ``timeout_s`` passes)."""
    from aios.memory.learner.store import LearnerStore
    want = _rewarded_trials(episode_log)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if os.path.exists(sidecar):
            store = LearnerStore(sidecar)
            try:
                if len(store.list_trial_stats()) >= want:
                    return
            finally:
                store.close()
        time.sleep(0.5)


def _check_fast_loop_replay(episode_log: str, sidecar: str,
                            artifacts_dir: str, label: str
                            ) -> Tuple[bool, str]:
    """Replay the run's log into a fresh scratch sidecar and compare it
    with the kernel's (online) one: identical fast-loop statistics."""
    from aios.memory.learner.fast_loop import (
        FastLoopConfig, read_episode_log, replay_events)
    from aios.memory.learner.store import LearnerStore
    from scripts.fast_loop import compare_sidecars
    import yaml

    if not os.path.exists(sidecar):
        return False, f"no online sidecar at {sidecar}"
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        mem = yaml.safe_load(fh).get("memory", {})
    cfg = FastLoopConfig.from_config(mem)
    replay_path = os.path.join(artifacts_dir,
                               f"fast_loop_replay_{label}.sqlite")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(replay_path + suffix):
            os.remove(replay_path + suffix)
    store = LearnerStore(replay_path)
    try:
        out = replay_events(read_episode_log(episode_log), store,
                            config=cfg)
    finally:
        store.close()
    equal, diff = compare_sidecars(sidecar, replay_path)
    online = LearnerStore(sidecar)
    try:
        n_online = len(online.list_trial_stats())
        bins = len(online.list_gate_bins())
    finally:
        online.close()
    if not equal:
        return False, (f"online != replay in {', '.join(diff)} "
                       f"(online {n_online} trials, replay "
                       f"{out['trials']})")
    if n_online == 0:
        return False, "no trials applied online (fast loop not running?)"
    return True, (f"online == replay: {n_online} trials, {bins} gate "
                  "bins")


# --------------------------------------------------------------------------
# Dry run
# --------------------------------------------------------------------------
def dry_run(modes: List[str], probation_pass: bool = False) -> int:
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        baseline = fh.read()
    ok = True
    runs = [(mode, mode, None) for mode in modes]
    if probation_pass:
        runs.append((PROBATION_LABEL, "static", PROBATION_BAND))
    for label, mode, band in runs:
        try:
            cfg = build_mode_config(
                baseline, mode, sidecar_path="/tmp/smoke dry run.sqlite",
                probation_band=band, fast_loop=True,
                novelty_threshold=PROBATION_NOVELTY if band is not None
                else None)
            _assert_config_consistent(cfg, mode)
            import yaml
            from aios.memory.learner.write_tiers import WriteTiersConfig
            memory = yaml.safe_load(cfg)["memory"]
            tiers = WriteTiersConfig.from_config(memory)
            if memory["gate_learner"]["sidecar_path"] != (
                    "/tmp/smoke dry run.sqlite"):
                raise AssertionError("sidecar_path was not redirected")
            if band is not None and tiers.probation_band != band:
                raise AssertionError(
                    f"probation_band={tiers.probation_band} (want {band})")
            from aios.memory.learner.fast_loop import FastLoopConfig
            if not FastLoopConfig.from_config(memory).enabled:
                raise AssertionError("fast_loop.enabled was not set")
            if mode == "learner":
                from aios.memory.gating import build_gate_policy
                from aios.memory.learner.batch_loop import BatchLoopConfig
                bl = BatchLoopConfig.from_config(memory)
                if not bl.enabled or bl.batch_size != 2:
                    raise AssertionError(f"batch_loop not set: {bl}")
                if build_gate_policy(memory)[1] != "learner":
                    raise AssertionError("gate policy is not learner")
            print(f"[PASS] {label}: config builds and is consistent")
        except Exception as e:
            ok = False
            print(f"[FAIL] {label}: {e}")
    # Config on disk must be unchanged (we never wrote it).
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        after = fh.read()
    if after != baseline:
        ok = False
        print("[FAIL] config.yaml changed during dry-run (should not happen)")
    else:
        print("[PASS] config.yaml untouched by dry-run")
    return 0 if ok else 1


# --------------------------------------------------------------------------
# Table + main
# --------------------------------------------------------------------------
def print_table(all_results: Dict[str, Dict[str, Tuple[bool, str]]]) -> bool:
    modes = list(all_results.keys())
    col_w = max(12, max((len(m) for m in modes), default=12) + 2)
    header = "check".ljust(24) + "".join(m.ljust(col_w) for m in modes)
    print("\n" + header)
    print("-" * len(header))
    overall_ok = True
    for check in CHECK_NAMES:
        row = check.ljust(24)
        for mode in modes:
            res = all_results[mode].get(check)
            if res is None:
                cell = "-"
            else:
                cell = "PASS" if res[0] else "FAIL"
                if not res[0]:
                    overall_ok = False
            row += cell.ljust(col_w)
        print(row)
    print("-" * len(header))
    print("OVERALL: " + ("PASS" if overall_ok else "FAIL"))
    return overall_ok


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="End-to-end gate-mode smoke suite.")
    ap.add_argument("--modes", default="none,static,linucb,native,learner",
                    help="comma-separated subset of none,static,linucb,native")
    ap.add_argument("--model", default="qwen2.5:7b:ollama",
                    help="assistant model (name:backend)")
    ap.add_argument("--judge-model", default="qwen2.5:7b:ollama")
    ap.add_argument("--missing-facts", default="off",
                    help="exercise the Subtask-11 missing-fact pass: "
                         "off|all|sample:<p> (passed to the harness)")
    ap.add_argument("--missing-facts-model", default=None,
                    help="model for the missing-fact judge (default: the "
                         "harness judge model)")
    ap.add_argument("--probation-pass", action="store_true",
                    help="also run the Subtask-12 probation pass: static "
                         f"mode with probation_band={PROBATION_BAND}, "
                         f"{PROBATION_INTERACTIONS} interactions")
    ap.add_argument("--dataset", default=DEFAULT_DATASET,
                    help="fixed benchmark dataset the harness replays "
                         "(default: the committed Cerebrum pm_v1.json)")
    ap.add_argument("--split", default=DEFAULT_SPLIT,
                    choices=["dev", "test"],
                    help="dataset split (default: dev; test is for the "
                         "final evaluation only)")
    ap.add_argument("--no-dataset", action="store_true",
                    help="let the harness generate its own synthetic "
                         "users instead of replaying the dataset")
    ap.add_argument("--no-fast-loop", action="store_true",
                    help="leave memory.gate_learner.fast_loop as the "
                         "baseline has it (default: enable it in every "
                         "mode and check online == replay)")
    ap.add_argument("--dry-run", action="store_true",
                    help="only validate the configs each mode would write")
    args = ap.parse_args(argv)
    dataset = None if args.no_dataset else args.dataset

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    for m in modes:
        if m not in MODES:
            print(f"unknown mode {m!r}; valid: {MODES}", file=sys.stderr)
            return 2

    if args.dry_run:
        return dry_run(modes, probation_pass=args.probation_pass)

    if dataset and not os.path.exists(dataset):
        print(f"dataset not found: {dataset} (use --dataset or "
              "--no-dataset)", file=sys.stderr)
        return 2

    ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    artifacts_root = os.path.join(_ROOT, "logs", "smoke", ts)
    os.makedirs(artifacts_root, exist_ok=True)
    print(f"Smoke suite: modes={modes} model={args.model} ts={ts}")
    print(f"Dataset: {dataset or 'none (generated users)'}"
          + (f" split={args.split}" if dataset else ""))
    print(f"Artifacts: {artifacts_root}")

    all_results: Dict[str, Dict[str, Tuple[bool, str]]] = {}
    runs = [(mode, mode, None,
             LEARNER_INTERACTIONS if mode == "learner" else 2)
            for mode in modes]
    if args.probation_pass:
        runs.append((PROBATION_LABEL, "static", PROBATION_BAND,
                     PROBATION_INTERACTIONS))
    for label, mode, band, interactions in runs:
        print(f"\n=== MODE: {label} ===")
        mf = missing_facts_for(mode, args.missing_facts)
        res = run_mode(mode, args.model, args.judge_model, ts, artifacts_root,
                       missing_facts=mf,
                       missing_facts_model=args.missing_facts_model,
                       label=label, probation_band=band,
                       interactions=interactions,
                       dataset=dataset, split=args.split,
                       fast_loop=not args.no_fast_loop)
        all_results[label] = res
        for check in CHECK_NAMES:
            r = res.get(check)
            if r is not None:
                print(f"  [{'PASS' if r[0] else 'FAIL'}] {check}: {r[1]}")
    modes = [label for label, _, _, _ in runs]

    overall_ok = print_table(all_results)

    # Write the report file.
    report_path = os.path.join(artifacts_root, "report.txt")
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(f"Smoke suite report  modes={modes}  model={args.model}  ts={ts}\n\n")
        for mode in modes:
            fh.write(f"=== {mode} ===\n")
            for check in CHECK_NAMES:
                r = all_results[mode].get(check)
                if r is not None:
                    fh.write(f"  [{'PASS' if r[0] else 'FAIL'}] {check}: {r[1]}\n")
            fh.write("\n")
        fh.write("OVERALL: " + ("PASS" if overall_ok else "FAIL") + "\n")
    print(f"\nReport: {report_path}")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
