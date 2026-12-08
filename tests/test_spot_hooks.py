"""Unit and subprocess tests for spot_hooks.py Stop-hook behavior."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "plugins" / "spot-instance" / "scripts" / "spot_hooks.py"


def _run_stop(data_dir: str, payload: dict) -> dict:
    env = dict(os.environ, SPOT_DATA_DIR=data_dir)
    proc = subprocess.run(
        [sys.executable, "-B", str(HOOKS), "stop"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=True,
    )
    return json.loads(proc.stdout)


def _write_ledger(data_dir: str, running_names: list[str]) -> None:
    instances = {
        f"us-central1-a/{name}": {"name": name, "status": "running"}
        for name in running_names
    }
    Path(data_dir, "budget_ledger.json").write_text(
        json.dumps({"instances": instances}), encoding="utf-8"
    )


class SpotHookStopTests(unittest.TestCase):
    def test_agy_reminds_once_per_session_after_active_vm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_payload = {
                "conversationId": "conv-1",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
                "executionNum": 0,
            }
            # No running VMs yet -> stops without consuming conv-1's one-time reminder.
            self.assertEqual(_run_stop(tmp, base_payload), {"decision": "stop"})

            # Once an active VM appears, conv-1 gets one reminder, then stops on later turns.
            _write_ledger(tmp, ["spot-test-vm-1"])
            first = _run_stop(tmp, base_payload)
            self.assertEqual(first.get("decision"), "continue")
            self.assertIn("spot-test-vm-1", first.get("reason", ""))

            # Even a brand-new turn (executionNum=0, continuationActive=False) must stop.
            second = _run_stop(tmp, {**base_payload, "continuationActive": False})
            self.assertEqual(second, {"decision": "stop"})

            # A distinct session conv-2 receives its own single reminder, then stops.
            conv2_payload = {**base_payload, "conversationId": "conv-2"}
            conv2_first = _run_stop(tmp, conv2_payload)
            self.assertEqual(conv2_first.get("decision"), "continue")
            self.assertEqual(_run_stop(tmp, conv2_payload), {"decision": "stop"})

    def test_within_turn_continuation_guards_without_conversation_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write_ledger(tmp, ["spot-test-vm-1"])
            for extra in (
                {"executionNum": 1},
                {"executionNum": 0, "continuationActive": True},
                {"executionNum": 0, "stopHookActive": True},
                {"executionNum": 0, "stop_hook_active": True},
            ):
                payload = {
                    "terminationReason": "NO_TOOL_CALL",
                    "fullyIdle": True,
                    **extra,
                }
                self.assertEqual(_run_stop(tmp, payload), {"decision": "stop"})

    def test_claude_codex_once_per_session_and_hook_mode_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write_ledger(tmp, ["spot-test-vm-1"])
            claude_payload = {"session_id": "claude-1"}
            first = _run_stop(tmp, claude_payload)
            self.assertIn("spot-test-vm-1", first.get("systemMessage", ""))
            self.assertEqual(_run_stop(tmp, claude_payload), {})

            # hook_mode=off disables stop reminders for both Antigravity and Claude/Codex.
            Path(tmp, "config.json").write_text(
                json.dumps({"hook_mode": "off"}), encoding="utf-8"
            )
            self.assertEqual(
                _run_stop(
                    tmp,
                    {
                        "conversationId": "conv-off",
                        "terminationReason": "NO_TOOL_CALL",
                        "fullyIdle": True,
                        "executionNum": 0,
                    },
                ),
                {"decision": "stop"},
            )
            self.assertEqual(_run_stop(tmp, {"session_id": "claude-off"}), {})


if __name__ == "__main__":
    unittest.main()
