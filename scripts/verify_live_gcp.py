#!/usr/bin/env python3
"""Live GCP Spot VM end-to-end verification (< $0.02 spend, immediate cleanup)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "plugins" / "spot-instance" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import spot_gcp  # noqa: E402


def _wait_ssh(name: str, zone: str, host_ip: str, timeout_s: int = 120) -> dict:
    deadline = time.time() + timeout_s
    last = {}
    while time.time() < deadline:
        res = spot_gcp.generate_ssh_config(
            name=name,
            zone=zone,
            host_ip=host_ip,
            mode="direct",
            verify_ssh=True,
        )
        last = res
        if res.get("verify", {}).get("ok"):
            return res
        time.sleep(8)
    raise RuntimeError(f"SSH verification timed out for {name}: {json.dumps(last)}")


def main() -> int:
    stamp = str(int(time.time()))[-6:]
    arm_name = f"spot-verify-arm-{stamp}"
    x86_name = f"spot-verify-x86-{stamp}"
    created_names: list[str] = []

    with tempfile.TemporaryDirectory(prefix="spot-live-") as tmp:
        os.environ["SPOT_DATA_DIR"] = tmp
        os.environ["SPOT_SSH_DIR"] = tmp
        os.environ["SPOT_BUDGET_LIMIT_USD"] = "10.00"

        proj = spot_gcp.resolve_gcp_project()
        before = spot_gcp.list_gcp_instances(project=proj, managed_only=False)
        preexisting = {vm["name"]: vm["status"] for vm in before["instances"] if not vm["managed_by_plugin"]}
        print(f"[INFO] Project={proj}, pre-existing unmanaged VMs={sorted(preexisting)}")

        try:
            arm_candidates = [
                ("t2a-standard-1", "us-central1", "us-central1-a", "pd-balanced"),
                ("n4a-standard-2", "us-central1", "us-central1-a", "hyperdisk-balanced"),
                ("n4a-standard-2", "us-central1", "us-central1-b", "hyperdisk-balanced"),
            ]
            arm_res = None
            last_err = None
            for mtype, reg, zn, dtype in arm_candidates:
                try:
                    arm_res = spot_gcp.launch_gcp_spot_instance(
                        name=arm_name,
                        machine_type=mtype,
                        region=reg,
                        zone=zn,
                        os_preset="ubuntu-2404-lts",
                        disk_gb=10,
                        disk_type=dtype,
                        package_bundles=["base"],
                        network_tier="STANDARD",
                        access_mode="external",
                        max_runtime_minutes=10,
                        install_ops_agent=False,
                        project=proj,
                        confirm=True,
                    )
                    break
                except RuntimeError as exc:
                    last_err = exc
            if arm_res is None:
                raise RuntimeError(f"All ARM64 Spot candidates failed: {last_err}")
            created_names.append(arm_name)
            print(f"[PASS] Launched ARM64 Spot VM {arm_name} ({arm_res['instance']['machine_type']} in {arm_res['instance']['zone']}): IP={arm_res['instance']['external_ip']}")

            x86_res = spot_gcp.launch_gcp_spot_instance(
                name=x86_name,
                machine_type="e2-small",
                region="us-central1",
                zone="us-central1-a",
                os_preset="ubuntu-2404-lts",
                disk_gb=10,
                package_bundles=["base"],
                network_tier="STANDARD",
                access_mode="external",
                max_runtime_minutes=10,
                install_ops_agent=True,
                project=proj,
                confirm=True,
            )
            created_names.append(x86_name)
            print(f"[PASS] Launched x86_64 Spot VM {x86_name}: IP={x86_res['instance']['external_ip']}")

            arm_ssh = _wait_ssh(arm_name, arm_res["instance"]["zone"], arm_res["instance"]["external_ip"])
            print(f"[PASS] ARM64 SSH verified: {arm_ssh['verify']['stdout']}")

            x86_ssh = _wait_ssh(x86_name, x86_res["instance"]["zone"], x86_res["instance"]["external_ip"])
            print(f"[PASS] x86_64 SSH verified: {x86_ssh['verify']['stdout']}")

            ops = spot_gcp.query_gcp_ops_telemetry(instance_name=x86_name, zone=x86_res["instance"]["zone"], limit=10, project=proj)
            print(
                f"[PASS] Cloud Ops telemetry: logging_entries={len(ops['cloud_logging_entries'])}, "
                f"serial_lines={len(ops['serial_bootstrap_tail'])}, cpu_points={len(ops['monitoring_cpu_points'])}"
            )
        finally:
            if created_names:
                term = spot_gcp.terminate_gcp_spot_instances(names=created_names, project=proj, confirm=True)
                print(f"[PASS] Terminated managed VMs: {json.dumps(term['deleted'])}")
                print(f"[PASS] Budget summary: {json.dumps(term['budget'])}")
                if term["budget"]["accrued_spend_usd"] >= 0.05:
                    raise RuntimeError(f"Spend exceeded $0.05 threshold: {term['budget']['accrued_spend_usd']}")

        after = spot_gcp.list_gcp_instances(project=proj, managed_only=False)
        remaining_managed = [vm["name"] for vm in after["instances"] if vm["managed_by_plugin"]]
        if remaining_managed:
            raise RuntimeError(f"Orphaned managed VMs still present: {remaining_managed}")
        after_unmanaged = {vm["name"]: vm["status"] for vm in after["instances"] if not vm["managed_by_plugin"]}
        for name, status in preexisting.items():
            if after_unmanaged.get(name) != status:
                raise RuntimeError(f"Pre-existing VM {name} changed state: {status} -> {after_unmanaged.get(name)}")
        print("[PASS] Zero managed VMs remain and all pre-existing VMs are untouched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
