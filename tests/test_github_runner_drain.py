"""Tests for graceful GitHub Actions runner drain & deregistration during spot termination."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "plugins" / "spot-instance" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import spot_gcp  # noqa: E402
import spot_mcp_server  # noqa: E402


class GithubRunnerDrainTests(unittest.TestCase):
    def _sample_live(self, names: list[str]) -> dict:
        return {
            "source": "rest",
            "instances": [
                {
                    "name": nm,
                    "zone": "us-central1-a",
                    "external_ip": "34.1.2.3",
                    "managed_by_plugin": True,
                    "provisioning_model": "SPOT",
                    "non_autodelete_disks": [],
                }
                for nm in names
            ],
        }

    def test_requires_github_org_when_deregister_enabled(self):
        with self.assertRaisesRegex(ValueError, "github_org is required"):
            spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-1"],
                deregister_github_runners=True,
                confirm=False,
            )

    def test_dry_run_previews_matching_runners_without_deletes(self):
        runners_payload = json.dumps(
            [
                {
                    "runners": [
                        {"id": 1, "name": "spot-ci-1-slot1", "status": "online", "busy": True, "labels": []},
                        {"id": 2, "name": "spot-ci-1", "status": "offline", "busy": False, "labels": []},
                        {"id": 3, "name": "other-runner", "status": "online", "busy": False, "labels": [{"name": "spot-ci-1"}]},
                        {"id": 4, "name": "unrelated-runner", "status": "online", "busy": False, "labels": []},
                    ]
                }
            ]
        )
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-1"])),
            mock.patch.object(
                spot_gcp,
                "_run_cmd",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=runners_payload, stderr=""),
            ) as run_mock,
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-1"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=False,
            )

        self.assertEqual(res["status"], "dry_run")
        cleanup = res["github_runner_cleanup"]
        self.assertTrue(cleanup["dry_run"])
        self.assertEqual([m["name"] for m in cleanup["matched"]], ["spot-ci-1-slot1", "spot-ci-1", "other-runner"])
        self.assertEqual(cleanup["deregistered"], [])
        self.assertEqual(run_mock.call_count, 1)

    def test_live_terminate_drains_busy_then_deregisters_and_sweeps(self):
        list_responses = [
            json.dumps([{"runners": [{"id": 10, "name": "spot-ci-2-1", "status": "online", "busy": True, "labels": []}]}]),
            json.dumps([{"runners": [{"id": 10, "name": "spot-ci-2-1", "status": "online", "busy": False, "labels": []}]}]),
            json.dumps([{"runners": [{"id": 11, "name": "spot-ci-2-2", "status": "offline", "busy": False, "labels": []}]}]),
        ]
        calls = []

        def fake_run_cmd(argv, timeout=120):
            calls.append(argv)
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=list_responses.pop(0), stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-2"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "ok"}),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "time") as time_mod,
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            time_mod.monotonic.side_effect = [0.0, 0.1, 0.2]
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-2"],
                deregister_github_runners=True,
                github_org="example-org",
                drain_timeout_seconds=10,
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual(res["github_runner_cleanup"]["deregistered"], ["spot-ci-2-1", "spot-ci-2-2"])
        self.assertEqual(res["github_runner_cleanup"]["skipped_busy"], [])
        self.assertEqual(res["github_runner_cleanup"]["errors"], [])
        delete_calls = [c for c in calls if "-X" in c and "DELETE" in c]
        self.assertEqual(len(delete_calls), 2)

    def test_skips_busy_runner_unless_forced(self):
        runners_json = json.dumps(
            [{"runners": [{"id": 99, "name": "spot-ci-3-1", "status": "online", "busy": True, "labels": []}]}]
        )

        def fake_run_cmd(argv, timeout=120):
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-3"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "ok"}),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd) as run_mock,
        ):
            res_skip = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-3"],
                deregister_github_runners=True,
                github_org="example-org",
                force_deregister_busy=False,
                confirm=True,
            )
            res_force = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-3"],
                deregister_github_runners=True,
                github_org="example-org",
                force_deregister_busy=True,
                confirm=True,
            )

        self.assertEqual(res_skip["github_runner_cleanup"]["skipped_busy"], ["spot-ci-3-1"])
        self.assertEqual(res_skip["github_runner_cleanup"]["deregistered"], [])
        self.assertEqual(res_force["github_runner_cleanup"]["deregistered"], ["spot-ci-3-1"])
        self.assertEqual(res_force["github_runner_cleanup"]["skipped_busy"], [])
        self.assertTrue(any("DELETE" in c for c in [call.args[0] for call in run_mock.call_args_list]))

    def test_scale_down_auto_wires_github_org_from_runner_cfg(self):
        fake_reg = {
            "hosts": [
                {"name": "spot-arm64-1", "arch": "arm64", "zone": "us-central1-a", "pinned": False, "floor": False},
            ]
        }
        with (
            mock.patch.object(spot_gcp, "read_host_registry", return_value=fake_reg),
            mock.patch.object(spot_gcp, "terminate_gcp_spot_instances", return_value={"status": "terminated"}) as term_mock,
        ):
            out = spot_gcp.evaluate_queue_scaling(
                queued_jobs=0,
                active_tokens=0,
                idle_minutes=35,
                arch="arm64",
                min_hosts=0,
                scale_down_idle_minutes=30,
                github_runner={"target": "example-org"},
                project="demo-project",
                demo_mode=False,
                confirm=True,
            )

        self.assertEqual(out["decision"], "scale_down")
        self.assertEqual(term_mock.call_count, 1)
        kwargs = term_mock.call_args.kwargs
        self.assertTrue(kwargs["deregister_github_runners"])
        self.assertEqual(kwargs["github_org"], "example-org")
        self.assertEqual(kwargs["drain_timeout_seconds"], 1800)

    def test_mcp_server_forwards_runner_drain_arguments(self):
        with (
            mock.patch.object(
                spot_mcp_server,
                "_load_config",
                return_value={"demo_mode": False, "gcp_project": "demo-project", "allowed_name_prefixes": ["spot-"]},
            ),
            mock.patch.object(spot_mcp_server, "terminate_gcp_spot_instances", return_value={"status": "dry_run"}) as term_mock,
        ):
            spot_mcp_server._handle_tool_call(
                "spot_terminate",
                {
                    "names": ["spot-ci-1"],
                    "deregister_github_runners": True,
                    "github_org": "example-org",
                    "drain_timeout_seconds": 120,
                    "force_deregister_busy": True,
                    "confirm": False,
                },
            )
        kwargs = term_mock.call_args.kwargs
        self.assertTrue(kwargs["deregister_github_runners"])
        self.assertEqual(kwargs["github_org"], "example-org")
        self.assertEqual(kwargs["drain_timeout_seconds"], 120)
        self.assertTrue(kwargs["force_deregister_busy"])


if __name__ == "__main__":
    unittest.main()
