#!/usr/bin/env python3
"""Spot Instance Coordinator MCP Server (stdio JSON-RPC 2.0 + MCP Apps UI)."""

from __future__ import annotations

import argparse
import calendar
import http.client
import json
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from spot_gcp import (  # noqa: E402
    GITHUB_HOST_RE,
    GITHUB_ORG_RE,
    BudgetExceededError,
    UnmanagedInstanceError,
    annotate_or_filter_deals_by_quota,
    clear_billing_cache,
    collect_local_public_keys,
    compute_billing_report,
    configure_sshd_on_instances,
    data_dir,
    delete_manual_credit,
    evaluate_queue_scaling,
    generate_ssh_config,
    get_cached_billing_summary,
    has_live_gcloud,
    install_ops_agent_on_instances,
    launch_farm_pair,
    launch_gcp_spot_instance,
    list_gcp_instances,
    load_billing_state,
    manage_budget,
    probe_instances_live,
    query_fleet_ops_telemetry,
    query_gcp_billing_report,
    query_gcp_ops_telemetry,
    read_host_registry,
    render_sshd_dropin,
    set_statement_payment,
    ssh_exec_on_instances,
    summarize_budget,
    sweep_orphan_disks,
    sync_all_ssh_configs,
    sync_host_registry,
    terminate_gcp_spot_instances,
    update_billing_settings,
    update_host_registry_entry,
    upsert_manual_credit,
)
from spot_providers import (  # noqa: E402
    GEO_AREAS,
    MACOS_RUNNERS_CATALOG,
    OS_PRESETS,
    PACKAGE_PRESETS,
    PROVIDERS,
    SERIES_CATALOG,
    iter_regions,
    rank_spot_deals,
)

APP_URI = "ui://spot-instance/dashboard.html"
SERVER_NAME = "spot-instance"
SERVER_VERSION = "1.0.1"

_SSHD_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Dynamic /etc/ssh/sshd_config.d/99-spot-native.conf directives (validated with sshd -t before reload).",
    "properties": {
        "use_defaults": {"type": "boolean", "default": True},
        "pubkey_auth": {"type": "boolean", "default": True},
        "password_auth": {"type": "boolean", "default": False},
        "kbd_interactive_auth": {"type": "boolean", "default": False},
        "permit_root_login": {"type": "string", "enum": ["no", "prohibit-password", "yes"], "default": "no"},
        "allow_tcp_forwarding": {"type": "boolean", "default": True},
        "allow_agent_forwarding": {"type": "boolean", "default": False},
        "tcp_keep_alive": {"type": "boolean", "default": True},
        "use_dns": {"type": "boolean", "default": False},
        "gateway_ports": {"type": "string", "enum": ["no", "yes", "clientspecified"], "default": "no"},
        "client_alive_interval": {"type": "integer", "minimum": 5, "maximum": 600, "default": 30},
        "client_alive_count_max": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
        "max_sessions": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 200},
        "max_startups": {"type": "string", "default": "200:30:400"},
        "port": {"type": "integer", "minimum": 22, "maximum": 65535},
        "custom_lines": {
            "oneOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string"}},
            ]
        },
    },
    "additionalProperties": False,
}

_INSTANCE_REQUIREMENTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Declarative host & per-runner capacity constraints (e.g. arch='x86', required_isa=['avx512'], min_vcpu=32, min_vcpu_per_runner=8, min_ram_gb_per_runner=16).",
    "properties": {
        "arch": {"type": "string", "enum": ["all", "arm64", "x86_64", "x86", "amd64", "aarch64"]},
        "required_isa": {"type": "array", "items": {"type": "string"}},
        "excluded_isa": {"type": "array", "items": {"type": "string"}},
        "min_vcpu": {"type": "integer", "minimum": 1},
        "max_vcpu": {"type": "integer", "minimum": 1},
        "min_ram_gb": {"type": "number", "minimum": 0.5},
        "ram_type": {"type": "string", "enum": ["all", "ddr4", "ddr5"]},
        "series_filter": {"type": "array", "items": {"type": "string"}},
        "disk_type": {"type": "string", "enum": ["hyperdisk-balanced", "pd-balanced", "pd-ssd", "pd-standard"]},
        "min_disk_gb": {"type": "integer", "minimum": 10},
        "geo_area": {"type": "string"},
        "region": {"type": "string"},
        "max_hourly_usd": {"type": "number", "minimum": 0.001},
        "sort_by": {"type": "string", "enum": ["value", "cheapest", "performance"]},
        "runner_count": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "string", "enum": ["auto"]}]},
        "min_vcpu_per_runner": {"type": "integer", "minimum": 1},
        "min_ram_gb_per_runner": {"type": "number", "minimum": 0.5},
    },
    "additionalProperties": False,
}

_GITHUB_RUNNER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Optional GitHub Actions self-hosted runner installation in cloud-init.",
    "properties": {
        "target": {"type": "string", "description": "GitHub 'owner/repo' or 'org'."},
        "url": {"type": "string", "description": "Optional explicit https://github.com/... URL."},
        "token_secret_name": {"type": "string", "description": "GCP Secret Manager secret name holding the runner registration token."},
        "registration_token": {"type": "string", "description": "Ephemeral registration token (redacted from previews; passed only via metadata file on confirm=true)."},
        "token_env_var": {"type": "string", "description": "Local environment variable name holding the registration token."},
        "runner_count": {"oneOf": [{"type": "integer", "minimum": 1, "maximum": 32}, {"type": "string", "enum": ["auto"]}]},
        "labels": {"type": "array", "items": {"type": "string"}},
        "runner_group": {"type": "string"},
        "ephemeral": {"type": "boolean", "default": True},
        "runner_user": {"type": "string", "default": "runner"},
        "runner_version": {"type": "string", "default": "latest"},
    },
    "additionalProperties": False,
}

_SEND_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()


def _plugin_root() -> Path:
    return SCRIPT_DIR.parent


def _read_json(path: Path, default: Any) -> Any:
    with _STATE_LOCK:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default


def _write_json_atomic(path: Path, data: Any, mode: int = 0o600) -> None:
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    with _STATE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise


def _load_config() -> dict[str, Any]:
    stored = _read_json(data_dir() / "config.json", {})
    if not isinstance(stored, dict):
        stored = {}
    env_demo = os.environ.get("SPOT_DEMO_MODE", "").strip().lower()
    live_ok, detected_proj = has_live_gcloud()
    if env_demo in ("1", "true", "yes"):
        demo_mode = True
    elif env_demo in ("0", "false", "no"):
        demo_mode = False
    elif "demo_mode" in stored:
        demo_mode = bool(stored["demo_mode"])
    else:
        demo_mode = not live_ok

    hook_mode = str(stored.get("hook_mode") or os.environ.get("SPOT_HOOK_MODE") or "enforce").strip().lower()
    if hook_mode not in ("enforce", "warn", "off"):
        hook_mode = "enforce"
    raw_prefixes = stored.get("allowed_name_prefixes")
    allowed_prefixes = [str(p) for p in raw_prefixes] if isinstance(raw_prefixes, list) else ["spot-"]

    return {
        "demo_mode": demo_mode,
        "gcp_project": str(stored.get("gcp_project") or detected_proj or ""),
        "default_geo_area": str(stored.get("default_geo_area") or "north_america"),
        "default_region": str(stored.get("default_region") or "us-central1"),
        "hook_mode": hook_mode,
        "allowed_name_prefixes": allowed_prefixes,
    }


