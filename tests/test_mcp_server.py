"""JSON-RPC 2.0 integration and unit tests for spot_mcp_server.py, spot_providers.py, spot_gcp.py, and spot_hooks.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "plugins" / "spot-instance" / "scripts"
SERVER = SCRIPTS_DIR / "spot_mcp_server.py"
HOOKS = SCRIPTS_DIR / "spot_hooks.py"

sys.path.insert(0, str(SCRIPTS_DIR))
import spot_gcp  # noqa: E402
import spot_hooks  # noqa: E402
import spot_mcp_server  # noqa: E402
import spot_providers  # noqa: E402


def _rpc_session(requests: list[dict], env_extra: dict[str, str] | None = None) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["SPOT_DATA_DIR"] = tmp
        env["SPOT_SSH_DIR"] = tmp
        env.setdefault("SPOT_DEMO_MODE", "true")
        if env_extra:
            env.update(env_extra)
        stdin_data = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, "-B", str(SERVER), "--data-dir", tmp],
            input=stdin_data,
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
            check=True,
        )
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


class McpServerTests(unittest.TestCase):
    def test_initialize_tools_resource_and_demo_mode(self) -> None:
        resps = _rpc_session([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "ui://spot-instance/dashboard.html"}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "spot_dashboard", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "spot_find_deals", "arguments": {"arch": "arm64", "geo_area": "north_america", "min_vcpu": 16, "runtime_minutes": 60}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "spot_os_catalog", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "spot_launch_instance", "arguments": {"name": "test-arm-vm", "machine_type": "n4a-standard-16", "os_preset": "ubuntu-2404-lts", "max_runtime_minutes": 0, "idle_shutdown_minutes": 15, "confirm": False}}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "spot_ssh_config", "arguments": {"name": "spot-dev-arm64-01", "mode": "direct", "ssh_alias_prefix": ""}}},
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "spot_ops_telemetry", "arguments": {"instance_name": "spot-dev-arm64-01"}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "spot_budget", "arguments": {"action": "status"}}},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "spot_sweep_disks", "arguments": {"confirm": False}}},
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "spot_ops_telemetry", "arguments": {"instance_name": "all"}}},
        ])
        by_id = {r["id"]: r["result"] for r in resps}
        self.assertEqual(by_id[1]["serverInfo"]["version"], "1.0.1")
        tools = {t["name"]: t for t in by_id[2]["tools"]}
        self.assertEqual(len(tools), 17)
        self.assertIn("spot_sweep_disks", tools)
        self.assertIn("spot_host_registry", tools)
        self.assertIn("spot_scale_queue", tools)
        self.assertIn("spot_install_ops_agent", tools)
        self.assertIn("spot_ssh_exec", tools)
        self.assertIn("spot_configure_sshd", tools)
        self.assertIn("spot_launch_farm_pair", tools)
        self.assertEqual(tools["spot_dashboard"]["_meta"]["com.google.antigravity/ui"]["entrypoints"][0]["type"], "aux_pane")
        self.assertEqual(by_id[3]["resources"][0]["mimeType"], "text/html;profile=mcp-app")
        html_text = by_id[4]["contents"][0]["text"]
        self.assertIn("ui/initialize", html_text)
        self.assertIn("Fleet & SSH", html_text)
        self.assertIn("Observability", html_text)
        self.assertIn("Spot Finder", html_text)
        self.assertIn("4 Billing", html_text)
        self.assertIn("AMD64", html_text)
        self.assertIn("Configure SSHD", html_text)
        self.assertNotIn("Launch Studio", html_text)
        self.assertNotIn("Budget & Clouds", html_text)
        snap = by_id[5]["structuredContent"]
        self.assertEqual(snap["connection_mode"], "demo")
        self.assertTrue(any(d["arch"] == "x86_64" for d in snap["deals"]))
        self.assertTrue(any(d["arch"] == "arm64" for d in snap["deals"]))
        self.assertTrue(all(d["arch"] == "arm64" and d["vcpu"] >= 16 for d in by_id[6]["structuredContent"]["deals"]))
        self.assertGreaterEqual(len(by_id[7]["structuredContent"]["os_presets"]), 4)
        self.assertEqual(by_id[8]["structuredContent"]["status"], "dry_run")
        self.assertEqual(by_id[8]["structuredContent"]["instance"]["lifecycle"], "watchdog")
        self.assertNotIn("--max-run-duration", by_id[8]["structuredContent"]["command_preview"])
        self.assertIn("Host spot-dev-arm64-01", by_id[9]["structuredContent"]["ssh_config"])
        self.assertTrue(any("SPOT_BOOTSTRAP_COMPLETE" in ln for ln in by_id[10]["structuredContent"]["serial_bootstrap_tail"]))
        self.assertIn("cpu_series", by_id[10]["structuredContent"]["metrics"])
        self.assertIn("memory_series", by_id[10]["structuredContent"]["metrics"])
        self.assertIn("network_series", by_id[10]["structuredContent"]["metrics"])
        self.assertIn("load_series", by_id[10]["structuredContent"]["metrics"])
        self.assertIn("disk_io_series", by_id[10]["structuredContent"]["metrics"])
        self.assertIn("disk_iops_series", by_id[10]["structuredContent"]["metrics"])
        self.assertIn("filesystems", by_id[10]["structuredContent"]["metrics"])
        self.assertTrue(by_id[11]["structuredContent"]["unlimited"])
        self.assertFalse(by_id[11]["structuredContent"]["enforced"])
        self.assertIsNone(by_id[11]["structuredContent"]["total_budget_limit_usd"])
        self.assertIsNone(by_id[11]["structuredContent"]["remaining_budget_usd"])
        self.assertEqual(by_id[12]["structuredContent"]["status"], "dry_run")
        self.assertEqual(by_id[13]["structuredContent"]["mode"], "fleet")
        self.assertGreaterEqual(len(by_id[13]["structuredContent"]["instances_metrics"]), 2)

    def test_auto_live_mode_when_gcloud_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            old_demo = os.environ.pop("SPOT_DEMO_MODE", None)
            os.environ["SPOT_DATA_DIR"] = tmp
            try:
                with mock.patch("spot_mcp_server.has_live_gcloud", return_value=(True, "sample-proj")):
                    cfg = spot_mcp_server._load_config()
                    self.assertFalse(cfg["demo_mode"])
                    self.assertEqual(cfg["gcp_project"], "sample-proj")
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)
                if old_demo is not None:
                    os.environ["SPOT_DEMO_MODE"] = old_demo

    def test_shapes_isa_ram_dynamic_and_regions(self) -> None:
        c2d = spot_providers.rank_spot_deals(
            min_vcpu=32,
            required_isa=["no_avx512"],
            region="us-south1",
        )
        self.assertGreaterEqual(len(c2d["deals"]), 1)
        self.assertTrue(all(d["series"] in {"c2d", "n2d", "t2d"} for d in c2d["deals"]))

        ddr5_32 = spot_providers.rank_spot_deals(
            min_vcpu=32,
            ram_type="ddr5",
            series_filter=["c4d", "n4a"],
            region="us-central1",
            limit=50,
        )
        self.assertTrue(any(d["machine_type"] == "c4d-highcpu-32" for d in ddr5_32["deals"]))
        self.assertTrue(any(d["machine_type"] == "n4a-standard-64" for d in ddr5_32["deals"]))

        custom_spec = spot_providers.resolve_shape_spec("n4a-custom-12-24576", region="us-east5")
        self.assertEqual(custom_spec.vcpu, 12)
        self.assertEqual(custom_spec.ram_gb, 24.0)
        self.assertEqual(custom_spec.disk_type, "hyperdisk-balanced")

    def test_flexible_budget_launch_options_and_disk_sweep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                # Budget restrictions are disabled: high-cost 64-vCPU launches always preview cleanly
                high_cap = spot_gcp.manage_budget(action="set_limit", total_budget_limit_usd=250.0, hourly_burn_cap_usd=5.0)
                self.assertTrue(high_cap["unlimited"])
                self.assertIsNone(high_cap["total_budget_limit_usd"])
                self.assertIsNone(high_cap["remaining_budget_usd"])

                big_prev = spot_gcp.launch_gcp_spot_instance(
                    name="spot-big-amd64",
                    machine_type="c4d-standard-64",
                    region="us-central1",
                    max_runtime_minutes=1440,
                    confirm=False,
                )
                self.assertEqual(big_prev["instance"]["arch"], "x86_64")
                self.assertGreater(big_prev["instance"]["worst_case_usd"], 10.0)

                # Custom SA, shutdown script, extra SSH keys, empty alias prefix
                preview = spot_gcp.launch_gcp_spot_instance(
                    name="farm-c4d-01",
                    machine_type="c4d-highcpu-32",
                    region="us-central1",
                    max_runtime_minutes=0,
                    idle_shutdown_minutes=20,
                    service_account="builder@proj.iam.gserviceaccount.com",
                    shutdown_script="#!/bin/sh\nsync\n",
                    extra_ssh_keys=["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExtraPeerKey peer"],
                    ssh_alias_prefix="",
                    confirm=False,
                )
                self.assertEqual(preview["instance"]["ssh_alias"], "farm-c4d-01")
                self.assertTrue(preview["has_shutdown_script"])
                self.assertIn("--service-account=builder@proj.iam.gserviceaccount.com", preview["command_preview"])
                self.assertIn("spot-idle-watchdog.sh", "\n".join(preview["startup_script_lines"]))

                # Spot VMs are deletable in parallel; unmanaged STANDARD VMs remain protected
                fake_vms = [
                    {
                        "name": "preexisting-std-vm",
                        "zone": "projects/p/zones/us-central1-a",
                        "machineType": "projects/p/machineTypes/e2-medium",
                        "status": "RUNNING",
                        "labels": {},
                        "scheduling": {"provisioningModel": "STANDARD"},
                        "networkInterfaces": [],
                    },
                    {
                        "name": "unmanaged-spot-vm",
                        "zone": "projects/p/zones/us-central1-a",
                        "machineType": "projects/p/machineTypes/c4d-highcpu-8",
                        "status": "RUNNING",
                        "labels": {},
                        "scheduling": {"provisioningModel": "SPOT"},
                        "networkInterfaces": [],
                    },
                    {
                        "name": "farm-node-1",
                        "zone": "projects/p/zones/us-central1-a",
                        "machineType": "projects/p/machineTypes/c4d-highcpu-32",
                        "status": "RUNNING",
                        "labels": {},
                        "scheduling": {"provisioningModel": "SPOT"},
                        "networkInterfaces": [],
                    },
                ]
                fake_list = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(fake_vms), stderr="")
                with mock.patch("spot_gcp._run_cmd", return_value=fake_list):
                    with self.assertRaises(spot_gcp.UnmanagedInstanceError):
                        spot_gcp.terminate_gcp_spot_instances(names=["preexisting-std-vm"], allow_prefixes=["farm-"], project="demo", confirm=True)
                    dry_term = spot_gcp.terminate_gcp_spot_instances(names=["unmanaged-spot-vm", "farm-node-1"], allow_prefixes=["farm-"], project="demo", confirm=False)
                    self.assertEqual([t["name"] for t in dry_term["targets"]], ["unmanaged-spot-vm", "farm-node-1"])
                    ok_del = spot_gcp.terminate_gcp_spot_instances(names=["unmanaged-spot-vm", "farm-node-1"], project="demo", confirm=True)
                    self.assertEqual(ok_del["status"], "terminated")
                    self.assertEqual(len(ok_del["deleted"]), 2)

                # Orphan disk sweep preview
                fake_disks = [
                    {"name": "spot-orphan-1", "zone": "projects/p/zones/us-central1-a", "sizeGb": "50", "type": "projects/p/diskTypes/pd-balanced", "labels": {}},
                    {"name": "keep-other-disk", "zone": "projects/p/zones/us-central1-a", "sizeGb": "100", "type": "projects/p/diskTypes/pd-balanced", "labels": {}},
                ]
                fake_disk_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(fake_disks), stderr="")
                with mock.patch("spot_gcp._run_cmd", return_value=fake_disk_proc):
                    sweep = spot_gcp.sweep_orphan_disks(project="demo", confirm=False)
                    self.assertEqual(sweep["count"], 1)
                    self.assertEqual(sweep["orphan_disks"][0]["name"], "spot-orphan-1")
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_instance_requirements_and_per_runner_capacity(self) -> None:
        reqs = {
            "arch": "x86",
            "required_isa": ["avx-512"],
            "min_vcpu": 32,
            "min_vcpu_per_runner": 8,
            "min_ram_gb_per_runner": 16,
        }
        ranked = spot_providers.rank_spot_deals(instance_requirements=reqs, region="us-central1", limit=10)
        self.assertGreaterEqual(len(ranked["deals"]), 1)
        top = ranked["deals"][0]
        self.assertEqual(top["arch"], "x86_64")
        self.assertIn("avx512", top["isa_features"])
        self.assertGreaterEqual(top["vcpu"], 32)
        self.assertGreaterEqual(top["ram_gb"], 64.0)
        self.assertGreaterEqual(top["runner_capacity"], 4)

        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                # Auto-select shape from requirements
                auto_prev = spot_gcp.launch_gcp_spot_instance(
                    name="spot-req-auto",
                    instance_requirements=reqs,
                    confirm=False,
                )
                self.assertEqual(auto_prev["instance"]["arch"], "x86_64")
                self.assertIn("avx512", auto_prev["instance"]["isa_features"])
                self.assertGreaterEqual(auto_prev["instance"]["vcpu"], 32)
                self.assertGreaterEqual(auto_prev["instance"]["ram_gb"], 64.0)

                # Reject incompatible shape (n2d lacks avx512)
                with self.assertRaises(ValueError):
                    spot_gcp.launch_gcp_spot_instance(
                        name="spot-req-bad-isa",
                        machine_type="n2d-standard-32",
                        instance_requirements=reqs,
                        confirm=False,
                    )

                # Reject too-small shape (c4d-highcpu-16 < 32 vCPU / 64 GiB)
                with self.assertRaises(ValueError):
                    spot_gcp.launch_gcp_spot_instance(
                        name="spot-req-too-small",
                        machine_type="c4d-highcpu-16",
                        instance_requirements=reqs,
                        confirm=False,
                    )
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_github_runner_cloud_init_and_token_redaction(self) -> None:
        reqs = {
            "arch": "x86",
            "required_isa": ["avx512"],
            "min_vcpu": 32,
            "min_vcpu_per_runner": 8,
            "min_ram_gb_per_runner": 16,
        }
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                # 1. Secret Manager mode
                sm_prev = spot_gcp.launch_gcp_spot_instance(
                    name="spot-gh-sm",
                    max_runtime_minutes=0,
                    idle_shutdown_minutes=15,
                    instance_requirements=reqs,
                    github_runner={
                        "target": "swack-tools/example-repo",
                        "token_secret_name": "gh-runner-reg-token",
                        "runner_count": "auto",
                        "labels": ["self-hosted", "linux", "x64", "avx512"],
                        "ephemeral": True,
                    },
                    confirm=False,
                )
                startup = "\n".join(sm_prev["startup_script_lines"])
                self.assertIn("gcloud secrets versions access latest --secret=\"gh-runner-reg-token\"", startup)
                self.assertIn("https://www.googleapis.com/auth/cloud-platform", sm_prev["command_preview"])
                self.assertIn("SPOT_GITHUB_RUNNER_ACTIVE", startup)
                self.assertIn("Runner.Worker", startup)
                self.assertGreaterEqual(sm_prev["instance"]["github_runner"]["runner_count"], 4)

                # 2. Direct registration_token mode -> redacted everywhere in preview
                secret_val = "A_FAKE_TEST_REG_TOKEN_VALUE"
                tok_prev = spot_gcp.launch_gcp_spot_instance(
                    name="spot-gh-tok",
                    instance_requirements=reqs,
                    github_runner={
                        "target": "swack-tools/example-repo",
                        "registration_token": secret_val,
                    },
                    confirm=False,
                )
                serialized = json.dumps(tok_prev)
                self.assertNotIn(secret_val, serialized)
                self.assertEqual(tok_prev["instance"]["github_runner"]["registration_token"], "<REDACTED>")
                self.assertIn("spot-gh-runner-token", "\n".join(tok_prev["startup_script_lines"]))
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_hooks_multiline_prefixes_and_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SPOT_DATA_DIR=tmp)
            # 1. Multiline backslash-continued gcloud create with SPOT + auto-delete (no --max-run-duration) -> ALLOW
            multiline_ok = (
                "gcloud compute instances create farm-node-1 \\\n"
                "  --zone=us-central1-a \\\n"
                "  --provisioning-model=SPOT \\\n"
                "  --boot-disk-auto-delete"
            )
            p_ok = subprocess.run(
                [sys.executable, "-B", str(HOOKS), "pre-tool"],
                input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": multiline_ok}}}),
                capture_output=True, text=True, env=env, timeout=10, check=True,
            )
            self.assertEqual(json.loads(p_ok.stdout), {"decision": "allow"})

            # 2. Non-prefixed delete in enforce mode -> DENY; prefix-matched delete -> ALLOW
            p_deny = subprocess.run(
                [sys.executable, "-B", str(HOOKS), "pre-tool"],
                input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "gcloud compute instances delete other-vm --zone us-central1-a"}}}),
                capture_output=True, text=True, env=env, timeout=10, check=True,
            )
            self.assertEqual(json.loads(p_deny.stdout)["decision"], "deny")

            p_pref = subprocess.run(
                [sys.executable, "-B", str(HOOKS), "pre-tool"],
                input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "gcloud compute instances delete spot-temp-1 --zone us-central1-a"}}}),
                capture_output=True, text=True, env=env, timeout=10, check=True,
            )
            self.assertEqual(json.loads(p_pref.stdout), {"decision": "allow"})

            # 3. hook_mode=warn allows non-prefixed delete
            Path(tmp, "config.json").write_text(json.dumps({"hook_mode": "warn"}), encoding="utf-8")
            p_warn = subprocess.run(
                [sys.executable, "-B", str(HOOKS), "pre-tool"],
                input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "gcloud compute instances delete other-vm --zone us-central1-a"}}}),
                capture_output=True, text=True, env=env, timeout=10, check=True,
            )
            self.assertEqual(json.loads(p_warn.stdout), {"decision": "allow"})

    def test_host_registry_build_farm_idle_guard_queue_scaling_and_macos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            old_reg = os.environ.get("SPOT_HOST_REGISTRY")
            os.environ["SPOT_DATA_DIR"] = tmp
            reg_file = str(Path(tmp) / "hosts.json")
            os.environ["SPOT_HOST_REGISTRY"] = reg_file
            try:
                # 1. Host registry sync, mark_ready, pin, remove
                synced = spot_gcp.sync_host_registry(
                    demo_instances=[
                        {"name": "spot-arm-1", "arch": "arm64", "machine_type": "n4a-standard-8", "zone": "us-central1-a", "external_ip": "1.2.3.4", "status": "RUNNING", "managed_by_plugin": True},
                        {"name": "spot-arm-2", "arch": "arm64", "machine_type": "n4a-standard-8", "zone": "us-central1-b", "external_ip": "1.2.3.5", "status": "RUNNING", "managed_by_plugin": True},
                    ],
                    registry_path=reg_file,
                )
                self.assertEqual(len(synced["hosts"]), 2)
                spot_gcp.update_host_registry_entry("spot-arm-1", ready=True, pinned=True, registry_path=reg_file)
                reg = spot_gcp.read_host_registry(reg_file)
                h1 = next(h for h in reg["hosts"] if h["name"] == "spot-arm-1")
                self.assertTrue(h1["ready"] and h1["pinned"])

                # 2. Queue scaling: scale_up on queued jobs, hold on active_tokens & 20m under 30m default, scale_down at 35m skips pinned & floor
                up = spot_gcp.evaluate_queue_scaling(queued_jobs=4, arch="arm64", max_hosts=4, registry_path=reg_file, demo_mode=True)
                self.assertEqual(up["decision"], "scale_up")
                hold = spot_gcp.evaluate_queue_scaling(queued_jobs=0, active_tokens=2, idle_minutes=30, arch="arm64", registry_path=reg_file, demo_mode=True)
                self.assertEqual(hold["decision"], "hold")
                hold_under_30 = spot_gcp.evaluate_queue_scaling(queued_jobs=0, active_tokens=0, idle_minutes=20, arch="arm64", min_hosts=0, registry_path=reg_file, demo_mode=True)
                self.assertEqual(hold_under_30["decision"], "hold")
                down = spot_gcp.evaluate_queue_scaling(queued_jobs=0, active_tokens=0, idle_minutes=35, arch="arm64", min_hosts=0, registry_path=reg_file, demo_mode=True)
                self.assertEqual(down["decision"], "scale_down")
                self.assertEqual(down["action_preview"]["target"], "spot-arm-2")
                spot_gcp.update_host_registry_entry("spot-arm-2", floor=True, registry_path=reg_file)
                hold_floor = spot_gcp.evaluate_queue_scaling(queued_jobs=0, active_tokens=0, idle_minutes=60, arch="arm64", min_hosts=0, registry_path=reg_file, demo_mode=True)
                self.assertEqual(hold_floor["decision"], "hold")

                # 3. Active-job idle guard + build_farm_config
                script = spot_gcp.build_startup_script(
                    package_bundles=["rust-farm"],
                    max_runtime_minutes=0,
                    idle_shutdown_minutes=15,
                    idle_guard_paths=["/mnt/build", "/home/*/build-*"],
                    idle_guard_command="pgrep -x cargo",
                    build_farm_config={
                        "tmpfs_build_dir": "/mnt/build",
                        "tmpfs_size_gb": 16,
                        "sccache_gcs_bucket": "my-sccache-bucket",
                        "sccache_basedirs": ["/mnt/build"],
                        "use_mold": True,
                        "rust_toolchain": "1.88.0",
                        "ready_marker": "FARM_READY",
                    },
                )
                self.assertIn("find \"$gp\" -mmin -2", script)
                self.assertIn("pgrep -x cargo", script)
                self.assertIn("SCCACHE_BASEDIRS", script)
                self.assertIn("fuse-ld=mold", script)
                self.assertIn("FARM_READY", script)

                # 4. Hosted macOS runner deals
                mac = spot_providers.rank_spot_deals(provider="macos_cloud")
                self.assertEqual(mac["status"], "available_preview")
                self.assertGreaterEqual(len(mac["deals"]), 2)
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)
                if old_reg is not None:
                    os.environ["SPOT_HOST_REGISTRY"] = old_reg
                else:
                    os.environ.pop("SPOT_HOST_REGISTRY", None)

    def test_token_caching_and_adc_refresh(self) -> None:
        spot_gcp.reset_gcloud_cache()
        with tempfile.TemporaryDirectory() as tmp:
            adc_file = Path(tmp) / "adc.json"
            adc_file.write_text(
                json.dumps(
                    {
                        "type": "authorized_user",
                        "client_id": "cid",
                        "client_secret": "csec",
                        "refresh_token": "rtok",
                    }
                ),
                encoding="utf-8",
            )

            class _FakeResp:
                def __init__(self, payload: dict) -> None:
                    self._data = json.dumps(payload).encode("utf-8")

                def read(self) -> bytes:
                    return self._data

                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

            def _fake_urlopen(req, timeout=10):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if "169.254.169.254" in url:
                    raise OSError("not on GCE")
                return _FakeResp({"access_token": "adc-token-123", "expires_in": 3600})

            old_adc = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(adc_file)
            try:
                with mock.patch("spot_gcp.urllib.request.urlopen", side_effect=_fake_urlopen) as m_open:
                    tok1 = spot_gcp.get_access_token()
                    tok2 = spot_gcp.get_access_token()
                    self.assertEqual(tok1, "adc-token-123")
                    self.assertEqual(tok2, "adc-token-123")
                    # Metadata probe (1) + single ADC refresh (1); second call hits cache
                    self.assertEqual(m_open.call_count, 2)
            finally:
                spot_gcp.reset_gcloud_cache()
                if old_adc is not None:
                    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = old_adc
                else:
                    os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

    def test_ops_agent_metrics_and_hypervisor_fallback(self) -> None:
        ops_raw = {
            "agent.googleapis.com/cpu/utilization": [
                {
                    "metric": {"labels": {"cpu_state": "idle"}},
                    "points": [{"interval": {"endTime": "2026-11-27T01:00:10Z"}, "value": {"doubleValue": 72.5}}],
                },
                {
                    "metric": {"labels": {"cpu_state": "user"}},
                    "points": [{"interval": {"endTime": "2026-11-27T01:00:10Z"}, "value": {"doubleValue": 27.5}}],
                },
            ],
            "agent.googleapis.com/cpu/load_1m": [
                {"points": [{"interval": {"endTime": "2026-11-27T01:00:10Z"}, "value": {"doubleValue": 1.75}}]}
            ],
            "agent.googleapis.com/interface/traffic": [
                {
                    "metric": {"labels": {"device": "ens4", "direction": "received"}},
                    "points": [{"interval": {"startTime": "2026-11-27T01:00:00Z", "endTime": "2026-11-27T01:00:10Z"}, "value": {"int64Value": str(20 * 1024 * 1024)}}],
                },
                {
                    "metric": {"labels": {"device": "lo", "direction": "received"}},
                    "points": [{"interval": {"startTime": "2026-11-27T01:00:00Z", "endTime": "2026-11-27T01:00:10Z"}, "value": {"int64Value": str(99 * 1024 * 1024)}}],
                },
            ],
            "agent.googleapis.com/disk/read_bytes_count": [
                {
                    "metric": {"labels": {"device": "nvme0n1"}},
                    "points": [{"interval": {"startTime": "2026-11-27T01:00:00Z", "endTime": "2026-11-27T01:00:10Z"}, "value": {"int64Value": str(10 * 1024 * 1024)}}],
                },
                {
                    "metric": {"labels": {"device": "loop0"}},
                    "points": [{"interval": {"startTime": "2026-11-27T01:00:00Z", "endTime": "2026-11-27T01:00:10Z"}, "value": {"int64Value": str(99 * 1024 * 1024)}}],
                },
            ],
            "agent.googleapis.com/disk/operation_count": [
                {
                    "metric": {"labels": {"device": "nvme0n1", "direction": "write"}},
                    "points": [{"interval": {"startTime": "2026-11-27T01:00:00Z", "endTime": "2026-11-27T01:00:10Z"}, "value": {"int64Value": "250"}}],
                }
            ],
        }
        ops_built = spot_gcp._build_instance_metrics(ops_raw)
        self.assertEqual(ops_built["metrics_source"], "ops_agent")
        self.assertEqual(ops_built["resolution_seconds"], 120)
        self.assertEqual(ops_built["cpu_series"][0]["cpu_pct"], 27.5)
        self.assertEqual(ops_built["cpu_breakdown"]["user_pct"], 27.5)
        self.assertEqual(ops_built["current_load_1m"], 1.75)
        self.assertEqual(ops_built["network_series"][0]["rx_mb_s"], 2.0)
        self.assertEqual(ops_built["disk_io_series"][0]["read_mb_s"], 1.0)
        self.assertEqual(ops_built["disk_iops_series"][0]["write_iops"], 25.0)
        self.assertEqual(ops_built["summary"]["net_rx_cur"], 2.0)

        hyp_raw = {
            "compute.googleapis.com/instance/cpu/utilization": [
                {"points": [{"interval": {"endTime": "2026-11-27T01:01:00Z"}, "value": {"doubleValue": 0.42}}]}
            ]
        }
        hyp_built = spot_gcp._build_instance_metrics(hyp_raw)
        self.assertEqual(hyp_built["metrics_source"], "hypervisor")
        self.assertEqual(hyp_built["resolution_seconds"], 60)
        self.assertEqual(hyp_built["cpu_series"][0]["cpu_pct"], 42.0)

    def test_startup_script_10s_ops_agent_and_scope_enforcement(self) -> None:
        default_script = spot_gcp.build_startup_script(install_ops_agent=True)
        self.assertIn("collection_interval: 120s", default_script)
        script = spot_gcp.build_startup_script(install_ops_agent=True, ops_agent_interval_seconds=10)
        self.assertIn("collection_interval: 10s", script)
        self.assertIn("SPOT_OPS_AGENT_ACTIVE", script)
        self.assertIn("SPOT_OPS_AGENT_FAILED", script)
        self.assertNotIn("add-google-cloud-ops-agent-repo.sh --also-install >/dev/null 2>&1 || true", script)

        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                preview = spot_gcp.launch_gcp_spot_instance(
                    name="spot-ops-check",
                    machine_type="e2-small",
                    scopes=["https://www.googleapis.com/auth/devstorage.read_only"],
                    install_ops_agent=True,
                    confirm=False,
                )
                self.assertEqual(preview["instance"]["ops_agent_interval_seconds"], 120)
                self.assertIn("collection_interval: 120s", "\n".join(preview["startup_script_lines"]))
                self.assertIn("https://www.googleapis.com/auth/monitoring.write", preview["command_preview"])
                self.assertIn("https://www.googleapis.com/auth/logging.write", preview["command_preview"])
                with self.assertRaises(ValueError):
                    spot_gcp.install_ops_agent_on_instances(collection_interval_seconds=5)
                with self.assertRaises(ValueError):
                    spot_gcp.install_ops_agent_on_instances(collection_interval_seconds=301)
                with mock.patch("spot_gcp.resolve_gcp_project", return_value="demo-proj"), mock.patch("spot_gcp.list_gcp_instances", return_value={"instances": []}):
                    ok_120 = spot_gcp.install_ops_agent_on_instances()
                    ok_300 = spot_gcp.install_ops_agent_on_instances(collection_interval_seconds=300)
                    self.assertEqual(ok_120["collection_interval_seconds"], 120)
                    self.assertEqual(ok_300["collection_interval_seconds"], 300)
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_install_ops_agent_dry_run_and_rollout(self) -> None:
        fake_live = {
            "project": "demo-proj",
            "count": 3,
            "instances": [
                {
                    "id": "1",
                    "name": "spot-ok",
                    "zone": "us-central1-a",
                    "machine_type": "e2-small",
                    "status": "RUNNING",
                    "managed_by_plugin": True,
                    "arch": "x86_64",
                    "external_ip": "1.2.3.4",
                    "service_account": "sa-ok@demo-proj.iam.gserviceaccount.com",
                    "scopes": ["https://www.googleapis.com/auth/cloud-platform"],
                    "provisioning_model": "SPOT",
                    "licenses": ["https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/licenses/ubuntu-2404-lts"],
                },
                {
                    "id": "2",
                    "name": "spot-warn",
                    "zone": "us-central1-a",
                    "machine_type": "e2-small",
                    "status": "RUNNING",
                    "managed_by_plugin": False,
                    "arch": "x86_64",
                    "external_ip": "1.2.3.5",
                    "service_account": "sa@demo-proj.iam.gserviceaccount.com",
                    "scopes": ["https://www.googleapis.com/auth/devstorage.read_only"],
                    "provisioning_model": "SPOT",
                    "licenses": ["https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/licenses/ubuntu-2404-lts"],
                },
                {
                    "id": "3",
                    "name": "spot-cos",
                    "zone": "us-central1-a",
                    "machine_type": "e2-small",
                    "status": "RUNNING",
                    "managed_by_plugin": False,
                    "arch": "x86_64",
                    "external_ip": "1.2.3.6",
                    "service_account": "sa-ok@demo-proj.iam.gserviceaccount.com",
                    "scopes": ["https://www.googleapis.com/auth/cloud-platform"],
                    "provisioning_model": "SPOT",
                    "licenses": ["https://www.googleapis.com/compute/v1/projects/cos-cloud/global/licenses/cos"],
                },
            ],
            "budget": {},
        }
        iam_roles = (
            True,
            {
                "sa-ok@demo-proj.iam.gserviceaccount.com": {"roles/monitoring.metricWriter", "roles/logging.logWriter"},
                "sa@demo-proj.iam.gserviceaccount.com": {"roles/monitoring.metricWriter"},
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "spot_instance_ed25519").write_text("priv", encoding="utf-8")
            Path(tmp, "spot_instance_ed25519.pub").write_text("ssh-ed25519 AAAA test", encoding="utf-8")
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                with (
                    mock.patch("spot_gcp.resolve_gcp_project", return_value="demo-proj"),
                    mock.patch("spot_gcp.list_gcp_instances", return_value=fake_live),
                    mock.patch("spot_gcp._check_project_iam_for_ops_agent", return_value=iam_roles),
                ):
                    dry = spot_gcp.install_ops_agent_on_instances(targets="all", confirm=False)
                    self.assertEqual(dry["status"], "dry_run")
                    self.assertEqual(dry["ready_count"], 1)
                    self.assertEqual(dry["warning_count"], 1)
                    self.assertEqual(dry["skipped_count"], 1)
                    by_vm = {t["name"]: t for t in dry["targets"]}
                    self.assertIn("roles/logging.logWriter", by_vm["spot-warn"]["missing_iam_roles"])

                    ok_ssh = subprocess.CompletedProcess(args=[], returncode=0, stdout="active\n", stderr="")
                    with mock.patch("spot_gcp._run_cmd", return_value=ok_ssh):
                        run_res = spot_gcp.install_ops_agent_on_instances(targets="all", confirm=True)
                        self.assertEqual(run_res["status"], "completed")
                        self.assertEqual(run_res["installed_count"], 2)
                        self.assertEqual(run_res["skipped_count"], 1)
                        self.assertEqual(run_res["failed_count"], 0)
            finally:
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_ssh_exec_and_identity_fallback(self) -> None:
        fake_live = {
            "project": "demo-proj",
            "count": 1,
            "instances": [
                {
                    "id": "101",
                    "name": "spot-preexisting-1",
                    "zone": "us-central1-a",
                    "machine_type": "n4a-standard-8",
                    "status": "RUNNING",
                    "managed_by_plugin": False,
                    "arch": "arm64",
                    "external_ip": "34.170.0.10",
                }
            ],
            "budget": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "spot_instance_ed25519").write_text("priv1", encoding="utf-8")
            Path(tmp, "spot_instance_ed25519.pub").write_text("ssh-ed25519 AAAA p1", encoding="utf-8")
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                with (
                    mock.patch("spot_gcp.resolve_gcp_project", return_value="demo-proj"),
                    mock.patch("spot_gcp.list_gcp_instances", return_value=fake_live),
                ):
                    dry = spot_gcp.ssh_exec_on_instances(
                        targets=["spot-preexisting-1"],
                        command="docker ps",
                        confirm=False,
                    )
                    self.assertEqual(dry["status"], "dry_run")
                    self.assertEqual(dry["target_count"], 1)
                    self.assertIn("spot_instance_ed25519", dry["candidate_identities"])

                    # Direct SSH fails with 255 -> falls back to gcloud compute ssh (0)
                    def _fake_cmd(argv, timeout=120):
                        if argv[0] == "ssh":
                            return subprocess.CompletedProcess(argv, 255, "", "Permission denied (publickey).")
                        return subprocess.CompletedProcess(argv, 0, "CONTAINER ID\n", "")

                    with mock.patch("spot_gcp._run_cmd", side_effect=_fake_cmd):
                        res = spot_gcp.ssh_exec_on_instances(
                            targets=["spot-preexisting-1"],
                            command="docker ps",
                            confirm=True,
                        )
                        self.assertEqual(res["status"], "completed")
                        self.assertEqual(res["succeeded_count"], 1)
                        self.assertEqual(res["results"][0]["auth_method"], "gcloud_compute_ssh")

                        cfg = spot_gcp.generate_ssh_config(
                            name="spot-preexisting-1",
                            zone="us-central1-a",
                            host_ip="34.170.0.10",
                            verify_ssh=True,
                        )
                        self.assertTrue(cfg["verify"]["ok"])
                        self.assertEqual(cfg["verify"]["auth_method"], "gcloud_compute_ssh")
            finally:
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_amd64_deals_native_sshd_sync_and_live_probe(self) -> None:
        # 1. AMD64 alias normalization works in spot_find_deals
        amd = spot_providers.rank_spot_deals(arch="amd64", min_vcpu=8, region="us-central1", limit=15)
        self.assertGreaterEqual(len(amd["deals"]), 5)
        self.assertTrue(all(d["arch"] == "x86_64" for d in amd["deals"]))

        # 2. render_sshd_dropin validates directives and rejects unsafe lines
        dropin = spot_gcp.render_sshd_dropin({"port": 2222, "custom_lines": "X11Forwarding yes\nClientAliveCountMax 10"})
        self.assertIn("PubkeyAuthentication yes", dropin)
        self.assertIn("Port 2222", dropin)
        self.assertIn("X11Forwarding yes", dropin)
        with self.assertRaises(ValueError):
            spot_gcp.render_sshd_dropin({"custom_lines": "AllowTcpForwarding yes; rm -rf /"})
        with self.assertRaises(ValueError):
            spot_gcp.render_sshd_dropin({"custom_lines": "Include /tmp/bad.conf"})

        # 3. build_sshd_apply_script includes sshd -t rollback guard and startup script includes SPOT_SSHD_CONFIGURED
        apply_sh = spot_gcp.build_sshd_apply_script(dropin, "spotuser", ["ssh-ed25519 AAAAtestkey user@host"])
        self.assertIn("sshd -t", apply_sh)
        self.assertIn("SPOT_SSHD_CONFIGURED", apply_sh)
        self.assertIn("getent passwd", apply_sh)
        startup = spot_gcp.build_startup_script(configure_native_sshd=True, ssh_user="spotuser", ssh_pubkeys=["ssh-ed25519 AAAAtestkey user@host"])
        self.assertIn("SPOT_SSHD_CONFIGURED", startup)

        # 4. Local SSH config sync + Include insertion + configure_sshd_on_instances
        with tempfile.TemporaryDirectory() as tmp:
            old_ssh = os.environ.get("SPOT_SSH_DIR")
            os.environ["SPOT_SSH_DIR"] = tmp
            try:
                Path(tmp, "id_ed25519.pub").write_text("ssh-ed25519 AAAALocalUserKey local\n", encoding="utf-8")
                synced = spot_gcp.sync_all_ssh_configs(
                    demo_instances=[
                        {"name": "spot-amd-1", "zone": "us-central1-a", "external_ip": "34.1.2.3", "status": "RUNNING"},
                    ]
                )
                self.assertEqual(synced["synced_count"], 1)
                self.assertTrue(synced["include_ensured"])
                self.assertIn("Include config.d/*.conf", Path(tmp, "config").read_text(encoding="utf-8"))
                self.assertIn("Host spot-spot-amd-1", Path(tmp, "config.d", "spot-instance.conf").read_text(encoding="utf-8"))
                self.assertIsNotNone(synced["hosts"][0]["direct_ssh_command"])

                fake_live = {
                    "project": "demo-proj",
                    "count": 1,
                    "instances": [
                        {
                            "id": "201",
                            "name": "spot-amd-1",
                            "zone": "us-central1-a",
                            "machine_type": "c4d-highcpu-8",
                            "status": "RUNNING",
                            "managed_by_plugin": True,
                            "arch": "x86_64",
                            "external_ip": "34.1.2.3",
                            "provisioning_model": "SPOT",
                            "licenses": ["https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/licenses/ubuntu-2404-lts"],
                        }
                    ],
                }
                with (
                    mock.patch("spot_gcp.resolve_gcp_project", return_value="demo-proj"),
                    mock.patch("spot_gcp.list_gcp_instances", return_value=fake_live),
                ):
                    dry_sshd = spot_gcp.configure_sshd_on_instances(targets=["spot-amd-1"], confirm=False)
                    self.assertEqual(dry_sshd["status"], "dry_run")
                    self.assertGreaterEqual(dry_sshd["public_key_count"], 1)
                    with mock.patch("spot_gcp._run_remote_ssh_command", return_value={"ok": True, "returncode": 0, "auth_method": "direct_ssh:spot_instance_ed25519", "stdout": "SPOT_SSHD_CONFIGURED\n", "stderr": ""}):
                        res_sshd = spot_gcp.configure_sshd_on_instances(targets=["spot-amd-1"], confirm=True)
                        self.assertEqual(res_sshd["status"], "completed")
                        self.assertEqual(res_sshd["configured_count"], 1)

                # 5. Live probe demo mode via RPC
                resps = _rpc_session([
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "spot_ops_telemetry", "arguments": {"instance_name": "all", "live_probe": True}}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "spot_find_deals", "arguments": {"arch": "amd64", "min_vcpu": 8}}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "spot_configure_sshd", "arguments": {"targets": "all", "confirm": False}}},
                ])
                by_id = {r["id"]: r["result"]["structuredContent"] for r in resps}
                self.assertEqual(by_id[1]["mode"], "live_probe")
                self.assertGreaterEqual(by_id[1]["ok_count"], 2)
                self.assertTrue(all(d["arch"] == "x86_64" for d in by_id[2]["deals"]))
                self.assertEqual(by_id[3]["status"], "dry_run")
            finally:
                if old_ssh is not None:
                    os.environ["SPOT_SSH_DIR"] = old_ssh
                else:
                    os.environ.pop("SPOT_SSH_DIR", None)

    def test_regional_quota_preemptible_zero_and_sorting(self) -> None:
        deals = [
            {"region": "us-central1", "series": "n2d", "machine_type": "n2d-highcpu-64", "vcpu": 64, "disk_gb": 20, "disk_type": "pd-balanced", "quota_metric": "N2D_CPUS"},
            {"region": "us-central1", "series": "n2d", "machine_type": "n2d-highcpu-16", "vcpu": 16, "disk_gb": 20, "disk_type": "pd-balanced", "quota_metric": "N2D_CPUS"},
            {"region": "us-central1", "series": "c4d", "machine_type": "c4d-highcpu-32", "vcpu": 32, "disk_gb": 20, "disk_type": "hyperdisk-balanced", "quota_metric": "C4D_CPUS"},
        ]
        # 1. PREEMPTIBLE_CPUS limit=0.0 must NOT block Spot deals; N2D_CPUS=16 allows n2d-16 and blocks n2d-64; missing C4D_CPUS falls back to CPUS=200.
        q_zero_preempt = {
            "us-central1": {
                "CPUS": {"limit": 200.0, "usage": 0.0, "available": 200.0},
                "N2D_CPUS": {"limit": 16.0, "usage": 0.0, "available": 16.0},
                "PREEMPTIBLE_CPUS": {"limit": 0.0, "usage": 0.0, "available": 0.0},
                "DISKS_TOTAL_GB": {"limit": 4096.0, "usage": 0.0, "available": 4096.0},
            }
        }
        with mock.patch("spot_gcp._fetch_regional_quota_details", return_value=q_zero_preempt):
            filtered = spot_gcp.annotate_or_filter_deals_by_quota(deals, project="demo", filter_exceeded=True)
            self.assertEqual([d["machine_type"] for d in filtered], ["n2d-highcpu-16", "c4d-highcpu-32"])
            all_sorted = spot_gcp.annotate_or_filter_deals_by_quota(deals, project="demo", filter_exceeded=False)
            self.assertEqual([d["machine_type"] for d in all_sorted], ["n2d-highcpu-16", "c4d-highcpu-32", "n2d-highcpu-64"])
            self.assertTrue(all_sorted[0]["quota_fits"])
            self.assertFalse(all_sorted[2]["quota_fits"])

        # 2. Explicit positive PREEMPTIBLE_CPUS limit=8.0 fully used (available=0.0) DOES block Spot deals
        q_exhausted_preempt = {
            "us-central1": {
                "CPUS": {"limit": 200.0, "usage": 0.0, "available": 200.0},
                "N2D_CPUS": {"limit": 64.0, "usage": 0.0, "available": 64.0},
                "PREEMPTIBLE_CPUS": {"limit": 8.0, "usage": 8.0, "available": 0.0},
            }
        }
        with mock.patch("spot_gcp._fetch_regional_quota_details", return_value=q_exhausted_preempt):
            blocked = spot_gcp.annotate_or_filter_deals_by_quota(deals, project="demo", filter_exceeded=True)
            self.assertEqual(blocked, [])

    def test_sccache_nvme_and_farm_sshd_limits(self) -> None:
        # 1. Default launch (sccache_nvme=False) keeps standard shape without NVMe disk/mount,
        #    while STILL configuring farm sshd defaults + ulimits before ~/.farm-ready on both x86_64 and arm64.
        for arch_case, mt in (("x86_64", "c4d-standard-32"), ("arm64", "c4a-standard-16")):
            dry_def = spot_gcp.launch_gcp_spot_instance(
                name=f"spot-def-{arch_case[:3]}",
                machine_type=mt,
                region="us-central1",
                confirm=False,
            )
            self.assertFalse(dry_def["instance"]["sccache_nvme"])
            self.assertIsNone(dry_def["instance"]["sccache_dir"])
            self.assertEqual(dry_def["instance"]["machine_type"], mt)
            self.assertNotIn("--local-ssd", dry_def["command_preview"])
            self.assertNotIn("--create-disk", dry_def["command_preview"])

            script_def = "\n".join(dry_def["startup_script_lines"])
            self.assertNotIn("mkfs.ext4", script_def)
            self.assertNotIn("SCCACHE_MOUNT=", script_def)
            for directive in (
                "MaxStartups 200:30:400",
                "MaxSessions 200",
                "ClientAliveInterval 30",
                "ClientAliveCountMax 10",
                "TCPKeepAlive yes",
                "UseDNS no",
                "PasswordAuthentication no",
                "KbdInteractiveAuthentication no",
                "PermitRootLogin no",
            ):
                self.assertIn(directive, script_def)
            self.assertIn("/etc/security/limits.d/90-spot-build-user.conf", script_def)
            self.assertIn("soft nofile 65536", script_def)
            self.assertIn("hard nproc 65536", script_def)
            # sshd -t + reload must appear before ~/.farm-ready is written
            self.assertLess(script_def.index("sshd -t"), script_def.index('> "$BUILD_HOME/.farm-ready"'))
            # Stale .farm-ready is cleared before sshd / ready gate
            self.assertLess(script_def.index('rm -f "$BUILD_HOME/.farm-ready"'), script_def.index("sshd -t"))

        # 2. x86_64 & arm64 -lssd upgrades (c4d/c3d/c4a standard -> -lssd, NO --local-ssd, NO --create-disk)
        for req_mt, exp_mt, exp_arch in (
            ("c4d-standard-32", "c4d-standard-32-lssd", "x86_64"),
            ("c3d-standard-16", "c3d-standard-16-lssd", "x86_64"),
            ("c4a-standard-16", "c4a-standard-16-lssd", "arm64"),
        ):
            dry = spot_gcp.launch_gcp_spot_instance(
                name=f"spot-{req_mt[:12]}",
                machine_type=req_mt,
                region="us-central1",
                sccache_nvme=True,
                confirm=False,
            )
            inst = dry["instance"]
            self.assertTrue(inst["sccache_nvme"])
            self.assertEqual(inst["sccache_dir"], "/mnt/sccache")
            self.assertEqual(inst["arch"], exp_arch)
            self.assertEqual(inst["machine_type"], exp_mt)
            self.assertEqual(inst["sccache_nvme_plan"]["mode"], "lssd_shape")
            self.assertIn(f"--machine-type={exp_mt}", dry["command_preview"])
            self.assertIn("spot-sccache-nvme=true", dry["command_preview"])
            self.assertNotIn("--local-ssd", dry["command_preview"])
            self.assertNotIn("--create-disk", dry["command_preview"])

            script = "\n".join(dry["startup_script_lines"])
            self.assertIn("mkfs.ext4", script)
            self.assertIn("noatime", script)
            self.assertIn("SCCACHE_MOUNT=\"/mnt/sccache\"", script)
            self.assertIn("getent passwd", script)
            self.assertIn("SCCACHE_CACHE_SIZE", script)
            self.assertIn("/etc/environment", script)
            self.assertIn("/etc/profile.d/spot-build-farm.sh", script)
            self.assertIn(".bashrc", script)
            self.assertIn(".profile", script)
            self.assertIn("AllowAgentForwarding no", script)
            self.assertIn("GatewayPorts no", script)
            self.assertIn('if [ "${provision_ok:-1}" = "1" ] && [ "${smoke_ok:-1}" = "1" ] && [ "$sccache_nvme_ok" = "1" ] && mountpoint -q "$SCCACHE_MOUNT"; then', script)
            self.assertLess(script.index("sshd -t"), script.index("if [ \"$sccache_nvme_ok\" = \"1\" ]"))

        # 3. x86_64 --local-ssd flag shapes (n2d, c2d) and auto-deleted scratch fallback shapes (n4a, t2a, c4d-highcpu)
        dry_n2d = spot_gcp.launch_gcp_spot_instance(name="spot-n2d", machine_type="n2d-standard-16", sccache_nvme=True, confirm=False)
        self.assertEqual(dry_n2d["instance"]["sccache_nvme_plan"]["mode"], "local_ssd_flag")
        self.assertIn("--local-ssd=interface=NVME", dry_n2d["command_preview"])

        for fb_mt, fb_disk in (
            ("n4a-standard-8", "hyperdisk-balanced"),
            ("t2a-standard-8", "pd-ssd"),
            ("c4d-highcpu-32", "hyperdisk-balanced"),
        ):
            dry_fb = spot_gcp.launch_gcp_spot_instance(
                name=f"spot-fb-{fb_mt[:6]}",
                machine_type=fb_mt,
                sccache_nvme=True,
                sccache_nvme_size_gb=120,
                confirm=False,
            )
            self.assertEqual(dry_fb["instance"]["sccache_nvme_plan"]["mode"], "scratch_disk")
            self.assertEqual(dry_fb["instance"]["machine_type"], fb_mt)
            self.assertIn(f"size=120GB,type={fb_disk},mode=rw,auto-delete=yes,device-name=sccache-scratch", dry_fb["command_preview"])

        # 4. GCS L2 multilevel chain via build_farm_config + devstorage.read_write scope + xfs option
        dry_gcs = spot_gcp.launch_gcp_spot_instance(
            name="spot-gcs-l2",
            machine_type="c4d-standard-32",
            build_farm_config={
                "sccache_nvme": True,
                "sccache_dir": "/mnt/nvme-cache",
                "sccache_nvme_fs": "xfs",
                "sccache_gcs_bucket": "example-sccache-bucket",
                "tmpfs_build_dir": "/mnt/build",
                "use_mold": True,
            },
            confirm=False,
        )
        self.assertTrue(dry_gcs["instance"]["sccache_nvme"])
        self.assertEqual(dry_gcs["instance"]["sccache_dir"], "/mnt/nvme-cache")
        self.assertIn("https://www.googleapis.com/auth/devstorage.read_write", dry_gcs["command_preview"])
        gcs_script = "\n".join(dry_gcs["startup_script_lines"])
        self.assertIn("xfsprogs", gcs_script)
        self.assertIn("mkfs.xfs", gcs_script)
        self.assertIn('export SCCACHE_GCS_BUCKET="example-sccache-bucket"', gcs_script)
        self.assertIn('export SCCACHE_MULTILEVEL_CHAIN="disk,gcs"', gcs_script)
        self.assertIn('export SCCACHE_MULTILEVEL_WRITE_ERROR_POLICY="l0"', gcs_script)

        # 5. hosts.json recording, sync preservation, queue scaling, and instance_requirements prefer_local_ssd
        with tempfile.TemporaryDirectory() as tmp:
            reg_file = str(Path(tmp) / "hosts.json")
            spot_gcp.update_host_registry_entry(
                "spot-c4d-nvme",
                ready=False,
                pinned=False,
                sccache_nvme=True,
                sccache_dir="/mnt/sccache",
                sccache_disk_mode="lssd_shape",
                entry_data={
                    "name": "spot-c4d-nvme",
                    "arch": "x86_64",
                    "shape": "c4d-standard-32-lssd",
                    "zone": "us-central1-a",
                    "external_ip": "34.10.10.10",
                    "ssh_alias": "spot-spot-c4d-nvme",
                    "ready": False,
                    "pinned": False,
                    "sccache_nvme": True,
                    "sccache_dir": "/mnt/sccache",
                    "sccache_disk_mode": "lssd_shape",
                    "tags": ["spot-managed", "sccache-nvme"],
                },
                registry_path=reg_file,
            )
            synced = spot_gcp.sync_host_registry(
                demo_instances=[
                    {"name": "spot-c4d-nvme", "arch": "x86_64", "machine_type": "c4d-standard-32-lssd", "zone": "us-central1-a", "external_ip": "34.10.10.10", "status": "RUNNING", "managed_by_plugin": True},
                    {"name": "spot-c4a-nvme", "arch": "arm64", "machine_type": "c4a-standard-16-lssd", "zone": "us-central1-a", "external_ip": "34.10.10.11", "status": "RUNNING", "managed_by_plugin": True, "sccache_nvme": True, "sccache_dir": "/mnt/sccache", "sccache_disk_mode": "lssd_shape"},
                ],
                registry_path=reg_file,
            )
            by_name = {h["name"]: h for h in synced["hosts"]}
            self.assertTrue(by_name["spot-c4d-nvme"]["sccache_nvme"])
            self.assertEqual(by_name["spot-c4d-nvme"]["sccache_dir"], "/mnt/sccache")
            self.assertIn("sccache-nvme", by_name["spot-c4d-nvme"]["tags"])
            self.assertTrue(by_name["spot-c4a-nvme"]["sccache_nvme"])
            self.assertEqual(by_name["spot-c4a-nvme"]["arch"], "arm64")

            q_up = spot_gcp.evaluate_queue_scaling(
                queued_jobs=2,
                arch="arm64",
                max_hosts=4,
                sccache_nvme=True,
                registry_path=reg_file,
                demo_mode=True,
            )
            self.assertEqual(q_up["decision"], "scale_up")
            self.assertTrue(q_up["action_preview"]["instance"]["sccache_nvme"])
            self.assertEqual(q_up["action_preview"]["instance"]["machine_type"], "c4a-standard-8-lssd")

        dry_req = spot_gcp.launch_gcp_spot_instance(
            name="spot-req-lssd",
            instance_requirements={"arch": "x86_64", "min_vcpu": 16, "min_ram_gb": 32, "region": "us-central1"},
            sccache_nvme=True,
            confirm=False,
        )
        self.assertTrue(dry_req["instance"]["sccache_nvme"])
        self.assertIn(dry_req["instance"]["sccache_nvme_plan"]["mode"], {"lssd_shape", "local_ssd_flag"})

        # 6. Invalid sccache_dir paths are rejected
        for bad_dir in ("/etc", "relative/dir", "/mnt/../etc", "/"):
            with self.assertRaises(ValueError):
                spot_gcp.launch_gcp_spot_instance(
                    name="spot-bad-dir",
                    machine_type="c4d-standard-32",
                    sccache_nvme=True,
                    sccache_dir=bad_dir,
                    confirm=False,
                )

    def test_v090_build_farm_toolchain_ssh_aliases_zones_and_farm_pair(self) -> None:
        # 1. Toolchain provisioning, RUSTC_WRAPPER guard, .cargo/config.toml mold, RAM tmpfs, smoke test, and floor exemption
        script = spot_gcp.build_startup_script(
            package_bundles=["rust-farm"],
            max_runtime_minutes=0,
            idle_shutdown_minutes=30,
            floor=True,
            sccache_nvme=True,
            provision_script="echo custom_setup_ok",
            build_farm_config={
                "rust_toolchain": "1.94.1",
                "extra_toolchains": ["nightly"],
                "rust_components": ["rustfmt", "clippy"],
                "rust_targets": ["x86_64-unknown-linux-gnu"],
                "cargo_tools": ["sccache", "cargo-nextest"],
                "use_mold": True,
                "tmpfs_build_dir": "/mnt/build",
                "install_rar": True,
                "docker_images": ["alpine:3.20"],
                "sccache_gcs_bucket": "example-farm-bucket",
            },
        )
        self.assertNotIn("spot-idle-watchdog.sh", script)
        self.assertNotIn("shutdown -h +", script)
        self.assertIn('export RUSTC_WRAPPER=""', script)
        self.assertIn('if command -v sccache >/dev/null 2>&1; then export RUSTC_WRAPPER="$(command -v sccache)"; fi', script)
        self.assertLess(script.index("cargo +1.94.1 install -q --locked sccache"), script.index("if command -v sccache >/dev/null 2>&1; then export RUSTC_WRAPPER="))
        self.assertIn(".cargo/config.toml", script)
        self.assertIn("fuse-ld=mold", script)
        self.assertIn('RUSTFLAGS)=' , script)
        self.assertNotIn('export RUSTFLAGS=', script)
        self.assertIn("MemTotal", script)
        self.assertIn('if [ "$TMPFS_GB" -lt 4 ]; then TMPFS_GB=4; fi', script)
        self.assertIn("rustc +1.94.1 --version", script)
        self.assertIn("sccache --show-stats", script)
        self.assertIn("bash /usr/local/sbin/spot-provision.sh", script)
        self.assertIn("FLOOR_HOST=true", script)
        self.assertIn("Architectures: arm64", script)
        self.assertIn("docker pull -q", script)

        # Explicit tmpfs_size_gb overrides MemTotal sizing
        script_exp = spot_gcp.build_startup_script(
            build_farm_config={"tmpfs_build_dir": "/mnt/build", "tmpfs_size_gb": 24, "use_mold": False},
        )
        self.assertIn("size=24G,mode=1777", script_exp)
        self.assertNotIn("MemTotal", script_exp)
        self.assertNotIn("fuse-ld=mold", script_exp)

        # 2. Dual SSH aliases, pruning, and known_hosts sanitization
        with tempfile.TemporaryDirectory() as tmp:
            ssh_dir = Path(tmp) / "ssh"
            ssh_dir.mkdir(mode=0o700)
            key = ssh_dir / "id_ed25519"
            key.write_text("PRIVATE\n", encoding="utf-8")
            (ssh_dir / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest user@host\n", encoding="utf-8")
            (ssh_dir / "known_hosts").write_text(
                "34.10.20.30 ssh-ed25519 AAAAC3stale\n34.10.20.99 ssh-ed25519 AAAAC3keep\n",
                encoding="utf-8",
            )
            (ssh_dir / "google_compute_known_hosts").write_text(
                "ssh-ed25519 AAAAC3malformed_hostless_key comment\nspot-x86-1 ssh-ed25519 AAAAC3valid\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"SPOT_SSH_DIR": str(ssh_dir), "SPOT_DATA_DIR": str(Path(tmp) / "data")}):
                cfg = spot_gcp.generate_ssh_config(
                    name="spot-x86-1",
                    zone="us-east1-b",
                    host_ip="34.10.20.40",
                    identity_file=str(key),
                    write_config=True,
                )
                self.assertEqual(cfg["aliases"], ["spot-spot-x86-1", "spot-x86-1"])
                conf_text = (ssh_dir / "config.d" / "spot-instance.conf").read_text(encoding="utf-8")
                self.assertIn("Host spot-spot-x86-1 spot-x86-1\n", conf_text)
                kh_clean = spot_gcp.cleanup_ssh_known_hosts(hostnames=["spot-x86-1"], ips=["34.10.20.30"])
                self.assertIn(str(ssh_dir / "google_compute_known_hosts"), kh_clean["files"])
                self.assertNotIn("34.10.20.30", (ssh_dir / "known_hosts").read_text(encoding="utf-8"))
                self.assertIn("34.10.20.99", (ssh_dir / "known_hosts").read_text(encoding="utf-8"))
                self.assertIn("# [spot-instance sanitized] ssh-ed25519", (ssh_dir / "google_compute_known_hosts").read_text(encoding="utf-8"))
                spot_gcp._prune_ssh_config_aliases(["spot-x86-1"])
                self.assertEqual((ssh_dir / "config.d" / "spot-instance.conf").read_text(encoding="utf-8"), "")

        # 3. Zone selection for -lssd in us-east1 picks real zone (us-east1-b, never us-east1-a)
        with mock.patch.object(spot_gcp, "has_live_gcloud", return_value=(False, "")):
            dry_east = spot_gcp.launch_gcp_spot_instance(
                name="spot-x86-1",
                machine_type="c4d-standard-32",
                region="us-east1",
                sccache_nvme=True,
                confirm=False,
            )
            self.assertEqual(dry_east["instance"]["machine_type"], "c4d-standard-32-lssd")
            self.assertEqual(dry_east["instance"]["zone"], "us-east1-b")
            self.assertNotIn("us-east1-a", dry_east["command_preview"])
            self.assertIsNone(dry_east["instance"]["max_runtime_minutes"])
            self.assertEqual(dry_east["instance"]["idle_shutdown_minutes"], 30)

        # 4. sync_host_registry readiness/ISA/rustc SSH probe + ip field + terminated host pruning
        with tempfile.TemporaryDirectory() as tmp:
            reg_file = str(Path(tmp) / "hosts.json")
            spot_gcp.update_host_registry_entry(
                "spot-stale-vm",
                ready=True,
                entry_data={"name": "spot-stale-vm", "arch": "x86_64", "shape": "c4d-standard-8", "zone": "us-central1-a", "ip": "1.1.1.1"},
                registry_path=reg_file,
            )
            probe_calls: list[dict[str, Any]] = []

            def fake_remote_ssh(**kwargs: Any) -> dict[str, Any]:
                probe_calls.append(kwargs)
                return {
                    "ok": True,
                    "stdout": "__READY__=1\nRUST_TOOLCHAIN=1.94.1\nSCCACHE_DIR=/mnt/sccache\n__RUSTC__=rustc 1.94.1\n__CPUFLAGS__=fpu vme avx2 avx512f avx512_vnni gfni\n",
                }

            fake_live = {
                "project": "demo-proj",
                "count": 1,
                "instances": [
                    {
                        "name": "spot-x86-1",
                        "arch": "x86_64",
                        "machine_type": "c4d-standard-32-lssd",
                        "zone": "us-east1-b",
                        "region": "us-east1",
                        "external_ip": "34.10.20.40",
                        "ip": "34.10.20.40",
                        "status": "RUNNING",
                        "managed_by_plugin": True,
                        "floor": True,
                        "pinned": True,
                        "sccache_nvme": True,
                        "sccache_dir": "/mnt/sccache",
                        "sccache_disk_mode": "lssd_shape",
                        "ssh_alias": "spot-spot-x86-1",
                        "ssh_aliases": ["spot-spot-x86-1", "spot-x86-1"],
                    }
                ],
            }
            with mock.patch.dict(os.environ, {"SPOT_DATA_DIR": str(Path(tmp) / "data")}):
                with mock.patch.object(spot_gcp, "resolve_gcp_project", return_value="demo-proj"), \
                     mock.patch.object(spot_gcp, "list_gcp_instances", return_value=fake_live), \
                     mock.patch.object(spot_gcp, "_run_remote_ssh_command", side_effect=fake_remote_ssh):
                    synced = spot_gcp.sync_host_registry(project="demo-proj", registry_path=reg_file)

            self.assertEqual(len(probe_calls), 1)
            self.assertEqual(probe_calls[0]["vm_name"], "spot-x86-1")
            self.assertEqual(probe_calls[0]["vm_zone"], "us-east1-b")
            self.assertEqual(probe_calls[0]["external_ip"], "34.10.20.40")
            self.assertEqual(len(synced["hosts"]), 1)
            h = synced["hosts"][0]
            self.assertEqual(h["name"], "spot-x86-1")
            self.assertEqual(h["ip"], "34.10.20.40")
            self.assertTrue(h["ready"])
            self.assertTrue(h["floor"])
            self.assertTrue(h["pinned"])
            self.assertEqual(h["rust_toolchain"], "1.94.1")
            self.assertIn("avx512", h["isa_features"])
            self.assertIn("gfni", h["isa_features"])

        # 5. spot_launch_farm_pair preview
        pair = spot_gcp.launch_farm_pair(
            arm_config={"name": "spot-arm-1"},
            x86_config={"name": "spot-x86-1", "region": "us-east1"},
            region="us-central1",
            floor=True,
            confirm=False,
        )
        self.assertEqual(pair["status"], "preview")
        self.assertGreater(pair["estimated_combined_hourly_usd"], 0.0)
        self.assertEqual(pair["arm64"]["instance"]["arch"], "arm64")
        self.assertEqual(pair["x86_64"]["instance"]["arch"], "x86_64")
        self.assertEqual(pair["x86_64"]["instance"]["zone"], "us-east1-b")
        self.assertTrue(pair["arm64"]["instance"]["floor"])
        self.assertTrue(pair["x86_64"]["instance"]["floor"])
        self.assertIsNone(pair["arm64"]["instance"]["rust_toolchain"])

    def test_oauth_gcloud_tokeninfo_ttl_and_non_gce_memoization(self) -> None:
        spot_gcp.reset_gcloud_cache()
        fake_now = [1_000_000.0]
        metadata_calls = [0]
        gcloud_calls = [0]

        class _FakeResp:
            def __init__(self, payload: dict) -> None:
                self._data = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def _fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "169.254.169.254" in url:
                metadata_calls[0] += 1
                raise OSError("not on GCE")
            if "tokeninfo" in url:
                return _FakeResp({"expires_in": "120"})
            raise AssertionError(f"Unexpected URL: {url}")

        def _fake_run_cmd(argv, timeout=15):
            if argv[:3] == ["gcloud", "auth", "print-access-token"]:
                gcloud_calls[0] += 1
                return subprocess.CompletedProcess(argv, 0, f"tok-{gcloud_calls[0]}\n", "")
            raise AssertionError(f"Unexpected cmd: {argv}")

        with tempfile.TemporaryDirectory() as tmp:
            missing_adc = Path(tmp) / "missing_adc.json"
            with (
                mock.patch("spot_gcp._adc_credentials_path", return_value=missing_adc),
                mock.patch("spot_gcp.shutil.which", return_value="/usr/bin/gcloud"),
                mock.patch("spot_gcp._run_cmd", side_effect=_fake_run_cmd),
                mock.patch("spot_gcp.urllib.request.urlopen", side_effect=_fake_urlopen),
                mock.patch("spot_gcp.time.time", side_effect=lambda: fake_now[0]),
            ):
                try:
                    t1 = spot_gcp.get_access_token()
                    self.assertEqual(t1, "tok-1")
                    self.assertEqual(metadata_calls[0], 1)
                    # Within short 120s TTL (margin = 20s -> valid until 1_000_100)
                    fake_now[0] = 1_000_080.0
                    self.assertEqual(spot_gcp.get_access_token(), "tok-1")
                    self.assertEqual(gcloud_calls[0], 1)
                    # Past expiry margin -> must refresh (NOT cached for 3000s!) and metadata is NOT re-probed
                    fake_now[0] = 1_000_105.0
                    t2 = spot_gcp.get_access_token()
                    self.assertEqual(t2, "tok-2")
                    self.assertEqual(gcloud_calls[0], 2)
                    self.assertEqual(metadata_calls[0], 1)
                finally:
                    spot_gcp.reset_gcloud_cache()

        # Fallback when tokeninfo fails -> conservative 180s TTL (not 3000s)
        fake_now[0] = 2_000_000.0
        gcloud_calls[0] = 0

        def _fake_urlopen_fail(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "169.254.169.254" in url:
                raise OSError("not on GCE")
            raise TimeoutError("tokeninfo unreachable")

        with tempfile.TemporaryDirectory() as tmp:
            missing_adc = Path(tmp) / "missing_adc.json"
            with (
                mock.patch("spot_gcp._adc_credentials_path", return_value=missing_adc),
                mock.patch("spot_gcp.shutil.which", return_value="/usr/bin/gcloud"),
                mock.patch("spot_gcp._run_cmd", side_effect=_fake_run_cmd),
                mock.patch("spot_gcp.urllib.request.urlopen", side_effect=_fake_urlopen_fail),
                mock.patch("spot_gcp.time.time", side_effect=lambda: fake_now[0]),
            ):
                try:
                    self.assertEqual(spot_gcp.get_access_token(), "tok-1")
                    fake_now[0] = 2_000_160.0  # past 180 - 30 = 150s margin
                    self.assertEqual(spot_gcp.get_access_token(), "tok-2")
                    self.assertEqual(gcloud_calls[0], 2)
                finally:
                    spot_gcp.reset_gcloud_cache()

    def test_https_401_explicit_token_refresh_reconnect_budget_and_coalescing(self) -> None:
        import http.client as http_client
        from concurrent.futures import ThreadPoolExecutor

        spot_gcp.reset_gcloud_cache()

        class _FakeResp:
            def __init__(self, status: int, body: dict) -> None:
                self.status = status
                self._raw = json.dumps(body).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

        # 1. Explicit token= receives HTTPException on attempt 0 + 401 on attempt 1 -> refreshes & succeeds!
        seen_auth_headers: list[str] = []
        state_seq = ["exc", "401", "200"]

        class _FakeConn:
            timeout = 15

            def request(self, _method, _path, body=None, headers=None):
                seen_auth_headers.append((headers or {}).get("Authorization", ""))

            def getresponse(self):
                step = state_seq.pop(0)
                if step == "exc":
                    raise http_client.RemoteDisconnected("stale keepalive")
                if step == "401":
                    return _FakeResp(401, {"error": "invalid_token"})
                return _FakeResp(200, {"ok": True})

            def close(self):
                pass

        refresh_calls: list[tuple[bool, str | None]] = []

        def _fake_get_token(force_refresh: bool = False, *, if_matches: str | None = None) -> str:
            refresh_calls.append((force_refresh, if_matches))
            return "fresh-tok"

        with (
            mock.patch("spot_gcp._get_https_conn", side_effect=lambda *_a, **_kw: _FakeConn()),
            mock.patch("spot_gcp._drop_https_conn"),
            mock.patch("spot_gcp.get_access_token", side_effect=_fake_get_token),
        ):
            out = spot_gcp._https_json_request("monitoring.googleapis.com", "/v3/test", token="stale-tok")
            self.assertEqual(out, {"ok": True})
            self.assertEqual(seen_auth_headers, ["Bearer stale-tok", "Bearer stale-tok", "Bearer fresh-tok"])
            self.assertEqual(refresh_calls, [(True, "stale-tok")])

        # 2. Thread coalescing on concurrent force_refresh(if_matches=stale-tok)
        spot_gcp.reset_gcloud_cache()
        spot_gcp._TOKEN_CACHE = ("stale-tok", 9_999_999_999.0)
        spot_gcp._METADATA_UNAVAILABLE = True
        gcloud_spawns = [0]

        class _FakeTokenInfoResp:
            def read(self) -> bytes:
                return json.dumps({"expires_in": 3600}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def _slow_gcloud(argv, timeout=15):
            import time as _t
            gcloud_spawns[0] += 1
            _t.sleep(0.05)
            return subprocess.CompletedProcess(argv, 0, "coalesced-tok\n", "")

        with tempfile.TemporaryDirectory() as tmp:
            missing_adc = Path(tmp) / "missing_adc.json"
            with (
                mock.patch("spot_gcp._adc_credentials_path", return_value=missing_adc),
                mock.patch("spot_gcp.shutil.which", return_value="/usr/bin/gcloud"),
                mock.patch("spot_gcp._run_cmd", side_effect=_slow_gcloud),
                mock.patch("spot_gcp.urllib.request.urlopen", return_value=_FakeTokenInfoResp()),
            ):
                try:
                    with ThreadPoolExecutor(max_workers=8) as pool:
                        toks = list(pool.map(lambda _: spot_gcp.get_access_token(force_refresh=True, if_matches="stale-tok"), range(8)))
                    self.assertEqual(toks, ["coalesced-tok"] * 8)
                    self.assertEqual(gcloud_spawns[0], 1)
                finally:
                    spot_gcp.reset_gcloud_cache()

    def test_monitoring_pagination_error_surfacing_and_mcp_dispatch(self) -> None:
        import http.client as http_client

        requested_paths: list[str] = []

        def _fake_https(host, path, **_kw):
            requested_paths.append(path)
            if "pageToken=p2" in path:
                return {"timeSeries": [{"id": "s2"}], "nextPageToken": "p3"}
            if "pageToken=p3" in path:
                return {"timeSeries": [{"id": "s3"}]}
            return {"timeSeries": [{"id": "s1"}], "nextPageToken": "p2"}

        with mock.patch("spot_gcp._https_json_request", side_effect=_fake_https):
            series = spot_gcp._fetch_monitoring_series(
                "example-proj",
                "tok",
                "agent.googleapis.com/cpu/utilization",
                "2026-11-29T07:00:00Z",
                "2026-11-29T07:30:00Z",
                extra_filter='NOT metric.labels.device = starts_with("/dev/loop")',
                alignment_period="10s",
                per_series_aligner="ALIGN_RATE",
            )
            self.assertEqual([s["id"] for s in series], ["s1", "s2", "s3"])
            self.assertEqual(len(requested_paths), 3)
            self.assertIn("pageSize=10000", requested_paths[0])
            self.assertIn("ALIGN_RATE", requested_paths[0])

        # Propagates HTTP error rather than swallowing
        with mock.patch("spot_gcp._https_json_request", side_effect=RuntimeError("HTTPS GET failed (403): Permission denied")):
            with self.assertRaises(RuntimeError):
                spot_gcp._fetch_monitoring_series("example-proj", "tok", "agent.googleapis.com/cpu/utilization", "2026-11-29T07:00:00Z", "2026-11-29T07:30:00Z")

        # query_fleet_ops_telemetry surfaces token/API errors + updated_at cleanly
        fake_live = {
            "project": "example-proj",
            "count": 1,
            "instances": [
                {
                    "id": "100",
                    "name": "vm-arm-1",
                    "zone": "us-central1-a",
                    "machine_type": "c4a-standard-8",
                    "arch": "arm64",
                    "status": "RUNNING",
                }
            ],
        }
        with (
            mock.patch("spot_gcp.resolve_gcp_project", return_value="example-proj"),
            mock.patch("spot_gcp.list_gcp_instances", return_value=fake_live),
            mock.patch("spot_gcp.get_access_token", side_effect=RuntimeError("token expired")),
        ):
            fleet_err = spot_gcp.query_fleet_ops_telemetry(project="example-proj", window_minutes=30)
            self.assertIn("updated_at", fleet_err)
            self.assertTrue(fleet_err["errors"])
            self.assertIn("token expired", fleet_err["error"])

        # _dashboard_snapshot sets health.status='error' on live_error and _dispatch catches HTTPException/OSError
        with mock.patch("spot_mcp_server.list_gcp_instances", side_effect=RuntimeError("compute API down")):
            snap = spot_mcp_server._dashboard_snapshot({"demo_mode": False, "gcp_project": "example-proj"})
            self.assertEqual(snap["connection_mode"], "live_error")
            self.assertEqual(snap["health"]["status"], "error")
            self.assertIn("compute API down", snap["telemetry"]["error"])

        sent: list[dict] = []
        with (
            mock.patch("spot_mcp_server._handle_tool_call", side_effect=http_client.RemoteDisconnected("socket closed")),
            mock.patch("spot_mcp_server._send", side_effect=sent.append),
        ):
            spot_mcp_server._dispatch({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "spot_ops_telemetry", "arguments": {}}})
            self.assertEqual(len(sent), 1)
            self.assertTrue(sent[0]["result"]["isError"])
            self.assertIn("socket closed", sent[0]["result"]["content"][0]["text"])

    def test_ops_agent_rx_tx_cumulative_partition_dedup_nice_cpu_and_live_probe(self) -> None:
        raw = {
            "agent.googleapis.com/cpu/utilization": [
                {"metric": {"labels": {"cpu_state": "idle"}}, "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": 60.0}}]},
                {"metric": {"labels": {"cpu_state": "nice"}}, "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": 30.0}}]},
                {"metric": {"labels": {"cpu_state": "user"}}, "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": 5.0}}]},
                {"metric": {"labels": {"cpu_state": "system"}}, "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": 3.0}}]},
                {"metric": {"labels": {"cpu_state": "wait"}}, "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": 2.0}}]},
            ],
            "agent.googleapis.com/memory/percent_used": [
                {
                    "metric": {"labels": {"state": "used"}},
                    "points": [
                        {"interval": {"endTime": "2026-11-29T07:09:50Z"}, "value": {"doubleValue": 12.0}},
                        {"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": 48.5}},
                    ],
                }
            ],
            "agent.googleapis.com/interface/traffic": [
                {
                    "metric": {"labels": {"device": "ens4", "direction": "rx"}},
                    "metricKind": "CUMULATIVE",
                    "points": [
                        {"interval": {"startTime": "2026-11-29T01:00:00Z", "endTime": "2026-11-29T07:09:50Z"}, "value": {"int64Value": str(1000 * 1024 * 1024)}},
                        {"interval": {"startTime": "2026-11-29T01:00:00Z", "endTime": "2026-11-29T07:10:00Z"}, "value": {"int64Value": str(1050 * 1024 * 1024)}},
                    ],
                },
                {
                    "metric": {"labels": {"device": "ens4", "direction": "tx"}},
                    "metricKind": "GAUGE",
                    "points": [
                        {"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": float(3 * 1024 * 1024)}},
                    ],
                },
            ],
            "agent.googleapis.com/disk/read_bytes_count": [
                {
                    "metric": {"labels": {"device": "nvme0n1"}},
                    "metricKind": "GAUGE",
                    "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": float(10 * 1024 * 1024)}}],
                },
                {
                    "metric": {"labels": {"device": "nvme0n1p1"}},
                    "metricKind": "GAUGE",
                    "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": float(10 * 1024 * 1024)}}],
                },
                {
                    "metric": {"labels": {"device": "nvme1n1"}},
                    "metricKind": "GAUGE",
                    "points": [{"interval": {"endTime": "2026-11-29T07:10:00Z"}, "value": {"doubleValue": float(5 * 1024 * 1024)}}],
                },
            ],
        }
        built = spot_gcp._build_instance_metrics(raw)
        self.assertEqual(built["cpu_breakdown"]["nice_pct"], 30.0)
        self.assertEqual(built["cpu_breakdown"]["user_pct"], 5.0)
        self.assertEqual(built["cpu_breakdown"]["idle_pct"], 60.0)
        self.assertEqual(built["current_memory"]["used_pct"], 48.5)
        self.assertEqual(built["network_series"][-1]["rx_mb_s"], 5.0)
        self.assertEqual(built["network_series"][-1]["tx_mb_s"], 3.0)
        # nvme0n1p1 deduplicated against nvme0n1 -> 10 + 5 = 15 MB/s (NOT 25 MB/s)
        self.assertEqual(built["disk_io_series"][-1]["read_mb_s"], 15.0)

        probe_stdout = (
            "===SPOT_PROBE:CPU1===\n"
            "cpu  1000 500 200 8000 300 0 0 0\n"
            "===SPOT_PROBE:UPTIME===\n"
            "up 10 minutes\n"
            "===SPOT_PROBE:LOAD===\n"
            "1.50 1.20 0.90 2/128 1234\n"
            "===SPOT_PROBE:NPROC===\n"
            "32\n"
            "===SPOT_PROBE:FREE===\n"
            "Mem: 68719476736 17179869184 0 0 0 0\n"
            "===SPOT_PROBE:DF===\n"
            "Filesystem 1B-blocks Used Available Capacity Mounted on\n"
            "/dev/root 53687091200 10737418240 42949672960 20% /\n"
            "===SPOT_PROBE:PS===\n"
            "  PID COMMAND         %CPU %MEM ELAPSED\n"
            " 9999 ps             100.0  0.0 00:00\n"
            " 2222 rustc          120.5  4.2 01:12\n"
            "===SPOT_PROBE:CPU2===\n"
            "cpu  1040 520 210 8120 310 0 0 0\n"
        )
        parsed = spot_gcp._parse_live_probe_output(probe_stdout)
        # Delta total = 40+20+10+120+10 = 200, non-idle = 80 -> 40.0%
        self.assertEqual(parsed["cpu_pct"], 40.0)
        self.assertEqual([p["command"] for p in parsed["top_processes"]], ["rustc"])

    def test_query_gcp_ops_telemetry_partial_timeout_resilience(self) -> None:
        fake_live = {
            "project": "example-proj",
            "count": 1,
            "instances": [
                {
                    "id": "123456",
                    "name": "vm-timeout-test",
                    "zone": "us-central1-a",
                    "machine_type": "c4a-standard-8",
                    "arch": "arm64",
                    "status": "RUNNING",
                }
            ],
        }
        fake_metrics = {
            "metrics_source": "ops_agent",
            "resolution_seconds": 10,
            "cpu_series": [{"end_time": "2026-11-29T07:10:00Z", "cpu_pct": 25.0}],
            "cpu_breakdown": {"user_pct": 20.0, "nice_pct": 0.0, "system_pct": 5.0, "iowait_pct": 0.0, "other_pct": 0.0, "idle_pct": 75.0},
            "load_series": [],
            "current_load_1m": 1.2,
            "memory_series": [{"end_time": "2026-11-29T07:10:00Z", "used_pct": 18.0}],
            "disk_io_series": [],
            "disk_iops_series": [],
            "network_series": [],
            "current_memory": {"used_pct": 18.0, "used_gib": 5.8, "cached_gib": 0.0, "total_gib": 32.0},
            "current_swap": {"enabled": False, "used_pct": 0.0, "used_gib": 0.0, "total_gib": 0.0},
            "filesystems": [],
            "summary": {"cpu_cur": 25.0},
        }

        def _timeout_cmd(argv, timeout=15):
            if len(argv) >= 2 and argv[1] == "logging":
                raise subprocess.TimeoutExpired(argv, timeout)
            if "get-serial-port-output" in argv:
                raise subprocess.TimeoutExpired(argv, timeout)
            raise AssertionError(f"Unexpected command: {argv}")

        with (
            mock.patch("spot_gcp.resolve_gcp_project", return_value="example-proj"),
            mock.patch("spot_gcp._list_gcp_instances_cached", return_value=fake_live),
            mock.patch("spot_gcp.get_access_token", return_value="tok"),
            mock.patch("spot_gcp._query_monitoring_metrics", return_value=fake_metrics),
            mock.patch("spot_gcp._run_cmd", side_effect=_timeout_cmd),
        ):
            res = spot_gcp.query_gcp_ops_telemetry(instance_name="vm-timeout-test", project="example-proj")
            self.assertEqual(res["metrics"]["cpu_series"], fake_metrics["cpu_series"])
            self.assertEqual(res["cloud_logging_entries"], [])
            self.assertEqual(res["serial_bootstrap_tail"], [])
            self.assertEqual(len(res["errors"]), 2)
            self.assertTrue(any("Cloud Logging error" in e for e in res["errors"]))
            self.assertTrue(any("Serial console error" in e for e in res["errors"]))
            self.assertNotIn("error", res)

    def test_terminate_rest_fast_path_and_already_gone_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"SPOT_DATA_DIR": tmp, "SPOT_SSH_DIR": tmp}):
                fake_live = {
                    "project": "demo-proj",
                    "source": "rest",
                    "count": 2,
                    "instances": [
                        {
                            "name": "spot-vm-a",
                            "zone": "us-central1-a",
                            "managed_by_plugin": True,
                            "provisioning_model": "SPOT",
                            "external_ip": "34.10.10.1",
                            "non_autodelete_disks": ["extra-data-disk"],
                        },
                        {
                            "name": "spot-vm-b",
                            "zone": "us-east1-b",
                            "managed_by_plugin": True,
                            "provisioning_model": "SPOT",
                            "external_ip": "34.10.10.2",
                            "non_autodelete_disks": [],
                        },
                    ],
                }
                https_calls: list[tuple[str, str]] = []

                def fake_https(host, path, *, method="GET", token=None, body=None, timeout=15):
                    https_calls.append((method, path))
                    if method == "DELETE" and "/instances/spot-vm-b" in path:
                        raise RuntimeError("HTTPS DELETE failed (404): notFound")
                    return {"status": "DONE"}

                with (
                    mock.patch("spot_gcp.resolve_gcp_project", return_value="demo-proj"),
                    mock.patch("spot_gcp.list_gcp_instances", return_value=fake_live),
                    mock.patch("spot_gcp.get_access_token", return_value="tok"),
                    mock.patch("spot_gcp._https_json_request", side_effect=fake_https),
                    mock.patch("spot_gcp._run_cmd") as mock_cmd,
                ):
                    res = spot_gcp.terminate_gcp_spot_instances(
                        names=["spot-vm-a", "spot-vm-b", "spot-vm-gone"],
                        project="demo-proj",
                        confirm=True,
                    )
                self.assertEqual(res["status"], "terminated")
                self.assertTrue(res["async"])
                self.assertEqual([d["name"] for d in res["deleted"]], ["spot-vm-a", "spot-vm-b"])
                self.assertEqual(res["already_gone"], ["spot-vm-gone"])
                set_auto = [p for m, p in https_calls if m == "POST" and "setDiskAutoDelete" in p]
                self.assertEqual(len(set_auto), 1)
                self.assertIn("deviceName=extra-data-disk", set_auto[0])
                deletes = [p for m, p in https_calls if m == "DELETE"]
                self.assertEqual(len(deletes), 2)
                gcloud_del_calls = [c for c in mock_cmd.call_args_list if "gcloud" in str(c.args[0])]
                self.assertEqual(gcloud_del_calls, [])

                # wait=True forces synchronous gcloud compute instances delete
                with (
                    mock.patch("spot_gcp.resolve_gcp_project", return_value="demo-proj"),
                    mock.patch("spot_gcp.list_gcp_instances", return_value=fake_live),
                    mock.patch(
                        "spot_gcp._run_cmd",
                        return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
                    ) as mock_wait_cmd,
                ):
                    res_sync = spot_gcp.terminate_gcp_spot_instances(
                        names=["spot-vm-a"],
                        wait=True,
                        project="demo-proj",
                        confirm=True,
                    )
                self.assertFalse(res_sync["async"])
                self.assertTrue(any("delete" in c.args[0] for c in mock_wait_cmd.call_args_list))

    def test_mcp_concurrent_tools_call_does_not_block(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import threading
        import time
        import spot_mcp_server

        started_slow = threading.Event()
        release_slow = threading.Event()
        replies: list[dict] = []
        replies_lock = threading.Lock()

        def slow_list(*args, **kwargs):
            started_slow.set()
            release_slow.wait(timeout=5)
            return {"project": "demo", "count": 0, "instances": [], "budget": {}}

        def capture_send(msg):
            with replies_lock:
                replies.append(msg)

        with (
            mock.patch.object(spot_mcp_server, "_send", side_effect=capture_send),
            mock.patch.object(spot_mcp_server, "_load_config", return_value={"demo_mode": False, "gcp_project": "demo", "default_geo_area": "north_america", "default_region": "us-central1", "hook_mode": "enforce", "allowed_name_prefixes": ["spot-"]}),
            mock.patch.object(spot_mcp_server, "list_gcp_instances", side_effect=slow_list),
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            spot_mcp_server._dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "spot_instances", "arguments": {}}}, pool=pool)
            self.assertTrue(started_slow.wait(timeout=2))
            spot_mcp_server._dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "spot_os_catalog", "arguments": {}}}, pool=pool)
            deadline = time.time() + 2.0
            while time.time() < deadline:
                with replies_lock:
                    if any(r.get("id") == 2 for r in replies):
                        break
                time.sleep(0.02)
            with replies_lock:
                self.assertEqual([r.get("id") for r in replies], [2])
            release_slow.set()
        self.assertEqual({r.get("id") for r in replies}, {1, 2})

    def test_billing_statement_reset_and_payment_settlement(self) -> None:
        usage_rows = [
            {"invoice_month": "202611", "pt_day": "2026-11-29", "project_id": "demo-proj", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 50.0, "promo_usd": 0.0, "discount_usd": 0.0},
            {"invoice_month": "202611", "pt_day": "2026-11-30", "project_id": "demo-proj", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 20.0, "promo_usd": 0.0, "discount_usd": 0.0},
            {"invoice_month": "202612", "pt_day": "2026-12-01", "project_id": "demo-proj", "service_name": "Cloud Monitoring", "is_spot": "0", "gross_usd": 1.25, "promo_usd": 0.0, "discount_usd": -0.25},
            {"invoice_month": "202612", "pt_day": "2026-12-03", "project_id": "demo-proj", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 2.00, "promo_usd": 0.0, "discount_usd": 0.0},
        ]
        # Before autopay_day (Dec 3 < Dec 5): Nov is pending_payment, Dec resets to $0.00 -> $3.00
        rep = spot_gcp.compute_billing_report(
            usage_rows,
            [],
            billing_state={"autopay_day": 5, "billing_timezone": "America/Los_Angeles"},
            today_str="2026-12-03",
        )
        self.assertEqual(rep["current_statement"]["invoice_month"], "202612")
        self.assertAlmostEqual(rep["current_statement"]["net_due_usd"], 3.0)
        self.assertEqual(rep["last_statement"]["invoice_month"], "202611")
        self.assertAlmostEqual(rep["last_statement"]["net_due_usd"], 70.0)
        self.assertEqual(rep["last_statement"]["status"], "pending_payment")
        self.assertEqual(rep["last_statement"]["payment"]["expected_pay_date"], "2026-12-05")

        # Day-by-day running balance resets cleanly between 202611 and 202612
        dec1 = next(d for d in rep["days"] if d["invoice_month"] == "202612" and d["date"] == "2026-12-01")
        nov30 = next(d for d in rep["days"] if d["invoice_month"] == "202611" and d["date"] == "2026-11-30")
        self.assertAlmostEqual(nov30["running_statement_balance_usd"], 70.0)
        self.assertAlmostEqual(dec1["running_statement_balance_usd"], 1.0)
        self.assertTrue(any(e["type"] == "billing_reset" for e in dec1["events"]))

        # On/after autopay_day (Dec 6 >= Dec 5): Nov automatically flips to paid
        rep_paid = spot_gcp.compute_billing_report(
            usage_rows,
            [],
            billing_state={"autopay_day": 5, "billing_timezone": "America/Los_Angeles"},
            today_str="2026-12-06",
        )
        self.assertEqual(rep_paid["last_statement"]["status"], "paid")
        self.assertEqual(rep_paid["last_statement"]["payment"]["paid_date"], "2026-12-05")

        # Persisted manual Mark Paid / Mark Unpaid override
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            try:
                st1 = spot_gcp.set_statement_payment("202611", paid=True, paid_date="2026-12-02")
                rep_man = spot_gcp.compute_billing_report(usage_rows, [], billing_state=st1, today_str="2026-12-03")
                self.assertEqual(rep_man["last_statement"]["status"], "paid")
                self.assertEqual(rep_man["last_statement"]["payment"]["paid_date"], "2026-12-02")
                st2 = spot_gcp.set_statement_payment("202611", paid=False)
                rep_unpaid = spot_gcp.compute_billing_report(usage_rows, [], billing_state=st2, today_str="2026-12-06")
                self.assertEqual(rep_unpaid["last_statement"]["status"], "pending_payment")
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)

    def test_billing_ultra_credit_midmonth_drain_and_next_drop(self) -> None:
        # Stale historical grant ($67 used out of $100 followed by uncredited spend) MUST NOT show $33 left,
        # and mid-month Nov 16 $100 grant must emit credit_drop -> credit_exhausted and predict Dec 16 next drop.
        usage_rows = [
            {"invoice_month": "202610", "pt_day": "2026-10-04", "project_id": "p1", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 67.30, "promo_usd": -67.30, "discount_usd": 0.0},
            {"invoice_month": "202610", "pt_day": "2026-10-28", "project_id": "p1", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 12.00, "promo_usd": 0.0, "discount_usd": 0.0},
            {"invoice_month": "202611", "pt_day": "2026-11-16", "project_id": "p1", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 1.00, "promo_usd": -0.50, "discount_usd": 0.0},
            {"invoice_month": "202611", "pt_day": "2026-11-26", "project_id": "p1", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 74.50, "promo_usd": -74.50, "discount_usd": 0.0},
            {"invoice_month": "202611", "pt_day": "2026-11-27", "project_id": "p1", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 33.00, "promo_usd": -25.00, "discount_usd": 0.0},
            {"invoice_month": "202612", "pt_day": "2026-12-03", "project_id": "p1", "service_name": "Cloud Monitoring", "is_spot": "0", "gross_usd": 2.00, "promo_usd": 0.0, "discount_usd": 0.0},
        ]
        credit_rows = [
            {"invoice_month": "202610", "pt_day": "2026-10-04", "project_id": "p1", "service_name": "Compute Engine", "credit_id": "old-CREDIT_TYPE_MONTHLY-aaa", "credit_name": "Google Developer Program premium benefit - CREDIT_TYPE_MONTHLY", "credit_type": "PROMOTION", "credit_usd": -67.30},
            {"invoice_month": "202611", "pt_day": "2026-11-16", "project_id": "p1", "service_name": "Compute Engine", "credit_id": "nov-CREDIT_TYPE_MONTHLY-bbb", "credit_name": "Google Developer Program premium benefit - CREDIT_TYPE_MONTHLY", "credit_type": "PROMOTION", "credit_usd": -0.50},
            {"invoice_month": "202611", "pt_day": "2026-11-26", "project_id": "p1", "service_name": "Compute Engine", "credit_id": "nov-CREDIT_TYPE_MONTHLY-bbb", "credit_name": "Google Developer Program premium benefit - CREDIT_TYPE_MONTHLY", "credit_type": "PROMOTION", "credit_usd": -74.50},
            {"invoice_month": "202611", "pt_day": "2026-11-27", "project_id": "p1", "service_name": "Compute Engine", "credit_id": "nov-CREDIT_TYPE_MONTHLY-bbb", "credit_name": "Google Developer Program premium benefit - CREDIT_TYPE_MONTHLY", "credit_type": "PROMOTION", "credit_usd": -25.00},
        ]
        rep = spot_gcp.compute_billing_report(usage_rows, credit_rows, today_str="2026-12-03")
        self.assertAlmostEqual(rep["credits"]["total_remaining_usd"], 0.0)
        self.assertEqual(rep["credits"]["inferred_grant_day"], 16)
        self.assertEqual(rep["credits"]["next_drop_date"], "2026-12-16")
        self.assertEqual(rep["credits"]["days_until_next_drop"], 13)
        self.assertFalse(rep["credits"]["dropped_this_month"])

        nov16 = next(d for d in rep["days"] if d["date"] == "2026-11-16")
        nov26 = next(d for d in rep["days"] if d["date"] == "2026-11-26")
        nov27 = next(d for d in rep["days"] if d["date"] == "2026-11-27")
        self.assertTrue(any(e["type"] == "credit_drop" for e in nov16["events"]))
        self.assertAlmostEqual(nov16["credit_remaining_usd"], 99.5)
        self.assertAlmostEqual(nov26["credit_remaining_usd"], 25.0)
        self.assertAlmostEqual(nov27["credit_remaining_usd"], 0.0)
        self.assertTrue(any(e["type"] == "credit_exhausted" for e in nov27["events"]))

    def test_billing_hybrid_manual_rollover_credits_and_expiry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            try:
                spot_gcp.upsert_manual_credit({
                    "id": "rollover-1",
                    "name": "GCP Promo Rollover",
                    "initial_usd": 40.0,
                    "start_date": "2026-12-01",
                    "expires_on": "2026-12-31",
                })
                st = spot_gcp.upsert_manual_credit({
                    "id": "expired-1",
                    "name": "Expired Promo",
                    "initial_usd": 25.0,
                    "start_date": "2026-11-01",
                    "expires_on": "2026-11-30",
                })
                usage_rows = [
                    {"invoice_month": "202612", "pt_day": "2026-12-02", "project_id": "p1", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 12.0, "promo_usd": -12.0, "discount_usd": 0.0},
                ]
                credit_rows = [
                    {"invoice_month": "202612", "pt_day": "2026-12-02", "project_id": "p1", "service_name": "Compute Engine", "credit_id": "promo-xyz", "credit_name": "Promotional Credit", "credit_type": "PROMOTION", "credit_usd": -12.0},
                ]
                rep = spot_gcp.compute_billing_report(usage_rows, credit_rows, billing_state=st, today_str="2026-12-03")
                self.assertAlmostEqual(rep["credits"]["rollover_remaining_usd"], 28.0)
                by_id = {g["id"]: g for g in rep["credits"]["grants"]}
                self.assertEqual(by_id["rollover-1"]["status"], "draining")
                self.assertAlmostEqual(by_id["rollover-1"]["remaining_usd"], 28.0)
                self.assertEqual(by_id["expired-1"]["status"], "expired")
                self.assertAlmostEqual(by_id["expired-1"]["remaining_usd"], 0.0)

                st_del = spot_gcp.delete_manual_credit("expired-1")
                self.assertEqual([c["id"] for c in st_del["manual_credits"]], ["rollover-1"])
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)

    def test_billing_scopes_weekly_monthly_and_cross_month_reconciliation(self) -> None:
        # 2026-11-30 splits across invoice_month 202611 and 202612 (UTC boundary), plus multi-project + Cloud Monitoring
        usage_rows = [
            {"invoice_month": "202611", "pt_day": "2026-11-30", "project_id": "proj-a", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 40.0, "promo_usd": 0.0, "discount_usd": 0.0},
            {"invoice_month": "202612", "pt_day": "2026-11-30", "project_id": "proj-a", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 2.50, "promo_usd": 0.0, "discount_usd": 0.0},
            {"invoice_month": "202612", "pt_day": "2026-12-01", "project_id": "proj-a", "service_name": "Cloud Monitoring", "is_spot": "0", "gross_usd": 1.00, "promo_usd": 0.0, "discount_usd": 0.0},
            {"invoice_month": "202612", "pt_day": "2026-12-02", "project_id": "proj-b", "service_name": "Compute Engine", "is_spot": "1", "gross_usd": 5.00, "promo_usd": 0.0, "discount_usd": 0.0},
        ]
        rep_all = spot_gcp.compute_billing_report(usage_rows, [], active_project="proj-a", scope="all", today_str="2026-12-03")
        dec_stmt = rep_all["current_statement"]
        dec_days_sum = round(sum(d["net_usd"] for d in rep_all["days"] if d["invoice_month"] == "202612"), 4)
        self.assertAlmostEqual(dec_stmt["net_due_usd"], 8.50)
        self.assertAlmostEqual(dec_days_sum, dec_stmt["net_due_usd"])
        self.assertGreaterEqual(len(rep_all["weeks"]), 1)

        rep_proj = spot_gcp.compute_billing_report(usage_rows, [], active_project="proj-a", scope="project", today_str="2026-12-03")
        self.assertAlmostEqual(rep_proj["current_statement"]["net_due_usd"], 3.50)

        rep_comp = spot_gcp.compute_billing_report(usage_rows, [], active_project="proj-a", scope="compute", today_str="2026-12-03")
        self.assertAlmostEqual(rep_comp["current_statement"]["net_due_usd"], 7.50)

    def test_billing_unconfigured_and_demo_mcp_rpc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_data = os.environ.get("SPOT_DATA_DIR")
            os.environ["SPOT_DATA_DIR"] = tmp
            try:
                spot_gcp.clear_billing_cache()
                with mock.patch("spot_gcp.resolve_gcp_project", return_value=""):
                    rep = spot_gcp.query_gcp_billing_report()
                self.assertEqual(rep["source"], "unconfigured")
                self.assertAlmostEqual(rep["current_statement"]["net_due_usd"], 0.0)
            finally:
                if old_data is not None:
                    os.environ["SPOT_DATA_DIR"] = old_data
                else:
                    os.environ.pop("SPOT_DATA_DIR", None)

        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "spot_budget", "arguments": {"action": "billing_report", "scope": "all"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "spot_budget", "arguments": {"action": "upsert_credit", "credit": {"id": "c-demo", "name": "Demo Carry", "initial_usd": 35.0, "start_date": "2026-01-01"}}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "spot_budget", "arguments": {"action": "update_billing_settings", "autopay_day": 10, "ai_ultra_grant_day": 18}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "spot_budget", "arguments": {"action": "delete_credit", "credit_id": "c-demo"}}},
        ]
        resps = []
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["SPOT_DATA_DIR"] = tmp
            env["SPOT_SSH_DIR"] = tmp
            env["SPOT_DEMO_MODE"] = "true"
            proc = subprocess.Popen(
                [sys.executable, "-B", str(SERVER), "--data-dir", tmp],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                for req in requests:
                    proc.stdin.write(json.dumps(req) + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    if not line:
                        self.fail(proc.stderr.read() if proc.stderr else "EOF from MCP server")
                    resps.append(json.loads(line))
                proc.stdin.close()
                rc = proc.wait(timeout=10)
                self.assertEqual(rc, 0, proc.stderr.read() if proc.stderr else "")
            finally:
                if proc.poll() is None:
                    proc.kill()
        by_id = {r["id"]: r["result"]["structuredContent"] for r in resps}
        self.assertEqual(by_id[1]["mode"], "billing")
        self.assertEqual(by_id[1]["source"], "demo")
        self.assertGreaterEqual(len(by_id[1]["statements"]), 3)
        self.assertGreaterEqual(by_id[2]["credits"]["rollover_remaining_usd"], 35.0)
        self.assertEqual(by_id[3]["settings"]["autopay_day"], 10)
        self.assertEqual(by_id[3]["credits"]["effective_grant_day"], 18)
        self.assertFalse(any(g["id"] == "c-demo" for g in by_id[4]["credits"]["grants"]))


if __name__ == "__main__":
    unittest.main()
