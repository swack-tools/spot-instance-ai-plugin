"""Tests for graceful GitHub Actions runner drain & deregistration during spot termination."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import TestCase, main as unittest_main, mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "plugins" / "spot-instance" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import spot_gcp  # noqa: E402
import spot_mcp_server  # noqa: E402


class GithubRunnerDrainTests(TestCase):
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

    def test_rejects_invalid_github_org(self):
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-1"])),
        ):
            with self.assertRaisesRegex(ValueError, "Invalid GitHub organization"):
                spot_gcp.terminate_gcp_spot_instances(
                    names=["spot-ci-1"],
                    deregister_github_runners=True,
                    github_org="example-org/repo",
                    confirm=False,
                )

    def test_dry_run_previews_matching_runners_without_deletes(self):
        runners_payload = json.dumps(
            [
                {
                    "runners": [
                        {"id": 1, "name": "spot-ci-1-slot1", "status": "online", "busy": True, "labels": []},
                        {"id": 2, "name": "spot-ci-1", "status": "offline", "busy": False, "labels": []},
                    ]
                },
                {
                    "runners": [
                        {"id": 3, "name": "other-runner", "status": "online", "busy": False, "labels": [{"name": "spot-ci-1"}]},
                        {"id": 4, "name": "unrelated-runner", "status": "online", "busy": False, "labels": []},
                    ]
                },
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

    def test_runner_ownership_disambiguates_sibling_prefixes_and_live_vms(self):
        runners_payload = json.dumps(
            [
                {
                    "runners": [
                        {"id": 1, "name": "spot-ci", "status": "online", "busy": False, "labels": []},
                        {"id": 2, "name": "spot-ci-2", "status": "online", "busy": False, "labels": []},
                        {"id": 3, "name": "spot-ci-slot3", "status": "online", "busy": False, "labels": []},
                        {"id": 4, "name": "spot-ci-extra-1", "status": "online", "busy": False, "labels": []},
                        {"id": 5, "name": "spot-ci-2-1", "status": "online", "busy": False, "labels": []},
                        {"id": 6, "name": "spot-ci-1", "status": "online", "busy": False, "labels": []},
                        {"id": 7, "name": "custom-host", "status": "online", "busy": False, "labels": [{"name": "spot-ci"}]},
                    ]
                }
            ]
        )
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(
                spot_gcp,
                "list_gcp_instances",
                return_value=self._sample_live(["spot-ci", "spot-ci-1", "spot-ci-2"]),
            ),
            mock.patch.object(
                spot_gcp,
                "_run_cmd",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=runners_payload, stderr=""),
            ),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=False,
            )

        self.assertEqual(
            [m["name"] for m in res["github_runner_cleanup"]["matched"]],
            ["spot-ci", "spot-ci-slot3", "custom-host"],
        )

    def test_live_terminate_drains_busy_then_deregisters_and_sweeps(self):
        # First poll: slot 1 busy, slot 2 idle (must be deregistered before sleeping).
        list_responses = [
            json.dumps(
                [
                    {
                        "runners": [
                            {"id": 10, "name": "spot-ci-2-1", "status": "online", "busy": True, "labels": []},
                            {"id": 11, "name": "spot-ci-2-2", "status": "online", "busy": False, "labels": []},
                        ]
                    }
                ]
            ),
            json.dumps([{"runners": [{"id": 10, "name": "spot-ci-2-1", "status": "online", "busy": False, "labels": []}]}]),
            json.dumps([{"runners": [{"id": 12, "name": "spot-ci-2-3", "status": "offline", "busy": False, "labels": []}]}]),
        ]
        calls: list[list[str]] = []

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
            mock.patch.object(spot_gcp.time, "monotonic", side_effect=[0.0, 0.1]),
            mock.patch.object(spot_gcp.time, "sleep") as sleep_mock,
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-2"],
                deregister_github_runners=True,
                github_org="example-org",
                drain_timeout_seconds=10,
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        # Idle slot 2 was deleted BEFORE sleeping while slot 1 drained.
        delete_calls = [c for c in calls if "-X" in c and "DELETE" in c]
        self.assertEqual(len(delete_calls), 3)
        self.assertEqual(delete_calls[0][-1], "orgs/example-org/actions/runners/11")
        self.assertEqual(sleep_mock.call_count, 1)
        self.assertEqual(
            res["github_runner_cleanup"]["deregistered"],
            ["spot-ci-2-2", "spot-ci-2-1", "spot-ci-2-3"],
        )
        self.assertEqual(res["github_runner_cleanup"]["skipped_busy"], [])
        self.assertEqual(res["github_runner_cleanup"]["skipped_busy_vms"], [])
        self.assertEqual(res["github_runner_cleanup"]["errors"], [])

    def test_force_deregister_busy_drains_first_when_timeout_set(self):
        busy_json = json.dumps(
            [{"runners": [{"id": 77, "name": "spot-ci-4-1", "status": "online", "busy": True, "labels": []}]}]
        )
        calls: list[list[str]] = []

        def fake_run_cmd(argv, timeout=120):
            calls.append(argv)
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=busy_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        # Post-cleanup also sees busy runner when drain_timeout=15, so provide monotonic values for both drain loops.
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-4"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp.time, "monotonic", side_effect=[0.0, 1.0, 12.0, 100.0, 120.0]),
            mock.patch.object(spot_gcp.time, "sleep") as sleep_mock,
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-4"],
                deregister_github_runners=True,
                github_org="example-org",
                drain_timeout_seconds=10,
                force_deregister_busy=True,
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual(sleep_mock.call_count, 1)
        self.assertEqual(del_mock.call_count, 1)
        self.assertEqual(res["github_runner_cleanup"]["deregistered"], ["spot-ci-4-1"])

    def test_skips_busy_runner_and_preserves_vm_unless_forced(self):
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
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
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
            self.assertEqual(res_skip["status"], "skipped_busy")
            self.assertEqual(res_skip["deleted"], [])
            self.assertEqual(res_skip["skipped_busy_vms"], ["spot-ci-3"])
            self.assertEqual(res_skip["github_runner_cleanup"]["skipped_busy"], ["spot-ci-3-1"])
            self.assertEqual(res_skip["github_runner_cleanup"]["deregistered"], [])
            self.assertEqual(del_mock.call_count, 0)
            self.assertEqual(reg_mock.call_count, 0)
            self.assertEqual(ssh_mock.call_count, 0)

            res_force = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-3"],
                deregister_github_runners=True,
                github_org="example-org",
                force_deregister_busy=True,
                confirm=True,
            )

        self.assertEqual(res_force["status"], "terminated")
        self.assertEqual([d["name"] for d in res_force["deleted"]], ["spot-ci-3"])
        self.assertEqual(del_mock.call_count, 1)
        self.assertEqual(res_force["github_runner_cleanup"]["deregistered"], ["spot-ci-3-1"])
        self.assertEqual(res_force["github_runner_cleanup"]["skipped_busy"], [])
        self.assertTrue(any("DELETE" in c for c in [call.args[0] for call in run_mock.call_args_list]))

    def test_mixed_batch_deletes_idle_vm_and_preserves_busy_vm(self):
        runners_json = json.dumps(
            [
                {
                    "runners": [
                        {"id": 201, "name": "spot-busy-1", "status": "online", "busy": True, "labels": []},
                        {"id": 202, "name": "spot-idle-1", "status": "online", "busy": False, "labels": []},
                    ]
                }
            ]
        )

        def fake_run_cmd(argv, timeout=120):
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-busy", "spot-idle"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-busy", "spot-idle"],
                deregister_github_runners=True,
                github_org="example-org",
                force_deregister_busy=False,
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual([d["name"] for d in res["deleted"]], ["spot-idle"])
        self.assertEqual(res["skipped_busy_vms"], ["spot-busy"])
        del_mock.assert_called_once_with("demo-project", "us-central1-a", "spot-idle", non_autodelete_disks=[])
        reg_mock.assert_called_once_with("spot-idle", remove=True)
        ssh_mock.assert_called_once_with(["spot-idle"])
        self.assertEqual(res["github_runner_cleanup"]["skipped_busy"], ["spot-busy-1"])
        self.assertEqual(res["github_runner_cleanup"]["deregistered"], ["spot-idle-1"])

    def test_post_delete_waits_for_rest_op_and_updates_lingering_runner_snapshot(self):
        # Pre-delete sees idle runner deleted; post-delete sees a second slot lingering online+busy then dropping offline.
        list_responses = [
            json.dumps([{"runners": []}]),
            json.dumps([{"runners": [{"id": 301, "name": "spot-ci-5-1", "status": "online", "busy": True, "labels": []}]}]),
            json.dumps([{"runners": [{"id": 301, "name": "spot-ci-5-1", "status": "offline", "busy": False, "labels": []}]}]),
        ]
        events: list[str] = []

        def fake_wait(proj, zone, op_name, **_kwargs):
            events.append(f"wait:{op_name}")
            return "done", None

        def fake_run_cmd(argv, timeout=120):
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                events.append("gh_list")
                return subprocess.CompletedProcess(argv, 0, stdout=list_responses.pop(0), stderr="")
            events.append("gh_delete")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-5"])),
            mock.patch.object(
                spot_gcp,
                "_delete_instance_via_rest",
                return_value={"name": "op-del-5", "status": "RUNNING"},
            ),
            mock.patch.object(spot_gcp, "_wait_for_rest_operation", side_effect=fake_wait),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp.time, "monotonic", side_effect=[0.0, 0.5]),
            mock.patch.object(spot_gcp.time, "sleep"),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-5"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(events, ["gh_list", "wait:op-del-5", "gh_list", "gh_list", "gh_delete"])
        self.assertFalse(res["async"])
        cleanup = res["github_runner_cleanup"]
        self.assertEqual(cleanup["deregistered"], ["spot-ci-5-1"])
        self.assertEqual(cleanup["matched"][0]["status"], "offline")
        self.assertFalse(cleanup["matched"][0]["busy"])

    def test_rest_operation_failure_propagates_error_without_marking_deleted(self):
        empty_json = json.dumps([{"runners": []}])
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-5"])),
            mock.patch.object(
                spot_gcp,
                "_delete_instance_via_rest",
                return_value={"name": "op-fail", "status": "RUNNING"},
            ),
            mock.patch.object(
                spot_gcp,
                "_wait_for_rest_operation",
                return_value=("failed", "zone operation op-fail failed: quota"),
            ),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger") as save_mock,
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(
                spot_gcp,
                "_run_cmd",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=empty_json, stderr=""),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "op-fail failed"):
                spot_gcp.terminate_gcp_spot_instances(
                    names=["spot-ci-5"],
                    deregister_github_runners=True,
                    github_org="example-org",
                    confirm=True,
                )

        self.assertEqual(save_mock.call_count, 0)
        self.assertEqual(reg_mock.call_count, 0)
        self.assertEqual(ssh_mock.call_count, 0)

    def test_rest_operation_timeout_preserves_pending_async_result(self):
        empty_json = json.dumps([{"runners": []}])
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-5"])),
            mock.patch.object(
                spot_gcp,
                "_delete_instance_via_rest",
                return_value={"name": "op-slow", "status": "RUNNING"},
            ),
            mock.patch.object(
                spot_gcp,
                "_wait_for_rest_operation",
                return_value=("pending", "zone operation op-slow timed out after 60s"),
            ),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger") as save_mock,
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(
                spot_gcp,
                "_run_cmd",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=empty_json, stderr=""),
            ),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-5"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res["status"], "pending")
        self.assertTrue(res["async"])
        self.assertEqual(res["deleted"], [])
        self.assertEqual(res["pending_deletions"], [{"name": "spot-ci-5", "zone": "us-central1-a", "ip": "34.1.2.3"}])
        self.assertIn("timed out after 60s", res["github_runner_cleanup"]["errors"][0])
        self.assertEqual(save_mock.call_count, 0)
        self.assertEqual(reg_mock.call_count, 0)
        self.assertEqual(ssh_mock.call_count, 0)

    def test_non_deregister_rest_delete_stays_async_with_running_op(self):
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-5"])),
            mock.patch.object(
                spot_gcp,
                "_delete_instance_via_rest",
                return_value={"name": "op-running", "status": "RUNNING"},
            ),
            mock.patch.object(spot_gcp, "_wait_for_rest_operation") as wait_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-5"],
                deregister_github_runners=False,
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertTrue(res["async"])
        self.assertEqual(wait_mock.call_count, 0)

    def test_missing_id_and_cli_missing_or_timeout_do_not_crash_vm_delete(self):
        missing_id_json = json.dumps(
            [{"runners": [{"name": "spot-ci-6-1", "status": "offline", "busy": False, "labels": []}]}]
        )

        # Case 1: gh CLI not installed (FileNotFoundError)
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-6"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=FileNotFoundError("No such file or directory: 'gh'")),
        ):
            res_missing = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-6"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res_missing["status"], "terminated")
        self.assertIn("gh CLI is not installed", res_missing["github_runner_cleanup"]["errors"][0])

        # Case 2: missing runner id before delete + TimeoutExpired during post-cleanup
        calls = {"n": 0}

        def fake_timeout(argv, timeout=120):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(argv, 0, stdout=missing_id_json, stderr="")
            raise subprocess.TimeoutExpired(argv, timeout)

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-6"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_timeout),
        ):
            res_timeout = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-6"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res_timeout["status"], "terminated")
        errs = res_timeout["github_runner_cleanup"]["errors"]
        self.assertTrue(any("missing runner id" in e for e in errs))
        self.assertTrue(any("timed out" in e for e in errs))

    def test_already_gone_vm_sweeps_stale_runner(self):
        runners_json = json.dumps(
            [{"runners": [{"id": 401, "name": "spot-gone-1", "status": "offline", "busy": False, "labels": []}]}]
        )

        def fake_run_cmd(argv, timeout=120):
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live([])),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-gone"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual(res["already_gone"], ["spot-gone"])
        self.assertEqual(res["github_runner_cleanup"]["deregistered"], ["spot-gone-1"])

    def test_extract_github_org_and_host_url_precedence(self):
        self.assertEqual(spot_gcp._extract_github_org_from_runner_cfg({"target": "example-org"}), "example-org")
        self.assertEqual(
            spot_gcp._extract_github_target_from_runner_cfg({"target": "example-org"}),
            ("example-org", "github.com"),
        )
        self.assertEqual(spot_gcp._extract_github_target_from_runner_cfg({"target": "example-org/repo"}), (None, None))
        self.assertEqual(
            spot_gcp._extract_github_target_from_runner_cfg({"target": "owner/repo", "url": "https://github.com/example-org"}),
            ("example-org", "github.com"),
        )
        self.assertEqual(
            spot_gcp._extract_github_target_from_runner_cfg({"url": "https://ghe.example.com/example-org"}),
            ("example-org", "ghe.example.com"),
        )
        # Explicit repo URL override, non-https URL, or URL with port must not target an org pool.
        self.assertEqual(
            spot_gcp._extract_github_target_from_runner_cfg({"target": "example-org", "url": "https://github.com/example-org/repo"}),
            (None, None),
        )
        self.assertEqual(
            spot_gcp._extract_github_target_from_runner_cfg({"url": "http://ghe.example.com/example-org"}),
            (None, None),
        )
        self.assertEqual(
            spot_gcp._extract_github_target_from_runner_cfg({"url": "https://ghe.example.com:8443/example-org"}),
            (None, None),
        )

    def test_scale_down_auto_wires_github_org_when_gh_present_and_skips_when_missing(self):
        fake_reg = {
            "hosts": [
                {"name": "spot-arm64-1", "arch": "arm64", "zone": "us-central1-a", "pinned": False, "floor": False},
            ]
        }
        with (
            mock.patch.object(spot_gcp, "read_host_registry", return_value=fake_reg),
            mock.patch.object(spot_gcp.shutil, "which", return_value="/usr/bin/gh"),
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
        kwargs = term_mock.call_args.kwargs
        self.assertTrue(kwargs["deregister_github_runners"])
        self.assertEqual(kwargs["github_org"], "example-org")
        self.assertEqual(kwargs["github_host"], "github.com")
        self.assertEqual(kwargs["drain_timeout_seconds"], 300)

        with (
            mock.patch.object(spot_gcp, "read_host_registry", return_value=fake_reg),
            mock.patch.object(spot_gcp.shutil, "which", return_value="/usr/bin/gh"),
            mock.patch.object(spot_gcp, "terminate_gcp_spot_instances", return_value={"status": "terminated"}) as term_ghes_mock,
        ):
            spot_gcp.evaluate_queue_scaling(
                queued_jobs=0,
                active_tokens=0,
                idle_minutes=35,
                arch="arm64",
                min_hosts=0,
                scale_down_idle_minutes=30,
                github_runner={"url": "https://ghe.example.com/example-org"},
                project="demo-project",
                demo_mode=False,
                confirm=True,
            )
        self.assertEqual(term_ghes_mock.call_args.kwargs["github_host"], "ghe.example.com")

        with (
            mock.patch.object(spot_gcp, "read_host_registry", return_value=fake_reg),
            mock.patch.object(spot_gcp.shutil, "which", return_value=None),
            mock.patch.object(spot_gcp, "terminate_gcp_spot_instances", return_value={"status": "terminated"}) as term_mock,
        ):
            out_no_gh = spot_gcp.evaluate_queue_scaling(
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

        self.assertEqual(out_no_gh["decision"], "scale_down")
        kwargs_no_gh = term_mock.call_args.kwargs
        self.assertFalse(kwargs_no_gh["deregister_github_runners"])
        self.assertIsNone(kwargs_no_gh["github_org"])
        self.assertEqual(kwargs_no_gh["drain_timeout_seconds"], 0)

    def test_mcp_server_forwards_runner_drain_arguments_and_supports_demo_dry_run(self):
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
                    "github_host": "ghe.example.com",
                    "drain_timeout_seconds": 120,
                    "force_deregister_busy": True,
                    "confirm": False,
                },
            )
        kwargs = term_mock.call_args.kwargs
        self.assertTrue(kwargs["deregister_github_runners"])
        self.assertEqual(kwargs["github_org"], "example-org")
        self.assertEqual(kwargs["github_host"], "ghe.example.com")
        self.assertEqual(kwargs["drain_timeout_seconds"], 120)
        self.assertTrue(kwargs["force_deregister_busy"])

        demo_vm_name = spot_mcp_server._demo_instances()[0]["name"]
        with (
            mock.patch.object(
                spot_mcp_server,
                "_load_config",
                return_value={"demo_mode": True, "gcp_project": "", "allowed_name_prefixes": ["spot-"]},
            ),
            mock.patch.object(spot_mcp_server, "terminate_gcp_spot_instances") as live_term_mock,
        ):
            demo_out = spot_mcp_server._handle_tool_call(
                "spot_terminate",
                {
                    "names": [demo_vm_name],
                    "deregister_github_runners": True,
                    "github_org": "example-org",
                    "confirm": False,
                },
            )
        self.assertEqual(live_term_mock.call_count, 0)
        structured = demo_out["structuredContent"]
        self.assertEqual(structured["status"], "dry_run")
        self.assertEqual(structured["github_runner_cleanup"]["org"], "example-org")
        self.assertEqual(structured["github_runner_cleanup"]["matched"][0]["name"], f"{demo_vm_name}-1")

    def test_idle_delete_failure_on_newly_busy_runner_preserves_vm(self):
        idle_json = json.dumps(
            [{"runners": [{"id": 501, "name": "spot-ci-7-1", "status": "online", "busy": False, "labels": []}]}]
        )
        busy_json = json.dumps(
            [{"runners": [{"id": 501, "name": "spot-ci-7-1", "status": "online", "busy": True, "labels": []}]}]
        )
        list_responses = [idle_json, busy_json]

        def fake_run_cmd(argv, timeout=120):
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=list_responses.pop(0), stderr="")
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr="gh: Runner is currently running a job (HTTP 422)",
            )

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-7"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-7"],
                deregister_github_runners=True,
                github_org="example-org",
                drain_timeout_seconds=0,
                force_deregister_busy=False,
                confirm=True,
            )

        self.assertEqual(res["status"], "skipped_busy")
        self.assertEqual(res["deleted"], [])
        self.assertEqual(res["skipped_busy_vms"], ["spot-ci-7"])
        self.assertEqual(res["github_runner_cleanup"]["skipped_busy"], ["spot-ci-7-1"])
        self.assertEqual(res["github_runner_cleanup"]["errors"], [])
        self.assertEqual(del_mock.call_count, 0)
        self.assertEqual(reg_mock.call_count, 0)
        self.assertEqual(ssh_mock.call_count, 0)

    def test_idle_delete_failure_on_newly_busy_runner_drains_when_timeout_set(self):
        idle_json = json.dumps(
            [{"runners": [{"id": 502, "name": "spot-ci-7-1", "status": "online", "busy": False, "labels": []}]}]
        )
        busy_json = json.dumps(
            [{"runners": [{"id": 502, "name": "spot-ci-7-1", "status": "online", "busy": True, "labels": []}]}]
        )
        empty_json = json.dumps([{"runners": []}])
        list_responses = [idle_json, busy_json, idle_json, empty_json]
        del_attempts = {"n": 0}

        def fake_run_cmd(argv, timeout=120):
            if argv[:2] == ["gh", "api"] and "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=list_responses.pop(0), stderr="")
            del_attempts["n"] += 1
            if del_attempts["n"] == 1:
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    stdout="",
                    stderr="gh: Runner is currently running a job (HTTP 422)",
                )
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-7"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp.time, "monotonic", side_effect=[0.0, 0.2]),
            mock.patch.object(spot_gcp.time, "sleep") as sleep_mock,
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-7"],
                deregister_github_runners=True,
                github_org="example-org",
                drain_timeout_seconds=10,
                force_deregister_busy=False,
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual(sleep_mock.call_count, 1)
        self.assertEqual(del_mock.call_count, 1)
        self.assertEqual(res["github_runner_cleanup"]["deregistered"], ["spot-ci-7-1"])
        self.assertEqual(res["github_runner_cleanup"]["skipped_busy"], [])
        self.assertEqual(res["github_runner_cleanup"]["errors"], [])

    def test_pending_deletion_retry_settles_already_gone_ledger_entry(self):
        ledger = {
            "accrued_spend_usd": 0.0,
            "instances": {
                "spot-ci-8": {
                    "status": "running",
                    "hourly_usd": 0.6,
                    "launched_at": "2026-12-26T20:00:00Z",
                }
            },
        }
        empty_json = json.dumps([{"runners": []}])
        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live([])),
            mock.patch.object(spot_gcp, "load_ledger", return_value=ledger),
            mock.patch.object(spot_gcp, "save_ledger") as save_mock,
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(
                spot_gcp,
                "_run_cmd",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=empty_json, stderr=""),
            ),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-8"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual(res["already_gone"], ["spot-ci-8"])
        self.assertEqual(save_mock.call_count, 1)
        self.assertEqual(ledger["instances"]["spot-ci-8"]["status"], "terminated")
        self.assertEqual(res["budget"]["active_managed_count"], 0)
        self.assertEqual(res["budget"]["active_hourly_burn_usd"], 0.0)
        self.assertGreater(res["budget"]["accrued_spend_usd"], 0.0)

    def test_github_host_passed_to_gh_api_list_and_delete_and_validated(self):
        runners_json = json.dumps(
            [{"runners": [{"id": 601, "name": "spot-ci-9-1", "status": "online", "busy": False, "labels": []}]}]
        )
        calls: list[list[str]] = []

        def fake_run_cmd(argv, timeout=120):
            calls.append(argv)
            if "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(spot_gcp, "list_gcp_instances", return_value=self._sample_live(["spot-ci-9"])),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-9"],
                deregister_github_runners=True,
                github_org="example-org",
                github_host="ghe.example.com",
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual(res["github_runner_cleanup"]["host"], "ghe.example.com")
        self.assertGreaterEqual(len(calls), 2)
        for cmd in calls:
            self.assertEqual(cmd[:4], ["gh", "api", "--hostname", "ghe.example.com"])

        with self.assertRaisesRegex(ValueError, "Invalid GitHub hostname"):
            spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci-9"],
                deregister_github_runners=True,
                github_org="example-org",
                github_host="ghe.example.com:8443/bad",
                confirm=False,
            )

    def test_ambiguous_busy_runner_preserves_target_vm_without_deleting_runner(self):
        runners_json = json.dumps(
            [{"runners": [{"id": 701, "name": "spot-ci-1", "status": "online", "busy": True, "labels": []}]}]
        )
        calls: list[list[str]] = []

        def fake_run_cmd(argv, timeout=120):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(
                spot_gcp,
                "list_gcp_instances",
                return_value=self._sample_live(["spot-ci", "spot-ci-1"]),
            ),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger") as save_mock,
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci"],
                deregister_github_runners=True,
                github_org="example-org",
                force_deregister_busy=False,
                confirm=True,
            )

        self.assertEqual(res["status"], "skipped_busy")
        self.assertEqual(res["deleted"], [])
        self.assertEqual(res["skipped_busy_vms"], ["spot-ci"])
        cleanup = res["github_runner_cleanup"]
        self.assertEqual(cleanup["skipped_busy"], ["spot-ci-1"])
        self.assertEqual(cleanup["deregistered"], [])
        self.assertTrue(cleanup["matched"][0]["ambiguous"])
        self.assertEqual(del_mock.call_count, 0)
        self.assertEqual(save_mock.call_count, 0)
        self.assertEqual(reg_mock.call_count, 0)
        self.assertEqual(ssh_mock.call_count, 0)
        self.assertFalse(any("-X" in c and "DELETE" in c for c in calls))

    def test_explicit_spot_vm_label_disambiguates_sibling_runner_ownership(self):
        runners_payload = [
            {
                "runners": [
                    {
                        "id": 801,
                        "name": "spot-ci-1",
                        "status": "online",
                        "busy": False,
                        "labels": [{"name": "spot-vm:spot-ci"}],
                    },
                    {
                        "id": 802,
                        "name": "spot-ci-1-1",
                        "status": "online",
                        "busy": True,
                        "labels": [{"name": "spot-vm:spot-ci-1"}],
                    },
                ]
            }
        ]
        empty_json = json.dumps([{"runners": []}])
        list_responses = [json.dumps(runners_payload), empty_json]
        calls: list[list[str]] = []

        def fake_run_cmd(argv, timeout=120):
            calls.append(argv)
            if "-X" not in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=list_responses.pop(0), stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(
                spot_gcp,
                "list_gcp_instances",
                return_value=self._sample_live(["spot-ci", "spot-ci-1"]),
            ),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual([d["name"] for d in res["deleted"]], ["spot-ci"])
        del_mock.assert_called_once_with("demo-project", "us-central1-a", "spot-ci", non_autodelete_disks=[])
        cleanup = res["github_runner_cleanup"]
        self.assertEqual(cleanup["deregistered"], ["spot-ci-1"])
        self.assertEqual(cleanup["skipped_busy"], [])
        delete_calls = [c for c in calls if "-X" in c and "DELETE" in c]
        self.assertEqual(len(delete_calls), 1)
        self.assertTrue(delete_calls[0][-1].endswith("/801"))

        startup = spot_gcp.build_startup_script(
            arch="amd64",
            github_runner={"target": "example-org", "token_secret_name": "gh-tok"},
        )
        self.assertIn("spot-vm:$(hostname)", startup)

    def test_batch_terminate_preserves_all_possible_owners_of_ambiguous_busy_runner(self):
        runners_json = json.dumps(
            [{"runners": [{"id": 901, "name": "spot-ci-1", "status": "online", "busy": True, "labels": []}]}]
        )
        calls: list[list[str]] = []

        def fake_run_cmd(argv, timeout=120):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(
                spot_gcp,
                "list_gcp_instances",
                return_value=self._sample_live(["spot-ci", "spot-ci-1"]),
            ),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", return_value={"status": "DONE"}) as del_mock,
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger") as save_mock,
            mock.patch.object(spot_gcp, "update_host_registry_entry") as reg_mock,
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases") as ssh_mock,
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci", "spot-ci-1"],
                deregister_github_runners=True,
                github_org="example-org",
                force_deregister_busy=False,
                confirm=True,
            )

        self.assertEqual(res["status"], "skipped_busy")
        self.assertEqual(res["deleted"], [])
        self.assertEqual(res["skipped_busy_vms"], ["spot-ci", "spot-ci-1"])
        cleanup = res["github_runner_cleanup"]
        self.assertEqual(cleanup["skipped_busy"], ["spot-ci-1"])
        self.assertEqual(cleanup["deregistered"], [])
        self.assertEqual(cleanup["matched"][0]["candidate_vms"], ["spot-ci", "spot-ci-1"])
        self.assertTrue(cleanup["matched"][0]["ambiguous"])
        self.assertEqual(del_mock.call_count, 0)
        self.assertEqual(save_mock.call_count, 0)
        self.assertEqual(reg_mock.call_count, 0)
        self.assertEqual(ssh_mock.call_count, 0)
        self.assertFalse(any("-X" in c and "DELETE" in c for c in calls))

    def test_batch_terminate_sweeps_idle_ambiguous_runner_after_both_owners_deleted(self):
        runners_json = json.dumps(
            [{"runners": [{"id": 902, "name": "spot-ci-1", "status": "online", "busy": False, "labels": []}]}]
        )
        events: list[str] = []

        def fake_delete_rest(proj, zone, name, non_autodelete_disks=None):
            events.append(f"vm_del:{name}")
            return {"status": "DONE"}

        def fake_run_cmd(argv, timeout=120):
            if "-X" in argv and "DELETE" in argv:
                events.append(f"runner_del:{argv[-1].rsplit('/', 1)[-1]}")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            events.append("runner_list")
            return subprocess.CompletedProcess(argv, 0, stdout=runners_json, stderr="")

        with (
            mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-project"),
            mock.patch.object(
                spot_gcp,
                "list_gcp_instances",
                return_value=self._sample_live(["spot-ci", "spot-ci-1"]),
            ),
            mock.patch.object(spot_gcp, "_delete_instance_via_rest", side_effect=fake_delete_rest),
            mock.patch.object(spot_gcp, "load_ledger", return_value={"instances": {}, "accrued_spend_usd": 0.0}),
            mock.patch.object(spot_gcp, "save_ledger"),
            mock.patch.object(spot_gcp, "update_host_registry_entry"),
            mock.patch.object(spot_gcp, "_prune_ssh_config_aliases"),
            mock.patch.object(spot_gcp, "cleanup_ssh_known_hosts"),
            mock.patch.object(spot_gcp, "summarize_budget", return_value={}),
            mock.patch.object(spot_gcp, "_run_cmd", side_effect=fake_run_cmd),
        ):
            res = spot_gcp.terminate_gcp_spot_instances(
                names=["spot-ci", "spot-ci-1"],
                deregister_github_runners=True,
                github_org="example-org",
                confirm=True,
            )

        self.assertEqual(res["status"], "terminated")
        self.assertEqual([d["name"] for d in res["deleted"]], ["spot-ci", "spot-ci-1"])
        self.assertEqual(res["github_runner_cleanup"]["deregistered"], ["spot-ci-1"])
        # Ambiguous runner must NOT be deleted until both candidate VMs are deleted.
        self.assertEqual(events, ["runner_list", "vm_del:spot-ci", "vm_del:spot-ci-1", "runner_list", "runner_del:902"])


if __name__ == "__main__":
    unittest_main()