def _demo_instances() -> list[dict[str, Any]]:
    now_dt = datetime.now(timezone.utc)
    t1 = datetime.fromtimestamp(now_dt.timestamp() - 2520, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    t2 = datetime.fromtimestamp(now_dt.timestamp() - 1380, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        {
            "id": "1001001",
            "name": "spot-dev-arm64-01",
            "zone": "us-central1-a",
            "region": "us-central1",
            "machine_type": "n4a-standard-4",
            "vcpu": 4,
            "ram_gb": 16.0,
            "status": "RUNNING",
            "managed_by_plugin": True,
            "is_spot": True,
            "can_delete_default": True,
            "provisioning_model": "SPOT",
            "arch": "arm64",
            "isa_features": ["neon", "sve", "sve2"],
            "ip": "34.170.0.101",
            "external_ip": "34.170.0.101",
            "ssh_alias": "spot-spot-dev-arm64-01",
            "ssh_aliases": ["spot-spot-dev-arm64-01", "spot-dev-arm64-01"],
            "floor": False,
            "pinned": False,
            "rust_toolchain": "1.94.1",
            "hourly_usd": 0.0448,
            "max_runtime_minutes": 120,
            "creation_timestamp": t1,
            "uptime_seconds": 2520,
            "os_preset": "ubuntu-2404-lts",
            "packages": ["base", "rust-dev"],
            "sccache_nvme": False,
            "sccache_dir": None,
            "sccache_disk_mode": None,
        },
        {
            "id": "1001002",
            "name": "spot-ml-amd64-02",
            "zone": "us-west1-b",
            "region": "us-west1",
            "machine_type": "c4d-highcpu-8",
            "vcpu": 8,
            "ram_gb": 16.0,
            "status": "RUNNING",
            "managed_by_plugin": True,
            "is_spot": True,
            "can_delete_default": True,
            "provisioning_model": "SPOT",
            "arch": "x86_64",
            "isa_features": ["avx2", "avx512", "avx512_vnni", "gfni"],
            "ip": "35.230.0.204",
            "external_ip": "35.230.0.204",
            "ssh_alias": "spot-spot-ml-amd64-02",
            "ssh_aliases": ["spot-spot-ml-amd64-02", "spot-ml-amd64-02"],
            "floor": False,
            "pinned": False,
            "rust_toolchain": None,
            "hourly_usd": 0.141,
            "max_runtime_minutes": 90,
            "creation_timestamp": t2,
            "uptime_seconds": 1380,
            "os_preset": "ubuntu-2404-lts",
            "packages": ["base", "python-ml"],
            "sccache_nvme": False,
            "sccache_dir": None,
            "sccache_disk_mode": None,
        },
    ]


def _demo_telemetry(instance_name: str, window_minutes: int = 30) -> dict[str, Any]:
    win = max(5, min(360, int(window_minutes)))
    now_ts = datetime.now(timezone.utc).timestamp()
    points = 12
    step = (win * 60) / points
    stamps = [
        datetime.fromtimestamp(now_ts - (points - 1 - i) * step, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for i in range(points)
    ]
    is_second = "amd64" in instance_name or "x86" in instance_name
    cpu_vals = [18.2, 22.4, 29.1, 44.5, 58.2, 62.0, 51.4, 38.9, 32.1, 27.8, 24.4, 26.2] if not is_second else [12.1, 15.8, 34.0, 71.2, 82.4, 78.6, 64.0, 49.5, 42.2, 36.8, 31.0, 33.4]
    mem_vals = [36.0, 36.8, 37.5, 39.2, 41.0, 42.4, 42.0, 41.6, 41.2, 41.5, 41.4, 41.5] if not is_second else [28.4, 29.0, 32.5, 48.2, 54.6, 56.1, 55.2, 53.0, 51.4, 50.8, 50.4, 50.6]
    load_vals = [0.62, 0.74, 0.95, 1.48, 2.05, 2.18, 1.84, 1.42, 1.18, 1.02, 0.91, 0.98] if not is_second else [0.85, 1.10, 2.40, 4.82, 5.94, 5.60, 4.45, 3.20, 2.65, 2.10, 1.88, 1.94]
    io_r = [0.8, 1.1, 2.4, 3.2, 1.9, 1.4, 2.1, 1.2, 0.9, 1.0, 0.7, 1.1]
    io_w = [2.2, 3.8, 6.4, 9.8, 11.2, 8.4, 5.6, 4.1, 3.2, 2.8, 2.4, 3.6]
    net_r = [1.4, 2.8, 5.2, 8.6, 6.4, 4.2, 3.8, 2.9, 2.1, 1.8, 1.5, 2.2]
    net_t = [0.6, 1.2, 2.1, 3.4, 2.8, 1.9, 1.6, 1.3, 1.0, 0.9, 0.8, 1.1]

    cpu_series = [{"end_time": t, "cpu_pct": v} for t, v in zip(stamps, cpu_vals)]
    memory_series = [{"end_time": t, "used_pct": v} for t, v in zip(stamps, mem_vals)]
    load_series = [{"end_time": t, "load_1m": v} for t, v in zip(stamps, load_vals)]
    disk_io_series = [{"end_time": t, "read_mb_s": r, "write_mb_s": w, "total_mb_s": round(r + w, 2)} for t, r, w in zip(stamps, io_r, io_w)]
    disk_iops_series = [{"end_time": t, "read_iops": round(r * 18, 1), "write_iops": round(w * 26, 1), "total_iops": round(r * 18 + w * 26, 1)} for t, r, w in zip(stamps, io_r, io_w)]
    network_series = [{"end_time": t, "rx_mb_s": r, "tx_mb_s": tx, "total_mb_s": round(r + tx, 2)} for t, r, tx in zip(stamps, net_r, net_t)]

    last_cpu = cpu_vals[-1]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "project": "demo-project",
        "instance_name": instance_name,
        "zone": "us-west1-b" if is_second else "us-central1-a",
        "window_minutes": win,
        "updated_at": now_iso,
        "errors": [],
        "cloud_logging_entries": [
            {
                "timestamp": stamps[-2],
                "severity": "INFO",
                "log_name": "spot-bootstrap",
                "summary": "SPOT_SSHD_CONFIGURED (/etc/ssh/sshd_config.d/99-spot-native.conf active)",
            },
            {
                "timestamp": stamps[-1],
                "severity": "INFO",
                "log_name": "spot-bootstrap",
                "summary": "SPOT_BOOTSTRAP_COMPLETE (packages + google-cloud-ops-agent ready)",
            },
        ],
        "serial_bootstrap_tail": [
            "spot-bootstrap: SPOT_BOOTSTRAP_START",
            "spot-bootstrap: Installed google-cloud-ops-agent (120s)",
            "spot-bootstrap: SPOT_SSHD_CONFIGURED",
            "spot-bootstrap: SPOT_BOOTSTRAP_COMPLETE",
        ],
        "monitoring_cpu_points": [
            {"end_time": pt["end_time"], "cpu_utilization_pct": pt["cpu_pct"]}
            for pt in reversed(cpu_series[-10:])
        ],
        "metrics": {
            "metrics_source": "ops_agent",
            "resolution_seconds": 120,
            "cpu_series": cpu_series,
            "cpu_breakdown": {
                "user_pct": round(last_cpu * 0.78, 2),
                "nice_pct": 0.0,
                "system_pct": round(last_cpu * 0.16, 2),
                "iowait_pct": round(last_cpu * 0.06, 2),
                "other_pct": 0.0,
                "idle_pct": round(100.0 - last_cpu, 2),
            },
            "load_series": load_series,
            "current_load_1m": load_vals[-1],
            "memory_series": memory_series,
            "disk_io_series": disk_io_series,
            "disk_iops_series": disk_iops_series,
            "network_series": network_series,
            "current_memory": {"used_pct": mem_vals[-1], "used_gib": round(16.0 * mem_vals[-1] / 100.0, 2), "cached_gib": 3.12, "total_gib": 16.0},
            "current_swap": {"enabled": False, "used_pct": 0.0, "used_gib": 0.0, "total_gib": 0.0},
            "filesystems": [
                {"device": "/dev/nvme0n1p1", "used_pct": 28.4, "used_gb": 5.68, "total_gb": 20.0},
            ],
            "summary": {
                "cpu_cur": cpu_vals[-1],
                "cpu_avg": round(sum(cpu_vals) / len(cpu_vals), 2),
                "cpu_peak": max(cpu_vals),
                "mem_cur": mem_vals[-1],
                "mem_peak": max(mem_vals),
                "disk_io_cur": disk_io_series[-1]["total_mb_s"],
                "disk_io_peak": max(p["total_mb_s"] for p in disk_io_series),
                "iops_cur": disk_iops_series[-1]["total_iops"],
                "net_rx_cur": network_series[-1]["rx_mb_s"],
                "net_tx_cur": network_series[-1]["tx_mb_s"],
                "net_cur_mb_s": network_series[-1]["total_mb_s"],
                "net_peak_mb_s": max(p["total_mb_s"] for p in network_series),
                "load_1m": load_vals[-1],
            },
        },
    }


def _demo_fleet_telemetry(window_minutes: int = 30) -> dict[str, Any]:
    win = max(5, min(360, int(window_minutes)))
    items: list[dict[str, Any]] = []
    for vm in _demo_instances():
        base = _demo_telemetry(vm["name"], window_minutes=win)["metrics"]
        items.append(
            {
                "id": vm["name"],
                "name": vm["name"],
                "zone": vm["zone"],
                "machine_type": vm["machine_type"],
                "arch": vm["arch"],
                "vcpu": vm["vcpu"],
                "ram_gb": vm["ram_gb"],
                "hourly_usd": vm["hourly_usd"],
                "external_ip": vm["external_ip"],
                "provisioning_model": vm["provisioning_model"],
                "managed_by_plugin": vm["managed_by_plugin"],
                "creation_timestamp": vm["creation_timestamp"],
                "uptime_seconds": vm["uptime_seconds"],
                "window_minutes": win,
                **base,
            }
        )
    return {
        "mode": "fleet",
        "project": "demo-project",
        "window_minutes": win,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "instance_count": len(items),
        "instances_metrics": items,
        "errors": [],
    }


def _demo_live_probe(targets: str | list[str] = "all") -> dict[str, Any]:
    vms = _demo_instances()
    if targets != "all":
        wanted = set(targets if isinstance(targets, list) else [targets])
        vms = [v for v in vms if v["name"] in wanted]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    probes = []
    for vm in vms:
        is_arm = vm["arch"] == "arm64"
        cpu_val = 26.2 if is_arm else 33.4
        probes.append(
            {
                "name": vm["name"],
                "zone": vm["zone"],
                "ok": True,
                "auth_method": "direct_ssh:spot_instance_ed25519",
                "probed_at": now_iso,
                "cpu_pct": cpu_val,
                "cpu_breakdown": {
                    "user_pct": round(cpu_val * 0.78, 1),
                    "nice_pct": 0.0,
                    "system_pct": round(cpu_val * 0.16, 1),
                    "iowait_pct": round(cpu_val * 0.06, 1),
                    "other_pct": 0.0,
                    "idle_pct": round(100.0 - cpu_val, 1),
                },
                "uptime_str": f"up {max(1, (vm.get('uptime_seconds') or 600) // 60)} minutes",
                "load_1m": 0.98 if is_arm else 1.94,
                "load_5m": 1.12 if is_arm else 2.21,
                "load_15m": 0.88 if is_arm else 1.72,
                "nproc": vm["vcpu"],
                "mem_used_gib": 6.64 if is_arm else 8.10,
                "mem_total_gib": vm["ram_gb"],
                "mem_used_pct": 41.5 if is_arm else 50.6,
                "disks": [{"filesystem": "/dev/nvme0n1p1", "mount": "/", "used_gb": 5.68, "total_gb": 20.0, "avail_gb": 14.32, "used_pct": 28.4}],
                "top_processes": [
                    {"pid": 1421, "command": "cargo" if is_arm else "python3", "cpu_pct": 42.5, "mem_pct": 14.2, "elapsed": "04:12"},
                    {"pid": 918, "command": "google_osconfig", "cpu_pct": 1.2, "mem_pct": 0.8, "elapsed": "38:10"},
                ],
            }
        )
    return {
        "mode": "live_probe",
        "project": "demo-project",
        "updated_at": now_iso,
        "probed_count": len(probes),
        "ok_count": len(probes),
        "probes": probes,
    }


def _demo_billing_report(scope: str = "all", months: int = 6) -> dict[str, Any]:
    """Generate realistic multi-month demo billing export data through compute_billing_report."""
    st = load_billing_state()
    today = datetime.now(timezone.utc).date()

    def _prev_ym(y: int, m: int, delta: int) -> tuple[int, int]:
        idx = (y * 12 + (m - 1)) + delta
        ny, nm0 = divmod(idx, 12)
        return ny, nm0 + 1

    usage_rows: list[dict[str, Any]] = []
    credit_rows: list[dict[str, Any]] = []

    def _add_row(ym: str, day_str: str, project_id: str, service: str, is_spot: bool, gross: float, promo: float = 0.0, disc: float = 0.0, credit_id: str = "", credit_name: str = "") -> None:
        usage_rows.append(
            {
                "invoice_month": ym,
                "pt_day": day_str,
                "project_id": project_id,
                "service_name": service,
                "is_spot": "1" if is_spot else "0",
                "gross_usd": round(gross, 6),
                "promo_usd": round(-abs(promo), 6),
                "discount_usd": round(-abs(disc), 6),
            }
        )
        if promo > 0 and credit_id:
            credit_rows.append(
                {
                    "invoice_month": ym,
                    "pt_day": day_str,
                    "project_id": project_id,
                    "service_name": service,
                    "credit_id": credit_id,
                    "credit_name": credit_name or "Google Developer Program premium benefit - CREDIT_TYPE_MONTHLY",
                    "credit_type": "PROMOTION",
                    "credit_usd": round(-abs(promo), 6),
                }
            )

    # 2 months ago: settled closed statement (~$85 net)
    y2, m2 = _prev_ym(today.year, today.month, -2)
    ym2 = f"{y2:04d}{m2:02d}"
    dom2 = calendar.monthrange(y2, m2)[1]
    cid2 = "demo-ultra-CREDIT_TYPE_MONTHLY-0001"
    for dnum in range(1, dom2 + 1):
        ds = f"{y2:04d}-{m2:02d}-{dnum:02d}"
        compute_gross = 6.20 if 15 <= dnum <= 25 else 2.90
        mon_gross = 0.35
        disc = 0.05
        promo = min(compute_gross, 10.0) if 16 <= dnum <= 25 else 0.0
        _add_row(ym2, ds, "demo-project", "Compute Engine", True, compute_gross, promo=promo, credit_id=cid2)
        _add_row(ym2, ds, "demo-project", "Cloud Monitoring", False, mon_gross, disc=disc)

    # 1 month ago: $100 AI Ultra drop on day 16 draining through day 24, closing around ~$148 net
    y1, m1 = _prev_ym(today.year, today.month, -1)
    ym1 = f"{y1:04d}{m1:02d}"
    dom1 = calendar.monthrange(y1, m1)[1]
    cid1 = "demo-ultra-CREDIT_TYPE_MONTHLY-0002"
    ultra_left = 100.0
    for dnum in range(1, dom1 + 1):
        ds = f"{y1:04d}-{m1:02d}-{dnum:02d}"
        compute_gross = 14.50 if 16 <= dnum <= 25 else (11.20 if dnum >= 26 else 3.10)
        mon_gross = 0.85 if dnum < 27 else 0.14
        disc = 0.08 if dnum < 27 else 0.02
        net_mon = mon_gross - disc
        if dnum >= 16 and ultra_left > 0:
            take_c = min(ultra_left, compute_gross)
            ultra_left -= take_c
            take_m = min(ultra_left, net_mon)
            ultra_left -= take_m
        else:
            take_c = 0.0
            take_m = 0.0
        _add_row(ym1, ds, "demo-project", "Compute Engine", True, compute_gross, promo=take_c, credit_id=cid1)
        _add_row(ym1, ds, "demo-project", "Cloud Monitoring", False, mon_gross, promo=take_m, disc=disc, credit_id=cid1)
        if dnum in {10, 20, 28}:
            _add_row(ym1, ds, "demo-project", "Networking", False, 1.45)

    # Current open month: resets to $0.00 on day 1
    ym0 = f"{today.year:04d}{today.month:02d}"
    cid0 = "demo-ultra-CREDIT_TYPE_MONTHLY-0003"
    cur_ultra_left = 100.0
    for dnum in range(1, today.day + 1):
        ds = f"{today.year:04d}-{today.month:02d}-{dnum:02d}"
        compute_gross = 2.40 + (dnum % 3) * 0.65
        mon_gross = 0.14
        disc = 0.03
        if dnum >= 16 and cur_ultra_left > 0:
            take_c = min(cur_ultra_left, compute_gross)
            cur_ultra_left -= take_c
            take_m = min(cur_ultra_left, mon_gross - disc)
            cur_ultra_left -= take_m
        else:
            take_c = 0.0
            take_m = 0.0
        _add_row(ym0, ds, "demo-project", "Compute Engine", True, compute_gross, promo=take_c, credit_id=cid0)
        _add_row(ym0, ds, "demo-project", "Cloud Monitoring", False, mon_gross, promo=take_m, disc=disc, credit_id=cid0)
        if dnum % 2 == 1:
            _add_row(ym0, ds, "demo-project", "Cloud Storage", False, 0.18)

    return compute_billing_report(
        usage_rows,
        credit_rows,
        billing_state=st,
        active_project="demo-project",
        scope=scope,
        months=months,
        today_str=today.isoformat(),
        source="demo",
        table_fqn="demo-project.billing_export.gcp_billing_export_v1_DEMO",
    )


def _dashboard_snapshot(cfg: dict[str, Any], include_telemetry: bool = False) -> dict[str, Any]:
    budget = summarize_budget()
    billing = _demo_billing_report() if cfg["demo_mode"] else get_cached_billing_summary(cfg.get("gcp_project") or None)
    amd64_deals = rank_spot_deals(
        provider="gcp",
        arch="x86_64",
        geo_area="all",
        disk_gb=20,
        runtime_minutes=60,
        remaining_budget_usd=None,
        sort_by="value",
        limit=15,
    )["deals"]
    arm64_deals = rank_spot_deals(
        provider="gcp",
        arch="arm64",
        geo_area="all",
        disk_gb=20,
        runtime_minutes=60,
        remaining_budget_usd=None,
        sort_by="value",
        limit=15,
    )["deals"]
    balanced_deals: list[dict[str, Any]] = []
    for idx in range(max(len(amd64_deals), len(arm64_deals))):
        if idx < len(amd64_deals):
            balanced_deals.append(amd64_deals[idx])
        if idx < len(arm64_deals):
            balanced_deals.append(arm64_deals[idx])

    if cfg["demo_mode"]:
        instances = _demo_instances()
        hourly_burn = round(sum(float(i.get("hourly_usd") or 0.0) for i in instances), 4)
        telemetry = _demo_telemetry(instances[0]["name"])
        fleet_telemetry = _demo_fleet_telemetry()
        mode = "demo"
    else:
        try:
            live = list_gcp_instances(project=cfg.get("gcp_project") or None, managed_only=False)
            instances = live["instances"]
            hourly_burn = round(
                sum(float(i.get("hourly_usd") or 0.0) for i in instances if i.get("status") == "RUNNING"),
                4,
            )
            telemetry = {}
            fleet_telemetry = {}
            if include_telemetry and instances:
                fleet_telemetry = query_fleet_ops_telemetry(project=cfg.get("gcp_project") or None)
            mode = "live"
        except Exception as exc:
            instances = []
            hourly_burn = 0.0
            telemetry = {"error": str(exc)}
            fleet_telemetry = {}
            mode = "live_error"

    health_info: dict[str, Any] = {
        "status": "healthy",
        "gcp_apis": ["compute", "logging", "monitoring", "cloudbilling", "bigquery"],
    }
    if mode == "live_error":
        health_info["status"] = "error"
        if telemetry.get("error"):
            health_info["error"] = telemetry["error"]
    elif isinstance(fleet_telemetry, dict) and (fleet_telemetry.get("error") or fleet_telemetry.get("errors")):
        health_info["status"] = "degraded"
        errs = fleet_telemetry.get("errors") or []
        health_info["error"] = fleet_telemetry.get("error") or (errs[0] if errs else "")

    return {
        "connection_mode": mode,
        "config": cfg,
        "fleet": {
            "hourly_burn_usd": hourly_burn,
            "active_vms": len(instances),
            "spot_vms": sum(1 for i in instances if i.get("is_spot") or i.get("provisioning_model") == "SPOT"),
            "standard_vms": sum(1 for i in instances if i.get("provisioning_model") == "STANDARD"),
            "active_runners": sum(1 for i in instances if i.get("managed_by_plugin")),
            "total_vcpu": sum(int(i.get("vcpu") or 0) for i in instances if i.get("status") == "RUNNING"),
            "total_ram_gb": round(sum(float(i.get("ram_gb") or 0.0) for i in instances if i.get("status") == "RUNNING"), 1),
        },
        "budget": budget,
        "billing": billing,
        "health": health_info,
        "providers": list(PROVIDERS.values()),
        "regions": iter_regions(),
        "deals": balanced_deals,
        "os_presets": list(OS_PRESETS.values()),
        "package_presets": PACKAGE_PRESETS,
        "instances": instances,
        "telemetry": telemetry,
        "fleet_telemetry": fleet_telemetry,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _ui_meta(include_entrypoints: bool = False) -> dict[str, Any]:
    meta: dict[str, Any] = {"ui": {"resourceUri": APP_URI}}
    if include_entrypoints:
        meta["com.google.antigravity/ui"] = {
            "entrypoints": [
                {"type": "aux_pane", "title": "Spot Coordinator"},
                {"type": "global", "title": "Spot Coordinator"},
            ]
        }
    return meta


def _tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "spot_dashboard",
            "description": "Open the interactive Spot Instance Coordinator UI (Live GCP by default when gcloud is configured) and return fleet, native SSH, observability, and Spot deal state.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "geo_area": {"type": "string", "description": "Optional geo-area filter."},
                    "include_telemetry": {"type": "boolean", "default": False, "description": "Fetch Cloud Ops telemetry inline (slower)."},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(include_entrypoints=True),
        },
        {
            "name": "spot_find_deals",
            "description": "Find and rank Spot VM deals across architectures (arm64, x86_64/amd64), 1-64+ vCPU shapes, ISA features (avx512, no_avx512, sve2), DDR4/DDR5 RAM, regions, and optional live regional quota checks.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": {"type": "string", "enum": ["gcp", "macos_cloud", "macos_aws", "aws", "azure", "oci", "hetzner"], "default": "gcp"},
                    "arch": {"type": "string", "enum": ["all", "arm64", "x86_64", "amd64", "x86", "aarch64"], "default": "all"},
                    "geo_area": {"type": "string", "default": "all"},
                    "region": {"type": "string"},
                    "min_vcpu": {"type": "integer", "minimum": 1, "default": 1},
                    "max_vcpu": {"type": "integer", "minimum": 1},
                    "min_ram_gb": {"type": "number", "minimum": 0.5, "default": 1.0},
                    "disk_gb": {"type": "integer", "minimum": 10, "default": 20},
                    "disk_type": {"type": "string", "enum": ["hyperdisk-balanced", "pd-balanced", "pd-ssd", "pd-standard"]},
                    "series_filter": {"type": "array", "items": {"type": "string"}},
                    "required_isa": {"type": "array", "items": {"type": "string"}},
                    "excluded_isa": {"type": "array", "items": {"type": "string"}},
                    "ram_type": {"type": "string", "enum": ["all", "ddr4", "ddr5"]},
                    "max_hourly_usd": {"type": "number", "minimum": 0.001},
                    "runtime_minutes": {"type": "integer", "minimum": 0, "maximum": 1440, "default": 60},
                    "check_quotas": {"type": "boolean", "default": False},
                    "filter_quota_exceeded": {"type": "boolean", "default": True},
                    "sort_by": {"type": "string", "enum": ["value", "cheapest", "performance"], "default": "value"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                    "instance_requirements": _INSTANCE_REQUIREMENTS_SCHEMA,
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_os_catalog",
            "description": "List supported OS images, package bundles, machine series (including ISA & DDR4/DDR5), geo-areas, and multi-cloud Spot providers.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "spot_launch_instance",
            "description": "Preview (confirm=false) or launch (confirm=true) a GCP Spot VM with native sshd setup, optional Rust build-farm toolchain provisioning, provision_script hook, SSH alias sync/verification, readiness polling, and TTL or idle watchdog.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "GCE lowercase instance name."},
                    "machine_type": {"type": "string", "description": "Optional when instance_requirements is provided (defaults to e2-small otherwise)."},
                    "region": {"type": "string", "default": "us-central1"},
                    "zone": {"type": "string"},
                    "os_preset": {"type": "string", "enum": sorted(OS_PRESETS), "default": "ubuntu-2404-lts"},
                    "disk_gb": {"type": "integer", "minimum": 10, "maximum": 4096, "default": 20},
                    "disk_type": {"type": "string", "enum": ["hyperdisk-balanced", "pd-balanced", "pd-ssd", "pd-standard"]},
                    "package_bundles": {"type": "array", "items": {"type": "string", "enum": sorted(PACKAGE_PRESETS)}},
                    "packages": {"type": "array", "items": {"type": "string"}},
                    "network_tier": {"type": "string", "enum": ["STANDARD", "PREMIUM"], "default": "STANDARD"},
                    "access_mode": {"type": "string", "enum": ["external", "iap"], "default": "external"},
                    "max_runtime_minutes": {"type": ["integer", "null"], "minimum": 0, "maximum": 1440, "default": 0},
                    "idle_shutdown_minutes": {"type": ["integer", "null"], "minimum": 0, "default": 30},
                    "floor": {"type": "boolean", "default": False, "description": "Mark as always-on floor host exempt from TTL, idle watchdog, and queue-scale culls."},
                    "pinned": {"type": "boolean", "default": False, "description": "Pin host in registry so idle scaling will not evict it."},
                    "idle_guard_paths": {"type": "array", "items": {"type": "string"}},
                    "idle_guard_command": {"type": "string"},
                    "build_farm_config": {
                        "type": "object",
                        "description": "Build-farm provisioning config (rust_toolchain, extra_toolchains, rust_components, nightly_components, rust_targets, cargo_tools, use_mold, tmpfs_build_dir, tmpfs_size_gb, tmpfs_ram_pct, install_rar, docker_images, sccache_nvme, sccache_dir, sccache_gcs_bucket, build_user).",
                    },
                    "provision_script": {"type": "string", "description": "Inline bash script run as the build user after base bootstrap & toolchain install, before writing .farm-ready."},
                    "provision_script_path": {"type": "string", "description": "Local file path to a post-bootstrap provision script run as the build user."},
                    "sccache_nvme": {
                        "type": "boolean",
                        "default": False,
                        "description": "Attach a Local NVMe SSD (via -lssd shape or --local-ssd=interface=NVME, with auto-deleted pd-ssd/hyperdisk scratch disk fallback), format/mount at sccache_dir every boot, configure SCCACHE_DIR/SCCACHE_CACHE_SIZE (keeping GCS L2 if set), and record in hosts.json.",
                    },
                    "sccache_dir": {
                        "type": "string",
                        "default": "/mnt/sccache",
                        "description": "Mount point and SCCACHE_DIR path when sccache_nvme is enabled.",
                    },
                    "sccache_nvme_size_gb": {
                        "type": "integer",
                        "minimum": 10,
                        "maximum": 4096,
                        "default": 100,
                        "description": "Fallback scratch disk size in GB when Local SSD (375 GiB) is not offered for the chosen shape/zone.",
                    },
                    "install_ops_agent": {"type": "boolean", "default": True},
                    "ops_agent_interval_seconds": {"type": "integer", "minimum": 10, "maximum": 300, "default": 120, "description": "Ops Agent hostmetrics collection interval in seconds (default 120s to minimize Monitoring ingestion volume)."},
                    "configure_native_sshd": {"type": "boolean", "default": True},
                    "sshd_config": _SSHD_CONFIG_SCHEMA,
                    "instance_requirements": _INSTANCE_REQUIREMENTS_SCHEMA,
                    "github_runner": _GITHUB_RUNNER_SCHEMA,
                    "service_account": {"type": "string"},
                    "scopes": {"type": "array", "items": {"type": "string"}},
                    "startup_script": {"type": "string"},
                    "startup_script_path": {"type": "string"},
                    "shutdown_script": {"type": "string"},
                    "shutdown_script_path": {"type": "string"},
                    "extra_ssh_keys": {"type": "array", "items": {"type": "string"}},
                    "ssh_alias_prefix": {"type": "string", "default": "spot-"},
                    "ssh_aliases": {"type": "array", "items": {"type": "string"}, "description": "Optional SSH Host aliases (defaults to ['<prefix><name>', '<name>'])."},
                    "verify_ssh": {"type": "boolean", "default": False, "description": "Sync ~/.ssh/config and verify SSH login after confirm=true launch."},
                    "wait_until_ready": {"type": "boolean", "default": False, "description": "Poll SSH and ~/.farm-ready until provisioning completes on confirm=true launch."},
                    "ready_timeout_seconds": {"type": "integer", "minimum": 30, "maximum": 1800, "default": 420},
                    "extra_labels": {"type": "object", "additionalProperties": {"type": "string"}},
                    "custom_metadata": {"type": "object", "additionalProperties": {"type": "string"}},
                    "check_quota": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_instances",
            "description": "List active Spot instances and identify which VMs are managed by this plugin.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "managed_only": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_ssh_config",
            "description": "Generate ready-to-use OpenSSH config (`Host <prefix><name> <name>`), sync all active VMs into ~/.ssh/config.d/spot-instance.conf, clean stale known_hosts entries, and optionally verify SSH connectivity.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "zone": {"type": "string"},
                    "host_ip": {"type": "string"},
                    "mode": {"type": "string", "enum": ["auto", "direct", "iap"], "default": "auto"},
                    "ssh_user": {"type": "string"},
                    "ssh_alias_prefix": {"type": "string", "default": "spot-"},
                    "ssh_aliases": {"type": "array", "items": {"type": "string"}},
                    "identity_file": {"type": "string", "description": "Optional explicit SSH private key path."},
                    "write_config": {"type": "boolean", "default": False},
                    "sync_all": {"type": "boolean", "default": False},
                    "verify_ssh": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_configure_sshd",
            "description": "Preview (confirm=false) or dynamically apply /etc/ssh/sshd_config.d/99-spot-native.conf and authorized_keys across running Spot VMs (validated with sshd -t before reload) and sync ~/.ssh/config.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "targets": {
                        "oneOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        ],
                        "default": "all",
                    },
                    "zone": {"type": "string"},
                    "ssh_user": {"type": "string"},
                    "sshd_config": _SSHD_CONFIG_SCHEMA,
                    "extra_public_keys": {"type": "array", "items": {"type": "string"}},
                    "include_local_keys": {"type": "boolean", "default": True},
                    "disable_oslogin": {"type": "boolean", "default": False},
                    "sync_local_ssh_config": {"type": "boolean", "default": True},
                    "project": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_ssh_exec",
            "description": "Preview (confirm=false) or execute (confirm=true) a shell command across running Spot VMs via direct SSH (trying candidate keys) or gcloud compute ssh fallback.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "targets": {
                        "oneOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        ],
                        "description": "Target VM name, list of VM names, or 'all'.",
                    },
                    "command": {"type": "string", "description": "Shell command to run on target VM(s)."},
                    "zone": {"type": "string"},
                    "ssh_user": {"type": "string"},
                    "identity_file": {"type": "string"},
                    "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 600, "default": 120},
                    "project": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "required": ["targets", "command"],
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_terminate",
            "description": "Preview (confirm=false) or delete (confirm=true) plugin-managed, prefix-authorized, or Spot VMs in parallel, with optional graceful GitHub Actions runner draining and deregistration.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "names": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "zone": {"type": "string"},
                    "allow_prefixes": {"type": "array", "items": {"type": "string"}},
                    "allow_spot": {"type": "boolean", "default": True},
                    "wait": {"type": "boolean", "default": False, "description": "Wait synchronously for GCE zone deletion to finish (default false initiates non-blocking GCE REST delete)."},
                    "project": {"type": "string"},
                    "deregister_github_runners": {"type": "boolean", "default": False, "description": "Also drain and deregister matching organization GitHub Actions runners before and after VM deletion."},
                    "github_org": {"type": "string", "description": "GitHub organization slug required when deregister_github_runners=true."},
                    "github_host": {"type": "string", "description": "Optional GitHub Enterprise Server hostname passed to gh api --hostname (defaults to github.com / GH_HOST)."},
                    "drain_timeout_seconds": {"type": "integer", "minimum": 0, "default": 0, "description": "Seconds to wait for busy matched online runners to become idle before deleting."},
                    "force_deregister_busy": {"type": "boolean", "default": False, "description": "Also deregister matched runners and delete VMs that remain busy after draining."},
                    "confirm": {"type": "boolean", "default": False},
                },
                "required": ["names"],
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_sweep_disks",
            "description": "List (confirm=false) or delete (confirm=true) unattached orphan GCE disks matching plugin labels or name_prefix.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "zone": {"type": "string"},
                    "name_prefix": {"type": "string", "default": "spot-"},
                    "include_all_unattached": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_ops_telemetry",
            "description": "Query GCP Monitoring (CPU, Load, Memory, Swap, Disk Filesystems, Disk I/O, IOPS, Network), Cloud Logging, serial bootstrap logs, or run an on-demand SSH Live Probe across running VMs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "instance_name": {"type": "string", "default": "all"},
                    "zone": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                    "window_minutes": {"type": "integer", "minimum": 5, "maximum": 360, "default": 30},
                    "live_probe": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_budget",
            "description": "Inspect passive Spot spend telemetry and GCP BigQuery billing breakdowns (daily/weekly/monthly statements, Google AI Ultra & rollover credit drain, and statement payment status).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "status",
                            "set_limit",
                            "set_unlimited",
                            "reset_accrued",
                            "billing_report",
                            "mark_statement_paid",
                            "mark_statement_unpaid",
                            "update_billing_settings",
                            "upsert_credit",
                            "delete_credit",
                        ],
                        "default": "status",
                    },
                    "total_budget_limit_usd": {"type": "number", "minimum": 0.1},
                    "hourly_burn_cap_usd": {"type": ["number", "null"], "minimum": 0},
                    "unlimited": {"type": "boolean"},
                    "scope": {"type": "string", "enum": ["all", "project", "compute"], "default": "all"},
                    "months": {"type": "integer", "minimum": 1, "maximum": 24, "default": 6},
                    "force_refresh": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                    "invoice_month": {"type": "string"},
                    "paid_date": {"type": "string"},
                    "billing_export_table": {"type": "string"},
                    "billing_timezone": {"type": "string"},
                    "ai_ultra_enabled": {"type": "boolean"},
                    "ai_ultra_monthly_usd": {"type": "number", "minimum": 0},
                    "ai_ultra_grant_day": {"type": ["integer", "null"], "minimum": 1, "maximum": 28},
                    "ai_ultra_rollover_enabled": {"type": "boolean"},
                    "autopay_day": {"type": "integer", "minimum": 0, "maximum": 28},
                    "manual_credits": {"type": "array", "items": {"type": "object"}},
                    "credit": {"type": "object"},
                    "credit_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_configure",
            "description": "Configure Live GCP vs Demo Mode, default GCP project, geo-area, region, hook_mode (enforce/warn/off), and allowed_name_prefixes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "demo_mode": {"type": "boolean"},
                    "gcp_project": {"type": "string"},
                    "default_geo_area": {"type": "string"},
                    "default_region": {"type": "string"},
                    "hook_mode": {"type": "string", "enum": ["enforce", "warn", "off"]},
                    "allowed_name_prefixes": {"type": "array", "items": {"type": "string"}},
                    "host_registry_path": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "spot_host_registry",
            "description": "Read, synchronize (with readiness/ISA/rustc SSH probe and terminated host pruning), mark_ready, pin, unpin, floor, or unfloor the live Spot host registry (~/.spot-fleet/hosts.json).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "sync", "mark_ready", "pin", "unpin", "floor", "unfloor"], "default": "sync"},
                    "name": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "probe_readiness": {"type": "boolean", "default": True},
                    "registry_path": {"type": "string"},
                    "project": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_scale_queue",
            "description": "Evaluate queue depth, active scheduler tokens, and idle minutes to scale Spot capacity up or down while protecting floor, pinned, and busy hosts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "queued_jobs": {"type": "integer", "minimum": 0, "default": 0},
                    "active_tokens": {"type": "integer", "minimum": 0, "default": 0},
                    "idle_minutes": {"type": "integer", "minimum": 0, "default": 0},
                    "arch": {"type": "string", "enum": ["arm64", "x86_64", "all"], "default": "arm64"},
                    "min_hosts": {"type": "integer", "minimum": 0, "default": 0},
                    "max_hosts": {"type": "integer", "minimum": 1, "default": 8},
                    "scale_up_threshold": {"type": "integer", "minimum": 1, "default": 1},
                    "scale_down_idle_minutes": {"type": "integer", "minimum": 1, "default": 30},
                    "machine_type": {"type": "string"},
                    "region": {"type": "string", "default": "us-central1"},
                    "instance_requirements": _INSTANCE_REQUIREMENTS_SCHEMA,
                    "github_runner": _GITHUB_RUNNER_SCHEMA,
                    "sccache_nvme": {"type": "boolean", "default": False},
                    "sccache_dir": {"type": "string", "default": "/mnt/sccache"},
                    "sccache_nvme_size_gb": {"type": "integer", "minimum": 10, "maximum": 4096, "default": 100},
                    "build_farm_config": {"type": "object"},
                    "provision_script": {"type": "string"},
                    "provision_script_path": {"type": "string"},
                    "ssh_aliases": {"type": "array", "items": {"type": "string"}},
                    "floor": {"type": "boolean", "default": False},
                    "registry_path": {"type": "string"},
                    "project": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_install_ops_agent",
            "description": "Preview (confirm=false) or install/configure google-cloud-ops-agent (120s hostmetrics by default) in parallel over SSH on running Spot VMs after checking scopes and IAM.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "targets": {
                        "oneOf": [
                            {"type": "string", "enum": ["all"]},
                            {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        ],
                        "default": "all",
                    },
                    "zone": {"type": "string"},
                    "project": {"type": "string"},
                    "collection_interval_seconds": {"type": "integer", "minimum": 10, "maximum": 300, "default": 120},
                    "ssh_user": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
        {
            "name": "spot_launch_farm_pair",
            "description": "Preview (confirm=false) or concurrently launch (confirm=true) a matched ARM64 + x86_64 Spot build-farm pair with shared toolchain, NVMe sccache, SSH aliases, and readiness gating.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "arm_config": {"type": "object", "description": "Optional per-host overrides for the ARM64 VM (name, machine_type, region, zone, floor, etc.)."},
                    "x86_config": {"type": "object", "description": "Optional per-host overrides for the x86_64 VM (name, machine_type, region, zone, floor, etc.)."},
                    "region": {"type": "string", "default": "us-central1"},
                    "build_farm_config": {"type": "object"},
                    "provision_script": {"type": "string"},
                    "provision_script_path": {"type": "string"},
                    "package_bundles": {
                        "type": "array",
                        "items": {"type": "string", "enum": sorted(PACKAGE_PRESETS)},
                        "default": ["rust-farm"],
                    },
                    "install_ops_agent": {"type": "boolean", "default": True},
                    "sccache_nvme": {"type": "boolean", "default": True},
                    "verify_ssh": {"type": "boolean", "default": True},
                    "wait_until_ready": {"type": "boolean", "default": True},
                    "ready_timeout_seconds": {"type": "integer", "minimum": 30, "maximum": 1800, "default": 420},
                    "max_runtime_minutes": {"type": "integer", "minimum": 0, "maximum": 1440, "default": 0},
                    "idle_shutdown_minutes": {"type": "integer", "minimum": 0, "default": 30},
                    "floor": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                    "confirm": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
            "_meta": _ui_meta(),
        },
    ]


