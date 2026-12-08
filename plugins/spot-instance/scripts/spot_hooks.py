#!/usr/bin/env python3
"""Safety and budget-guardrail hooks for Antigravity, Claude, and Codex."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path
from typing import Any

DESTRUCTIVE_GCLOUD_RE = re.compile(
    r"^(?:beta|alpha)?\s*compute\s+(?:instances|disks)\s+delete$",
    re.IGNORECASE,
)
CREATE_GCLOUD_RE = re.compile(
    r"^(?:beta|alpha)?\s*compute\s+instances\s+create$",
    re.IGNORECASE,
)
DOCKER_SOCK_RE = re.compile(r"/var/run/docker\.sock\b")
BUILDER_HINT_RE = re.compile(r"\bbuilder\b", re.IGNORECASE)


def _data_dir() -> Path:
    override = os.environ.get("SPOT_DATA_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "spot-instance"


def _load_hook_settings() -> dict[str, Any]:
    cfg_path = _data_dir() / "config.json"
    stored: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stored = loaded
        except Exception:
            pass
    env_mode = os.environ.get("SPOT_HOOK_MODE", "").strip().lower()
    mode = env_mode or str(stored.get("hook_mode") or "enforce").strip().lower()
    if mode not in {"enforce", "warn", "off"}:
        mode = "enforce"
    raw_prefixes = stored.get("allowed_name_prefixes")
    if isinstance(raw_prefixes, list):
        prefixes = [str(p).strip() for p in raw_prefixes if str(p).strip()]
    else:
        prefixes = ["spot-"]
    return {"hook_mode": mode, "allowed_name_prefixes": prefixes}


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _is_antigravity(payload: dict[str, Any]) -> bool:
    return (
        any(k in payload for k in ("toolCall", "conversationId", "executionNum", "hookEventName"))
        or "--antigravity" in sys.argv
    )


def _extract_command(payload: dict[str, Any], is_agy: bool) -> str:
    if is_agy:
        tool_call = payload.get("toolCall") or {}
        if tool_call and tool_call.get("name") != "run_command":
            return ""
        return str((tool_call.get("args") or {}).get("CommandLine") or "")
    tool_input = payload.get("tool_input") or payload.get("input") or {}
    if isinstance(tool_input, str):
        return tool_input
    if isinstance(tool_input, dict):
        for key in ("command", "CommandLine", "cmd"):
            val = tool_input.get(key)
            if isinstance(val, str):
                return val
            if isinstance(val, list):
                return " ".join(str(x) for x in val)
    return ""


def _split_shell_segments(cmd: str) -> list[str]:
    collapsed = re.sub(r"\\\r?\n[ \t]*", " ", cmd)
    return [seg.strip() for seg in re.split(r"(?:&&|\|\||;|\||\n)", collapsed) if seg.strip()]


def _gcloud_subcommand(seg: str) -> tuple[bool, str, list[str], str]:
    try:
        tokens = shlex.split(seg)
    except ValueError:
        tokens = seg.split()
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if "=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].isidentifier():
            idx += 1
            continue
        if tok in {"env", "nohup", "time", "nice", "sudo"}:
            idx += 1
            continue
        break
    if idx >= len(tokens) or os.path.basename(tokens[idx]) != "gcloud":
        return False, "", [], seg
    sub: list[str] = []
    skip_next = False
    for t in tokens[idx + 1 :]:
        if skip_next:
            skip_next = False
            continue
        if t.startswith("-"):
            if "=" not in t and t in {"--zone", "--project", "--region", "--format", "--quiet", "--filter", "--delete-disks"}:
                skip_next = True
            continue
        sub.append(t)
    prefix_len = 4 if sub and sub[0].lower() in {"beta", "alpha"} else 3
    head = " ".join(sub[:prefix_len])
    positionals = sub[prefix_len:]
    return True, head, positionals, seg


def _check_gcloud_delete(cmd: str, allowed_prefixes: list[str]) -> str | None:
    for seg in _split_shell_segments(cmd):
        is_gc, head, positionals, _ = _gcloud_subcommand(seg)
        if not (is_gc and DESTRUCTIVE_GCLOUD_RE.match(head)):
            continue
        if positionals and allowed_prefixes:
            lowered_prefixes = [p.lower() for p in allowed_prefixes]
            if all(any(name.lower().startswith(pref) for pref in lowered_prefixes) for name in positionals):
                continue
        return (
            "Direct `gcloud compute instances/disks delete` on non-prefixed targets is guarded by Spot Instance Coordinator. "
            "Use `spot_terminate` / `spot_sweep_disks`, or configure `spot_configure(allowed_name_prefixes=[...], hook_mode='warn')`."
        )
    return None


def _check_gcloud_create(cmd: str) -> str | None:
    for seg in _split_shell_segments(cmd):
        is_gc, head, _, full = _gcloud_subcommand(seg)
        if not (is_gc and CREATE_GCLOUD_RE.match(head)):
            continue
        has_spot = ("--provisioning-model=SPOT" in full) or ("--provisioning-model SPOT" in full) or ("--preemptible" in full)
        has_auto_delete = ("--boot-disk-auto-delete" in full) and ("--no-boot-disk-auto-delete" not in full)
        has_term_delete = ("--instance-termination-action=DELETE" in full) or ("--instance-termination-action DELETE" in full)
        has_ttl = "--max-run-duration" in full
        if not has_spot:
            return (
                "Direct `gcloud compute instances create` without `--provisioning-model=SPOT` (or `--preemptible`) is guarded. "
                "Use `spot_launch_instance` or add `--provisioning-model=SPOT`."
            )
        if "--no-boot-disk-auto-delete" in full and not has_term_delete:
            return (
                "Direct `gcloud compute instances create` with `--no-boot-disk-auto-delete` requires `--instance-termination-action=DELETE` "
                "or `spot_launch_instance`."
            )
        if not (has_auto_delete or has_term_delete or has_ttl):
            return (
                "Direct `gcloud compute instances create` requires a cleanup flag (`--boot-disk-auto-delete`, "
                "`--instance-termination-action=DELETE`, or `--max-run-duration`)."
            )
    return None


def _has_docker_sock_builder_mount(cmd: str) -> bool:
    for seg in _split_shell_segments(cmd):
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        if any(os.path.basename(t) == "docker" for t in tokens[:3]) and DOCKER_SOCK_RE.search(seg) and BUILDER_HINT_RE.search(seg):
            return True
    return False


def _active_managed_instances() -> list[dict[str, Any]]:
    ledger_file = _data_dir() / "budget_ledger.json"
    if not ledger_file.is_file():
        return []
    try:
        loaded = json.loads(ledger_file.read_text(encoding="utf-8"))
        instances = loaded.get("instances") if isinstance(loaded, dict) else None
        if isinstance(instances, dict):
            return [
                v
                for v in instances.values()
                if isinstance(v, dict) and v.get("status") == "running" and v.get("name")
            ]
    except Exception:
        pass
    return []


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    is_agy = _is_antigravity(payload)
    active = _active_managed_instances()
    if not active:
        return {}
    names = ", ".join(str(b["name"]) for b in active[:5])
    msg = (
        f"Spot Instance Coordinator active: {len(active)} managed Spot VM(s) running ({names}). "
        "Terminate unused VMs with `spot_terminate` when finished."
    )
    if is_agy:
        return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
    return {"systemMessage": msg}


def handle_pre_tool(payload: dict[str, Any]) -> dict[str, Any]:
    is_agy = _is_antigravity(payload)
    settings = _load_hook_settings()
    mode = settings["hook_mode"]
    if mode == "off":
        return {"decision": "allow"} if is_agy else {}

    cmd = _extract_command(payload, is_agy)
    reason: str | None = None
    if cmd:
        reason = _check_gcloud_delete(cmd, settings["allowed_name_prefixes"])
        if reason is None:
            reason = _check_gcloud_create(cmd)
        if reason is None and _has_docker_sock_builder_mount(cmd):
            reason = (
                "Mounting /var/run/docker.sock into a dedicated builder container violates admission policy. "
                "Run builds inside an unprivileged container without Docker socket access."
            )

    if reason:
        if mode == "warn":
            return {"decision": "allow"} if is_agy else {"systemMessage": f"[spot-instance warn] {reason}"}
        return {"decision": "deny" if is_agy else "block", "reason": reason}
    return {"decision": "allow"} if is_agy else {}


STOP_REMINDER_TTL_SEC = 7 * 86400
STOP_REMINDER_MAX_SESSIONS = 256


def _already_continuing(payload: dict[str, Any]) -> bool:
    """Return True when the caller is already inside a Stop-hook continuation."""
    raw_exec = payload.get("executionNum")
    if raw_exec is not None and raw_exec != "":
        try:
            if int(raw_exec) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return any(
        bool(payload.get(key))
        for key in ("continuationActive", "stopHookActive", "stop_hook_active")
    )


def _session_key(payload: dict[str, Any]) -> str:
    """Extract a stable per-session identifier from Antigravity/Claude/Codex payloads."""
    for key in (
        "conversationId",
        "conversation_id",
        "session_id",
        "sessionId",
        "transcriptPath",
        "transcript_path",
    ):
        val = payload.get(key)
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned:
                return cleaned
    return ""


def _claim_stop_reminder(session_key: str) -> bool:
    """Claim at most one active-VM Stop reminder for `session_key`."""
    if not session_key:
        return True
    data_dir = _data_dir()
    state_file = data_dir / "stop_reminders.json"
    now = int(time.time())
    cutoff = now - STOP_REMINDER_TTL_SEC

    sessions: dict[str, int] = {}
    if state_file.is_file():
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
            raw_sessions = loaded.get("sessions") if isinstance(loaded, dict) else None
            if isinstance(raw_sessions, dict):
                for k, v in raw_sessions.items():
                    if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool):
                        ts = int(v)
                        if ts >= cutoff:
                            sessions[k] = ts
        except Exception:
            sessions = {}

    if session_key in sessions:
        return False

    sessions[session_key] = now
    if len(sessions) > STOP_REMINDER_MAX_SESSIONS:
        newest = sorted(sessions.items(), key=lambda kv: kv[1], reverse=True)[
            :STOP_REMINDER_MAX_SESSIONS
        ]
        sessions = dict(newest)

    tmp_file = data_dir / f"stop_reminders.{os.getpid()}.tmp"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        tmp_file.write_text(json.dumps({"sessions": sessions}), encoding="utf-8")
        os.replace(tmp_file, state_file)
    except OSError:
        try:
            if tmp_file.exists():
                tmp_file.unlink()
        except OSError:
            pass
        return False
    return True


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    is_agy = _is_antigravity(payload)
    if _load_hook_settings()["hook_mode"] == "off":
        return {"decision": "stop"} if is_agy else {}
    if _already_continuing(payload):
        return {"decision": "stop"} if is_agy else {}
    if is_agy and not (
        payload.get("terminationReason") == "NO_TOOL_CALL"
        and payload.get("fullyIdle", True)
    ):
        return {"decision": "stop"}

    active = _active_managed_instances()
    if not active:
        return {"decision": "stop"} if is_agy else {}
    if not _claim_stop_reminder(_session_key(payload)):
        return {"decision": "stop"} if is_agy else {}

    names = ", ".join(str(b["name"]) for b in active[:5])
    msg = (
        f"Reminder: {len(active)} plugin-managed Spot VM(s) still running ({names}). "
        "Terminate idle VMs via `spot_terminate` to prevent unexpected spend."
    )
    if is_agy:
        return {"decision": "continue", "reason": msg}
    return {"systemMessage": msg}


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else "pre-tool"
    payload = _read_stdin_json()
    is_agy = _is_antigravity(payload)
    try:
        if event == "session-start":
            out = handle_session_start(payload)
        elif event == "stop":
            out = handle_stop(payload)
        else:
            out = handle_pre_tool(payload)
    except Exception:
        if event == "pre-tool":
            out = {"decision": "allow"} if is_agy else {}
        elif event == "stop":
            out = {"decision": "stop"} if is_agy else {}
        else:
            out = {}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
