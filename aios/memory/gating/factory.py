"""Gate-policy factory + config migration (Subtask 6).

Selects a ``GatePolicy`` from ``memory.gate_policy.mode`` with backward-
compatible derivation from the old ``adaptive_policy.enabled`` /
``static_thresholds.enabled`` flags.

Migration rules (mode ABSENT → derive from old flags):
  - both off            → ``none``
  - static only         → ``static``
  - adaptive only       → ``linucb``
  - BOTH on (no mode)    → FAIL at startup (the one intentional behavior
    change: the old silent adaptive-wins precedence was flagged
    unenforced in Subtask 1; a misconfiguration now fails loudly).

Explicit ``mode``:
  - ``none`` / ``static`` / ``linucb`` → the matching policy.
  - ``learner``                        → ``LearnerPolicy`` (Subtask 16);
    FAILS unless ``gate_learner.fast_loop.enabled`` and
    ``gate_learner.batch_loop.enabled`` are both true.
  - A legacy flag that DISAGREES with an explicit mode (e.g.
    ``mode: static`` with ``adaptive_policy.enabled: true``) → FAIL at
    startup naming the conflict (Subtask 7 carry-over). A matching or
    off/unset legacy flag is fine — the explicit mode is authoritative.

Native mode: the caller (MemoryManager) forces ``NonePolicy`` regardless
of configuration, keeping the Subtask-3 native bypass + startup WARNING.
This factory does not know about native mode; it only maps config → policy.
"""
from __future__ import annotations

from typing import Any, Dict

from .none_policy import NonePolicy
from .static_policy import StaticPolicy
from .linucb_policy import LinUCBPolicy


class GatePolicyConfigError(ValueError):
    """Raised for an invalid / conflicting gate-policy configuration."""


_VALID_MODES = ("none", "static", "linucb", "learner")


def derive_mode(memory_config: Dict[str, Any]) -> str:
    """Resolve the effective gate-policy mode from config.

    Prefers an explicit ``memory.gate_policy.mode``; otherwise derives it
    from the legacy flags. Raises ``GatePolicyConfigError`` for an
    unknown mode or the both-flags-on-without-mode conflict.
    """
    gate_policy_cfg = (memory_config.get("gate_policy", {}) or {})
    mode = gate_policy_cfg.get("mode")

    adaptive_on = bool(
        (memory_config.get("adaptive_policy", {}) or {}).get(
            "enabled", False
        )
    )
    static_on = bool(
        (memory_config.get("static_thresholds", {}) or {}).get(
            "enabled", False
        )
    )

    if mode is not None:
        mode = str(mode).strip().lower()
        if mode not in _VALID_MODES:
            raise GatePolicyConfigError(
                f"memory.gate_policy.mode={mode!r} is invalid; "
                f"valid modes: {list(_VALID_MODES)}"
            )
        # Conflict detection (Subtask 7 carry-over): when the mode is set
        # EXPLICITLY, a legacy flag that DISAGREES with it is almost
        # certainly a stale config left over from the pre-mode era, and
        # silently ignoring it would hide a real misconfiguration. Fail
        # loudly, naming the conflict. A legacy flag that MATCHES the
        # mode (or is off/unset) is fine — the mode is authoritative.
        #   - static  disagrees with adaptive_policy.enabled: true
        #   - linucb  disagrees with static_thresholds.enabled: true
        #   - none    disagrees with EITHER flag on
        conflicts = []
        if mode == "static" and adaptive_on:
            conflicts.append(
                "memory.gate_policy.mode='static' but "
                "memory.adaptive_policy.enabled=true"
            )
        if mode == "linucb" and static_on:
            conflicts.append(
                "memory.gate_policy.mode='linucb' but "
                "memory.static_thresholds.enabled=true"
            )
        if mode == "none" and adaptive_on:
            conflicts.append(
                "memory.gate_policy.mode='none' but "
                "memory.adaptive_policy.enabled=true"
            )
        if mode == "none" and static_on:
            conflicts.append(
                "memory.gate_policy.mode='none' but "
                "memory.static_thresholds.enabled=true"
            )
        if conflicts:
            raise GatePolicyConfigError(
                "Conflicting gate configuration: "
                + "; ".join(conflicts)
                + ". The explicit gate_policy.mode is authoritative; "
                "set the disagreeing legacy flag to match the mode (or "
                "turn it off / remove it) to resolve this."
            )
        return mode

    # --- Backward-compat derivation from the old flags ---
    if adaptive_on and static_on:
        raise GatePolicyConfigError(
            "Both memory.adaptive_policy.enabled and "
            "memory.static_thresholds.enabled are true, and no "
            "memory.gate_policy.mode is set. These are mutually "
            "exclusive gating variants; the old silent adaptive-wins "
            "precedence is no longer applied. Set "
            "memory.gate_policy.mode explicitly (none | static | "
            "linucb) to resolve this."
        )
    if adaptive_on:
        return "linucb"
    if static_on:
        return "static"
    return "none"


def build_gate_policy(memory_config: Dict[str, Any]):
    """Build the configured ``GatePolicy`` (before native override).

    Returns a ``(policy, mode)`` tuple. The MemoryManager forces
    ``NonePolicy`` afterward when the provider is in native mode.
    """
    memory_config = memory_config or {}
    mode = derive_mode(memory_config)

    if mode == "none":
        return NonePolicy(), mode
    if mode == "static":
        static_config = memory_config.get("static_thresholds", {}) or {}
        return StaticPolicy(static_config), mode
    if mode == "linucb":
        adaptive_config = memory_config.get("adaptive_policy", {}) or {}
        return LinUCBPolicy(adaptive_config), mode
    if mode == "learner":
        from aios.memory.learner.batch_loop import BatchLoopConfig
        from aios.memory.learner.fast_loop import FastLoopConfig
        from .learner_policy import LearnerPolicy

        fast = FastLoopConfig.from_config(memory_config)
        batch = BatchLoopConfig.from_config(memory_config)
        off = [name for name, on in (
            ("memory.gate_learner.fast_loop.enabled", fast.enabled),
            ("memory.gate_learner.batch_loop.enabled", batch.enabled),
        ) if not on]
        if off:
            raise GatePolicyConfigError(
                "memory.gate_policy.mode='learner' needs the fast loop and "
                "the batch loop on; set " + " and ".join(off) + " to true."
            )
        static_config = memory_config.get("static_thresholds", {}) or {}
        return LearnerPolicy(static_config, batch, fast.bin_width), mode
    # Unreachable (derive_mode validated), but explicit for safety.
    raise GatePolicyConfigError(f"unhandled gate policy mode: {mode!r}")