def _handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    cfg = _load_config()
    if name == "spot_dashboard":
        snap = _dashboard_snapshot(cfg, include_telemetry=bool(args.get("include_telemetry", False)))
        return {
            "content": [{"type": "text", "text": json.dumps(snap, indent=2)}],
            "structuredContent": snap,
        }

    if name == "spot_find_deals":
        check_quotas = bool(args.get("check_quotas", False))
        filter_exceeded = bool(args.get("filter_quota_exceeded", True))
        req_limit = int(args.get("limit", 20))
        fetch_limit = min(200, max(req_limit * 5, 100)) if (check_quotas and filter_exceeded and not cfg["demo_mode"]) else req_limit
        res = rank_spot_deals(
            provider=str(args.get("provider", "gcp")),
            arch=str(args.get("arch", "all")),
            geo_area=str(args.get("geo_area", "all")),
            region=args.get("region"),
            min_vcpu=int(args.get("min_vcpu", 1)),
            max_vcpu=int(args["max_vcpu"]) if args.get("max_vcpu") is not None else None,
            min_ram_gb=float(args.get("min_ram_gb", 1.0)),
            disk_gb=int(args.get("disk_gb", 20)),
            disk_type=args.get("disk_type"),
            series_filter=args.get("series_filter"),
            required_isa=args.get("required_isa"),
            excluded_isa=args.get("excluded_isa"),
            ram_type=args.get("ram_type"),
            max_hourly_usd=float(args["max_hourly_usd"]) if args.get("max_hourly_usd") is not None else None,
            runtime_minutes=int(args["runtime_minutes"]) if args.get("runtime_minutes") is not None else 60,
            remaining_budget_usd=None,
            sort_by=str(args.get("sort_by", "value")),
            limit=fetch_limit,
            instance_requirements=args.get("instance_requirements"),
        )
        if check_quotas and not cfg["demo_mode"] and res.get("deals"):
            checked = annotate_or_filter_deals_by_quota(
                res["deals"],
                project=cfg.get("gcp_project") or None,
                filter_exceeded=filter_exceeded,
            )
            res["deals"] = checked[:req_limit]
            res["quota_checked"] = True
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_os_catalog":
        res = {
            "providers": list(PROVIDERS.values()),
            "geo_areas": {k: {"label": v["label"], "regions": list(v["regions"].keys())} for k, v in GEO_AREAS.items()},
            "series": {
                k: {
                    "arch": v["arch"],
                    "cpu_family": v["cpu_family"],
                    "ram_type": v["ram_type"],
                    "isa_features": v["isa_features"],
                    "disk_types": v["disk_types"],
                }
                for k, v in SERIES_CATALOG.items()
            },
            "os_presets": list(OS_PRESETS.values()),
            "package_presets": PACKAGE_PRESETS,
            "macos_runners": MACOS_RUNNERS_CATALOG,
        }
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_launch_instance":
        confirm = bool(args.get("confirm", False))
        if confirm and cfg["demo_mode"]:
            raise RuntimeError("Demo Mode is active. Run spot_configure(demo_mode=false) before live VM creation, or use confirm=false for a dry-run preview.")
        res = launch_gcp_spot_instance(
            name=str(args["name"]),
            machine_type=args.get("machine_type"),
            region=str(args.get("region", cfg["default_region"])),
            zone=args.get("zone"),
            os_preset=str(args.get("os_preset", "ubuntu-2404-lts")),
            disk_gb=int(args.get("disk_gb", 20)),
            disk_type=args.get("disk_type"),
            package_bundles=args.get("package_bundles"),
            packages=args.get("packages"),
            network_tier=str(args.get("network_tier", "STANDARD")),
            access_mode=str(args.get("access_mode", "external")),
            max_runtime_minutes=args.get("max_runtime_minutes", 0),
            idle_shutdown_minutes=args.get("idle_shutdown_minutes"),
            idle_guard_paths=args.get("idle_guard_paths"),
            idle_guard_command=args.get("idle_guard_command"),
            build_farm_config=args.get("build_farm_config"),
            provision_script=args.get("provision_script"),
            provision_script_path=args.get("provision_script_path"),
            floor=bool(args.get("floor", False)),
            pinned=bool(args.get("pinned", False)),
            sccache_nvme=bool(args.get("sccache_nvme", False)),
            sccache_dir=str(args.get("sccache_dir") or "/mnt/sccache"),
            sccache_nvme_size_gb=int(args.get("sccache_nvme_size_gb", 100)),
            install_ops_agent=bool(args.get("install_ops_agent", True)),
            ops_agent_interval_seconds=int(args.get("ops_agent_interval_seconds", 120)),
            configure_native_sshd=bool(args.get("configure_native_sshd", True)),
            sshd_config=args.get("sshd_config"),
            instance_requirements=args.get("instance_requirements"),
            github_runner=args.get("github_runner"),
            service_account=args.get("service_account"),
            scopes=args.get("scopes"),
            startup_script=args.get("startup_script"),
            startup_script_path=args.get("startup_script_path"),
            shutdown_script=args.get("shutdown_script"),
            shutdown_script_path=args.get("shutdown_script_path"),
            extra_ssh_keys=args.get("extra_ssh_keys"),
            ssh_alias_prefix=str(args.get("ssh_alias_prefix", "spot-")),
            ssh_aliases=args.get("ssh_aliases"),
            verify_ssh=bool(args.get("verify_ssh", False)),
            wait_until_ready=bool(args.get("wait_until_ready", False)),
            ready_timeout_seconds=int(args.get("ready_timeout_seconds", 420)),
            extra_labels=args.get("extra_labels"),
            custom_metadata=args.get("custom_metadata"),
            check_quota=bool(args.get("check_quota", False)),
            project=args.get("project") or (cfg["gcp_project"] or None),
            confirm=confirm,
        )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_instances":
        if cfg["demo_mode"]:
            inst = _demo_instances()
            if args.get("managed_only"):
                inst = [i for i in inst if i["managed_by_plugin"]]
            res = {"project": "demo-project", "count": len(inst), "instances": inst, "budget": summarize_budget()}
        else:
            res = list_gcp_instances(
                project=args.get("project") or (cfg["gcp_project"] or None),
                managed_only=bool(args.get("managed_only", False)),
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_ssh_config":
        if bool(args.get("sync_all", False)) or (str(args.get("name") or "").strip().lower() == "all" and bool(args.get("write_config", False))):
            res = sync_all_ssh_configs(
                project=args.get("project") or (cfg["gcp_project"] or None),
                ssh_user=args.get("ssh_user"),
                ssh_alias_prefix=str(args.get("ssh_alias_prefix", "spot-")),
                ssh_aliases=args.get("ssh_aliases"),
                identity_file=args.get("identity_file"),
                demo_instances=_demo_instances() if cfg["demo_mode"] else None,
            )
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}
        vm_name = str(args.get("name") or "").strip()
        if not vm_name:
            raise ValueError("name is required unless sync_all=true")
        if cfg["demo_mode"] and not args.get("host_ip") and not args.get("verify_ssh"):
            demo_match = next((i for i in _demo_instances() if i["name"] == vm_name), None)
            host_ip = demo_match["external_ip"] if demo_match else "34.170.0.101"
            zone_val = args.get("zone") or (demo_match["zone"] if demo_match else "us-central1-a")
        else:
            host_ip = args.get("host_ip")
            zone_val = args.get("zone")
        res = generate_ssh_config(
            name=vm_name,
            zone=zone_val,
            host_ip=host_ip,
            mode=str(args.get("mode", "auto")),
            ssh_user=args.get("ssh_user"),
            ssh_alias_prefix=str(args.get("ssh_alias_prefix", "spot-")),
            ssh_aliases=args.get("ssh_aliases"),
            identity_file=args.get("identity_file"),
            write_config=bool(args.get("write_config", False)),
            verify_ssh=bool(args.get("verify_ssh", False)),
            project=args.get("project") or (cfg["gcp_project"] or None),
        )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_configure_sshd":
        confirm = bool(args.get("confirm", False))
        if confirm and cfg["demo_mode"]:
            raise RuntimeError("Demo Mode is active. Switch to Live GCP before applying sshd changes to live VMs, or use confirm=false to preview.")
        if cfg["demo_mode"]:
            demo_vms = _demo_instances()
            raw_targets = args.get("targets", "all")
            if raw_targets != "all":
                wanted = set(raw_targets if isinstance(raw_targets, list) else [raw_targets])
                demo_vms = [v for v in demo_vms if v["name"] in wanted]
            dropin_text = render_sshd_dropin(args.get("sshd_config"))
            include_local = bool(args.get("include_local_keys", True))
            extra_keys = args.get("extra_public_keys")
            pubkeys = collect_local_public_keys(extra_ssh_keys=extra_keys, create_plugin_key=False) if include_local else (extra_keys or [])
            res = {
                "status": "dry_run",
                "confirm": False,
                "project": "demo-project",
                "dropin_path": "/etc/ssh/sshd_config.d/99-spot-native.conf",
                "dropin_content": dropin_text,
                "public_key_count": len(pubkeys),
                "disable_oslogin": bool(args.get("disable_oslogin", False)),
                "sync_local_ssh_config": bool(args.get("sync_local_ssh_config", True)),
                "target_count": len(demo_vms),
                "targets": [
                    {"name": v["name"], "zone": v["zone"], "external_ip": v["external_ip"], "arch": v["arch"], "readiness": "ready", "skipped_reason": None}
                    for v in demo_vms
                ],
                "message": "Pass confirm=True in Live GCP mode to apply 99-spot-native.conf and reload sshd.",
            }
        else:
            res = configure_sshd_on_instances(
                targets=args.get("targets", "all"),
                zone=args.get("zone"),
                ssh_user=args.get("ssh_user"),
                sshd_config=args.get("sshd_config"),
                extra_public_keys=args.get("extra_public_keys"),
                include_local_keys=bool(args.get("include_local_keys", True)),
                disable_oslogin=bool(args.get("disable_oslogin", False)),
                sync_local_ssh_config=bool(args.get("sync_local_ssh_config", True)),
                project=args.get("project") or (cfg["gcp_project"] or None),
                confirm=confirm,
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_ssh_exec":
        confirm = bool(args.get("confirm", False))
        if confirm and cfg["demo_mode"]:
            raise RuntimeError("Demo Mode is active. Run spot_configure(demo_mode=false) before live SSH command execution.")
        if cfg["demo_mode"]:
            res = {
                "status": "dry_run",
                "confirm": False,
                "project": "demo-project",
                "command": str(args["command"]),
                "target_count": 2,
                "targets": [{"name": v["name"], "zone": v["zone"], "external_ip": v["external_ip"]} for v in _demo_instances()],
            }
        else:
            res = ssh_exec_on_instances(
                targets=args["targets"],
                command=str(args["command"]),
                zone=args.get("zone"),
                ssh_user=args.get("ssh_user"),
                identity_file=args.get("identity_file"),
                timeout_seconds=int(args.get("timeout_seconds", 120)),
                project=args.get("project") or (cfg["gcp_project"] or None),
                confirm=confirm,
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_terminate":
        confirm = bool(args.get("confirm", False))
        deregister_gh = bool(args.get("deregister_github_runners", False))
        gh_org = args.get("github_org")
        gh_host = args.get("github_host")
        if confirm and cfg["demo_mode"]:
            raise RuntimeError("Demo Mode is active. Run spot_configure(demo_mode=false) before live termination.")
        if cfg["demo_mode"]:
            eff_org = (str(gh_org or "")).strip()
            eff_host = (str(gh_host or "")).strip()
            if deregister_gh and (not eff_org or not GITHUB_ORG_RE.match(eff_org)):
                raise ValueError(
                    "github_org is required and must be a valid GitHub organization slug when deregister_github_runners=True"
                    if not eff_org
                    else f"Invalid GitHub organization name: '{eff_org}'"
                )
            if deregister_gh and eff_host and not GITHUB_HOST_RE.match(eff_host):
                raise ValueError(f"Invalid GitHub hostname: '{eff_host}'")
            demo_by_name = {vm["name"]: vm for vm in _demo_instances()}
            targets = []
            already_gone = []
            for raw_name in args["names"]:
                nm = str(raw_name)
                vm = demo_by_name.get(nm)
                if vm:
                    targets.append({"name": vm["name"], "zone": vm["zone"], "ip": vm.get("external_ip", "")})
                else:
                    already_gone.append(nm)
            res: dict[str, Any] = {
                "status": "dry_run",
                "confirm": False,
                "project": "demo-project",
                "targets": targets,
                "already_gone": already_gone,
                "message": "Demo Mode preview: pass confirm=true after disabling Demo Mode to delete Spot instances.",
            }
            if deregister_gh:
                cleanup_preview: dict[str, Any] = {
                    "org": eff_org,
                    "dry_run": True,
                    "matched": [
                        {"id": 100 + idx, "name": f"{t['name']}-1", "status": "online", "busy": False, "vm": t["name"]}
                        for idx, t in enumerate(targets, start=1)
                    ],
                    "deregistered": [],
                    "skipped_busy": [],
                    "skipped_busy_vms": [],
                    "errors": [],
                }
                if eff_host:
                    cleanup_preview["host"] = eff_host
                res["github_runner_cleanup"] = cleanup_preview
        else:
            allow_prefixes = args.get("allow_prefixes")
            if allow_prefixes is None and cfg.get("allowed_name_prefixes"):
                allow_prefixes = cfg["allowed_name_prefixes"]
            res = terminate_gcp_spot_instances(
                names=[str(n) for n in args["names"]],
                zone=args.get("zone"),
                allow_prefixes=allow_prefixes,
                allow_spot=bool(args.get("allow_spot", True)),
                wait=bool(args.get("wait", False)),
                project=args.get("project") or (cfg["gcp_project"] or None),
                deregister_github_runners=deregister_gh,
                github_org=gh_org,
                github_host=gh_host,
                drain_timeout_seconds=int(args.get("drain_timeout_seconds", 0)),
                force_deregister_busy=bool(args.get("force_deregister_busy", False)),
                confirm=confirm,
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_sweep_disks":
        confirm = bool(args.get("confirm", False))
        if cfg["demo_mode"]:
            res = {"status": "dry_run", "confirm": False, "project": "demo-project", "count": 0, "orphan_disks": []}
        else:
            res = sweep_orphan_disks(
                project=args.get("project") or (cfg["gcp_project"] or None),
                zone=args.get("zone"),
                name_prefix=str(args.get("name_prefix", "spot-")),
                include_all_unattached=bool(args.get("include_all_unattached", False)),
                confirm=confirm,
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_ops_telemetry":
        target = str(args.get("instance_name") or "all").strip()
        win = int(args.get("window_minutes", 30))
        if bool(args.get("live_probe", False)):
            probe_targets = "all" if not target or target == "all" else [target]
            if cfg["demo_mode"]:
                res = _demo_live_probe(probe_targets)
            else:
                res = probe_instances_live(
                    targets=probe_targets,
                    zone=args.get("zone"),
                    project=args.get("project") or (cfg["gcp_project"] or None),
                )
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}
        if not target or target == "all":
            res = _demo_fleet_telemetry(window_minutes=win) if cfg["demo_mode"] else query_fleet_ops_telemetry(project=args.get("project") or (cfg["gcp_project"] or None), window_minutes=win)
        elif cfg["demo_mode"]:
            res = _demo_telemetry(target, window_minutes=win)
        else:
            res = query_gcp_ops_telemetry(
                instance_name=target,
                zone=args.get("zone"),
                limit=int(args.get("limit", 20)),
                window_minutes=win,
                project=args.get("project") or (cfg["gcp_project"] or None),
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_budget":
        action = str(args.get("action", "status"))
        scope = str(args.get("scope", "all"))
        months = int(args.get("months", 6))
        proj = args.get("project") or (cfg["gcp_project"] or None)
        force_refresh = bool(args.get("force_refresh", False))

        def _current_billing_report(*, force: bool = False) -> dict[str, Any]:
            if cfg["demo_mode"]:
                return _demo_billing_report(scope=scope, months=months)
            return query_gcp_billing_report(project=proj, scope=scope, months=months, force_refresh=force)

        if action == "billing_report":
            res = _current_billing_report(force=force_refresh)
        elif action in {"mark_statement_paid", "mark_statement_unpaid"}:
            set_statement_payment(
                str(args.get("invoice_month") or ""),
                paid=(action == "mark_statement_paid"),
                paid_date=args.get("paid_date"),
            )
            res = _current_billing_report(force=False)
        elif action == "update_billing_settings":
            grant_arg_present = "ai_ultra_grant_day" in args
            grant_val = args.get("ai_ultra_grant_day")
            update_billing_settings(
                billing_export_table=args.get("billing_export_table"),
                billing_timezone=args.get("billing_timezone"),
                ai_ultra_enabled=args.get("ai_ultra_enabled"),
                ai_ultra_monthly_usd=float(args["ai_ultra_monthly_usd"]) if args.get("ai_ultra_monthly_usd") is not None else None,
                ai_ultra_grant_day=int(grant_val) if grant_val is not None else None,
                clear_grant_day=bool(grant_arg_present and grant_val is None),
                ai_ultra_rollover_enabled=args.get("ai_ultra_rollover_enabled"),
                autopay_day=int(args["autopay_day"]) if args.get("autopay_day") is not None else None,
                manual_credits=args.get("manual_credits"),
            )
            res = _current_billing_report(force=bool(args.get("billing_export_table") is not None or args.get("billing_timezone") is not None))
        elif action == "upsert_credit":
            upsert_manual_credit(args.get("credit") or {})
            res = _current_billing_report(force=False)
        elif action == "delete_credit":
            delete_manual_credit(str(args.get("credit_id") or ""))
            res = _current_billing_report(force=False)
        else:
            res = manage_budget(
                action=action,
                total_budget_limit_usd=float(args["total_budget_limit_usd"]) if args.get("total_budget_limit_usd") is not None else None,
                hourly_burn_cap_usd=float(args["hourly_burn_cap_usd"]) if args.get("hourly_burn_cap_usd") is not None else None,
                unlimited=args.get("unlimited"),
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_configure":
        stored = _read_json(data_dir() / "config.json", {})
        if not isinstance(stored, dict):
            stored = {}
        for key in ("demo_mode", "gcp_project", "default_geo_area", "default_region", "hook_mode", "allowed_name_prefixes", "host_registry_path"):
            if key in args and args[key] is not None:
                stored[key] = args[key]
        _write_json_atomic(data_dir() / "config.json", stored)
        new_cfg = _load_config()
        return {"content": [{"type": "text", "text": json.dumps(new_cfg, indent=2)}], "structuredContent": new_cfg}

    if name == "spot_host_registry":
        action = str(args.get("action", "sync"))
        reg_path = args.get("registry_path")
        if action == "read":
            res = read_host_registry(reg_path)
        elif action == "sync":
            res = sync_host_registry(
                project=args.get("project") or (cfg["gcp_project"] or None),
                registry_path=reg_path,
                probe_readiness=bool(args.get("probe_readiness", True)),
                demo_instances=_demo_instances() if cfg["demo_mode"] else None,
            )
        elif action in {"mark_ready", "pin", "unpin", "floor", "unfloor"}:
            target_name = str(args.get("name") or "").strip()
            if not target_name:
                raise ValueError(f"name is required for action '{action}'")
            res = update_host_registry_entry(
                target_name,
                ready=True if action == "mark_ready" else None,
                pinned=(True if action in {"pin", "floor"} else (False if action == "unpin" else None)),
                floor=(True if action == "floor" else (False if action == "unfloor" else None)),
                tags=args.get("tags"),
                registry_path=reg_path,
            )
        else:
            raise ValueError(f"Unsupported host registry action '{action}'")
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_scale_queue":
        res = evaluate_queue_scaling(
            queued_jobs=int(args.get("queued_jobs", 0)),
            active_tokens=int(args.get("active_tokens", 0)),
            idle_minutes=int(args.get("idle_minutes", 0)),
            arch=str(args.get("arch", "arm64")),
            min_hosts=int(args.get("min_hosts", 0)),
            max_hosts=int(args.get("max_hosts", 8)),
            scale_up_threshold=int(args.get("scale_up_threshold", 1)),
            scale_down_idle_minutes=int(args.get("scale_down_idle_minutes", 30)),
            machine_type=args.get("machine_type"),
            region=str(args.get("region", cfg["default_region"])),
            instance_requirements=args.get("instance_requirements"),
            github_runner=args.get("github_runner"),
            sccache_nvme=bool(args.get("sccache_nvme", False)),
            sccache_dir=str(args.get("sccache_dir") or "/mnt/sccache"),
            sccache_nvme_size_gb=int(args.get("sccache_nvme_size_gb", 100)),
            build_farm_config=args.get("build_farm_config"),
            provision_script=args.get("provision_script"),
            provision_script_path=args.get("provision_script_path"),
            ssh_aliases=args.get("ssh_aliases"),
            floor=bool(args.get("floor", False)),
            registry_path=args.get("registry_path"),
            project=args.get("project") or (cfg["gcp_project"] or None),
            confirm=bool(args.get("confirm", False)),
            demo_mode=cfg["demo_mode"],
        )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_install_ops_agent":
        confirm = bool(args.get("confirm", False))
        interval = int(args.get("collection_interval_seconds", 120))
        if cfg["demo_mode"]:
            demo_vms = _demo_instances()
            raw_targets = args.get("targets", "all")
            if raw_targets != "all":
                wanted = set(raw_targets if isinstance(raw_targets, list) else [raw_targets])
                demo_vms = [v for v in demo_vms if v["name"] in wanted]
            if not confirm:
                res = {
                    "status": "dry_run",
                    "confirm": False,
                    "project": "demo-project",
                    "collection_interval_seconds": interval,
                    "iam_checked": True,
                    "target_count": len(demo_vms),
                    "ready_count": len(demo_vms),
                    "warning_count": 0,
                    "skipped_count": 0,
                    "targets": [
                        {
                            "name": v["name"],
                            "zone": v["zone"],
                            "arch": v["arch"],
                            "external_ip": v["external_ip"],
                            "service_account": "demo-sa@demo-project.iam.gserviceaccount.com",
                            "scopes": ["https://www.googleapis.com/auth/monitoring.write", "https://www.googleapis.com/auth/logging.write"],
                            "readiness": "ready",
                            "missing_scopes": [],
                            "missing_iam_roles": [],
                            "remediation": [],
                            "skipped_reason": None,
                        }
                        for v in demo_vms
                    ],
                }
            else:
                res = {
                    "status": "completed",
                    "confirm": True,
                    "project": "demo-project",
                    "collection_interval_seconds": interval,
                    "iam_checked": True,
                    "installed_count": len(demo_vms),
                    "skipped_count": 0,
                    "failed_count": 0,
                    "results": [{"name": v["name"], "zone": v["zone"], "status": "installed", "active": True} for v in demo_vms],
                }
        else:
            res = install_ops_agent_on_instances(
                targets=args.get("targets", "all"),
                zone=args.get("zone"),
                project=args.get("project") or (cfg["gcp_project"] or None),
                collection_interval_seconds=interval,
                ssh_user=args.get("ssh_user"),
                confirm=confirm,
            )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    if name == "spot_launch_farm_pair":
        confirm = bool(args.get("confirm", False))
        if confirm and cfg["demo_mode"]:
            raise RuntimeError("Demo Mode is active. Run spot_configure(demo_mode=false) before live VM creation, or use confirm=false for a dry-run preview.")
        res = launch_farm_pair(
            arm_config=args.get("arm_config"),
            x86_config=args.get("x86_config"),
            region=str(args.get("region", cfg["default_region"])),
            build_farm_config=args.get("build_farm_config"),
            provision_script=args.get("provision_script"),
            provision_script_path=args.get("provision_script_path"),
            package_bundles=args.get("package_bundles"),
            install_ops_agent=bool(args.get("install_ops_agent", True)),
            sccache_nvme=bool(args.get("sccache_nvme", True)),
            verify_ssh=bool(args.get("verify_ssh", True)),
            wait_until_ready=bool(args.get("wait_until_ready", True)),
            ready_timeout_seconds=int(args.get("ready_timeout_seconds", 420)),
            max_runtime_minutes=int(args.get("max_runtime_minutes", 0)),
            idle_shutdown_minutes=int(args.get("idle_shutdown_minutes", 30)),
            floor=bool(args.get("floor", False)),
            project=args.get("project") or (cfg["gcp_project"] or None),
            confirm=confirm,
        )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "structuredContent": res}

    raise ValueError(f"Unknown tool: {name}")


TOOLS = _tool_definitions()


def _send(msg: dict[str, Any]) -> None:
    line = json.dumps(msg, separators=(",", ":")) + "\n"
    with _SEND_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _reply(req_id: Any, result: Any) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _error(req_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def _read_dashboard_html() -> str:
    html_path = _plugin_root() / "assets" / "dashboard.html"
    if not html_path.is_file():
        return "<!doctype html><html><body><h1>Spot Instance Coordinator</h1><p>dashboard.html not found.</p></body></html>"
    return html_path.read_text(encoding="utf-8")


def _exec_tool_call(req_id: Any, tool_name: str, tool_args: dict[str, Any]) -> None:
    try:
        _reply(req_id, _handle_tool_call(tool_name, tool_args))
    except (
        ValueError,
        FileNotFoundError,
        BudgetExceededError,
        UnmanagedInstanceError,
        RuntimeError,
        OSError,
        TimeoutError,
        http.client.HTTPException,
        json.JSONDecodeError,
    ) as exc:
        _reply(req_id, {"isError": True, "content": [{"type": "text", "text": str(exc)}]})
    except Exception as exc:
        _reply(req_id, {"isError": True, "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}]})


def _dispatch(
    req: dict[str, Any],
    pool: ThreadPoolExecutor | None = None,
    *,
    budget_pool: ThreadPoolExecutor | None = None,
) -> None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "initialize":
        _reply(
            req_id,
            {
                "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
        return
    if method == "notifications/initialized":
        return
    if method == "ping":
        _reply(req_id, {})
        return
    if method == "tools/list":
        _reply(req_id, {"tools": TOOLS})
        return
    if method == "resources/list":
        _reply(
            req_id,
            {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "Spot Instance Coordinator",
                        "description": "Interactive 4-tab Spot fleet, native SSH/SSHD, observability, deal finder, and billing dashboard.",
                        "mimeType": "text/html;profile=mcp-app",
                    }
                ]
            },
        )
        return
    if method == "resources/read":
        uri = params.get("uri")
        if uri != APP_URI:
            _error(req_id, -32602, f"Unknown resource URI: {uri}")
            return
        _reply(
            req_id,
            {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": "text/html;profile=mcp-app",
                        "text": _read_dashboard_html(),
                        "_meta": {"ui": {"prefersBorder": True}},
                    }
                ]
            },
        )
        return
    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        # Each budget operation can read, modify, save and then reload shared
        # state for its report. Keep the entire operation in arrival order.
        if tool_name == "spot_budget" and budget_pool is not None:
            pool = budget_pool
        if pool is not None:
            pool.submit(_exec_tool_call, req_id, tool_name, tool_args)
        else:
            _exec_tool_call(req_id, tool_name, tool_args)
        return

    if req_id is not None:
        _error(req_id, -32601, f"Method not found: {method}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Spot Instance Coordinator MCP Server")
    parser.add_argument("--stdio", action="store_true", help="Run stdio JSON-RPC server (default)")
    parser.add_argument("--data-dir", default="", help="Override persistent data directory")
    parser.add_argument("--check", action="store_true", help="Verify server module and tools")
    args = parser.parse_args()
    if args.data_dir:
        os.environ["SPOT_DATA_DIR"] = args.data_dir

    if args.check:
        print(json.dumps({"server": SERVER_NAME, "version": SERVER_VERSION, "tools": [t["name"] for t in TOOLS]}))
        return 0

    with ThreadPoolExecutor(max_workers=8) as pool, ThreadPoolExecutor(max_workers=1) as budget_pool:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except json.JSONDecodeError as exc:
                _error(None, -32700, f"Parse error: {exc}")
                continue
            if isinstance(req, dict):
                _dispatch(req, pool=pool, budget_pool=budget_pool)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
