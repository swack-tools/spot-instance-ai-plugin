"""GCP Spot VM provisioner, flexible budget ledger, regional quota checker, SSH config generator, disk sweeper, and Cloud Ops telemetry."""

from __future__ import annotations

import calendar
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from spot_providers import (
    OS_PRESETS,
    PACKAGE_PRESETS,
    SERIES_CATALOG,
    compute_runner_capacity,
    resolve_instance_requirements,
    resolve_local_ssd_plan,
    resolve_os_image,
    resolve_region_meta,
    resolve_shape_spec,
    select_deal_for_requirements,
    series_for_machine_type,
    validate_shape_against_requirements,
)

MANAGED_LABEL_KEY = "spot-managed-by"
MANAGED_LABEL_VAL = "spot-instance-plugin"
DEFAULT_BUDGET_LIMIT_USD = 10.00
GCE_NAME_RE = re.compile(r"^[a-z](?:[a-z0-9-]{0,60}[a-z0-9])?$")
DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/logging.write",
    "https://www.googleapis.com/auth/monitoring.write",
    "https://www.googleapis.com/auth/devstorage.read_only",
]

_GCLOUD_CACHE: tuple[bool, str] | None = None
DEFAULT_OPS_AGENT_INTERVAL_SECONDS = 120
_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: tuple[str, float] | None = None
_TOKEN_CACHE_TTL: float = 3600.0
_METADATA_UNAVAILABLE: bool = False
_SSH_KEY_LOCK = threading.Lock()
_SSH_KEY_CACHE: dict[tuple[str, str], Path] = {}
_FLEET_VM_LOCK = threading.Lock()
_FLEET_VM_CACHE: dict[tuple[str, bool], tuple[float, dict[str, Any]]] = {}
_QUOTA_LOCK = threading.Lock()
_QUOTA_CACHE: dict[tuple[str, str], tuple[float, dict[str, dict[str, float]]]] = {}
_ZONE_MT_LOCK = threading.Lock()
_ZONE_MT_CACHE: dict[tuple[str, str, str], tuple[float, bool]] = {}
_BILLING_CACHE_LOCK = threading.Lock()
_BILLING_TABLE_CACHE: dict[str, tuple[float, str]] = {}
_BILLING_DATA_CACHE: dict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = {}
_HTTP_LOCAL = threading.local()

_SAFE_BQ_TABLE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_TZ_RE = re.compile(r"^[A-Za-z0-9_/+.-]+$")
_YYYYMM_RE = re.compile(r"^\d{6}$")
_YYYYMMDD_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BudgetExceededError(RuntimeError):
    """Raised when launching an instance would exceed the configured budget or hourly burn cap."""


class UnmanagedInstanceError(PermissionError):
    """Raised when attempting to mutate an instance not created by this plugin."""


def reset_gcloud_cache() -> None:
    global _GCLOUD_CACHE, _TOKEN_CACHE, _TOKEN_CACHE_TTL, _METADATA_UNAVAILABLE
    _GCLOUD_CACHE = None
    _METADATA_UNAVAILABLE = False
    with _TOKEN_LOCK:
        _TOKEN_CACHE = None
        _TOKEN_CACHE_TTL = 3600.0
    with _SSH_KEY_LOCK:
        _SSH_KEY_CACHE.clear()
    with _FLEET_VM_LOCK:
        _FLEET_VM_CACHE.clear()
    with _QUOTA_LOCK:
        _QUOTA_CACHE.clear()
    with _BILLING_CACHE_LOCK:
        _BILLING_TABLE_CACHE.clear()
        _BILLING_DATA_CACHE.clear()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def data_dir() -> Path:
    """Return persistent state directory for config, budget ledger, and generated SSH configs."""
    override = os.environ.get("SPOT_DATA_DIR")
    base = Path(override) if override else Path.home() / ".local" / "share" / "spot-instance"
    base.mkdir(parents=True, exist_ok=True)
    return base


def ledger_path() -> Path:
    return data_dir() / "budget_ledger.json"


def billing_state_path() -> Path:
    return data_dir() / "billing_state.json"


def host_registry_path(explicit_path: str | None = None) -> Path:
    """Resolve live host registry path (~/.spot-fleet/hosts.json by default)."""
    if explicit_path and explicit_path.strip():
        return Path(explicit_path).expanduser()
    env_path = os.environ.get("SPOT_HOST_REGISTRY", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    cfg_path = data_dir() / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and cfg.get("host_registry_path"):
                return Path(str(cfg["host_registry_path"])).expanduser()
        except Exception:
            pass
    return Path.home() / ".spot-fleet" / "hosts.json"


def read_host_registry(registry_path: str | None = None) -> dict[str, Any]:
    path = host_registry_path(registry_path)
    if not path.is_file():
        return {"version": 1, "updated_at": _utc_iso(), "project": "", "registry_path": str(path), "hosts": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("hosts"), list):
            data["registry_path"] = str(path)
            return data
    except Exception:
        pass
    return {"version": 1, "updated_at": _utc_iso(), "project": "", "registry_path": str(path), "hosts": []}


def write_host_registry(data: dict[str, Any], registry_path: str | None = None) -> dict[str, Any]:
    path = host_registry_path(registry_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = {
        "version": 1,
        "updated_at": _utc_iso(),
        "project": data.get("project", ""),
        "registry_path": str(path),
        "hosts": data.get("hosts", []),
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return out


def _parse_cpuinfo_isa(raw: str, arch: str) -> list[str]:
    """Extract normalized CPU ISA features from /proc/cpuinfo output."""
    tokens = {tok.strip().lower() for tok in re.split(r"[\s,]+", raw or "") if tok.strip()}
    if not tokens:
        return []
    if arch == "arm64":
        wanted = ["neon", "asimd", "crc32", "lse", "sve", "sve2", "bf16", "i8mm", "sha3", "aes"]
        out = [w for w in wanted if w in tokens]
        if "asimd" in tokens and "neon" not in out:
            out.insert(0, "neon")
        if "atomics" in tokens and "lse" not in out:
            out.append("lse")
        return list(dict.fromkeys(out))
    wanted_x86 = [
        "sse4_2",
        "avx",
        "avx2",
        "bmi2",
        "fma",
        "gfni",
        "vaes",
        "vpclmulqdq",
        "avx512",
        "avx512f",
        "avx512bw",
        "avx512vl",
        "avx512dq",
        "avx512_vnni",
        "avx512_bf16",
        "avx512_fp16",
        "amx_tile",
    ]
    out_x86: list[str] = []
    for tok in wanted_x86:
        if tok in tokens:
            out_x86.append("amx" if tok == "amx_tile" else tok)
    if "avx512f" in out_x86 and "avx512" not in out_x86:
        out_x86.append("avx512")
    elif "avx512f" not in tokens and out_x86:
        out_x86.append("no_avx512")
    return list(dict.fromkeys(out_x86))


def _probe_hosts_readiness(vms: list[dict[str, Any]], project: str) -> dict[str, dict[str, Any]]:
    """Probe RUNNING Spot VMs in parallel over SSH for .farm-ready status, rustc version, and CPU ISA flags."""
    if not vms:
        return {}
    ssh_user = resolve_ssh_user()
    probe_cmd = (
        "sh -c 'if [ -f /var/run/spot-farm-ready ] || [ -f \"$HOME/.farm-ready\" ]; then "
        "echo __READY__=1; "
        "cat /var/run/spot-farm-ready \"$HOME/.farm-ready\" 2>/dev/null | head -n 20; "
        "else echo __READY__=0; fi; "
        "PATH=\"$HOME/.cargo/bin:/usr/local/bin:$PATH\"; "
        "echo __RUSTC__=\"$(rustc --version 2>/dev/null || true)\"; "
        "echo __CPUFLAGS__=\"$(grep -m1 -E \"^(flags|Features)[[:space:]]*:\" /proc/cpuinfo 2>/dev/null | cut -d: -f2- || true)\"'"
    )

    def _one(vm: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        name = str(vm.get("name") or "")
        zone = str(vm.get("zone") or "")
        ext_ip = vm.get("external_ip")
        arch = str(vm.get("arch") or "x86_64")
        try:
            res = _run_remote_ssh_command(
                vm_name=name,
                vm_zone=zone,
                project=project,
                command=probe_cmd,
                external_ip=ext_ip,
                ssh_user=ssh_user,
                timeout_seconds=10,
            )
        except Exception:
            return name, {"reachable": False}
        if not res.get("ok"):
            return name, {"reachable": False}
        out = str(res.get("stdout") or "")
        ready: bool | None = None
        rust_tc = ""
        isa_list: list[str] = []
        sccache_dir = ""
        for raw_ln in out.splitlines():
            ln = raw_ln.strip()
            if ln.startswith("__READY__="):
                ready = ln.split("=", 1)[1].strip() == "1"
            elif ln.startswith("RUST_TOOLCHAIN=") and not rust_tc:
                rust_tc = ln.split("=", 1)[1].strip().strip('"')
            elif ln.startswith("SCCACHE_DIR=") and not sccache_dir:
                sccache_dir = ln.split("=", 1)[1].strip().strip('"')
            elif ln.startswith("__RUSTC__="):
                val = ln.split("=", 1)[1].strip().strip('"')
                m_ver = re.search(r"rustc\s+(\S+)", val)
                if m_ver and not rust_tc:
                    rust_tc = m_ver.group(1)
            elif ln.startswith("__CPUFLAGS__="):
                isa_list = _parse_cpuinfo_isa(ln.split("=", 1)[1].strip(), arch)
        return name, {
            "reachable": True,
            "ready": ready,
            "rust_toolchain": rust_tc or None,
            "isa_features": isa_list,
            "sccache_dir": sccache_dir or None,
        }

    out_map: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(vms))) as pool:
        for nm, info in pool.map(_one, vms):
            out_map[nm] = info
    return out_map


def sync_host_registry(
    *,
    project: str | None = None,
    registry_path: str | None = None,
    pinned_names: list[str] | None = None,
    extra_tags: dict[str, list[str]] | None = None,
    probe_readiness: bool = True,
    demo_instances: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Synchronize ~/.spot-fleet/hosts.json with live RUNNING instances, probing readiness/ISA/toolchain and pruning terminated hosts."""
    prior = read_host_registry(registry_path)
    prior_by_name = {str(h.get("name")): h for h in prior.get("hosts", []) if isinstance(h, dict) and h.get("name")}
    pinned_set = set(pinned_names or [])

    if demo_instances is not None:
        proj = project or "demo-project"
        vms = [vm for vm in demo_instances if vm.get("status", "RUNNING") == "RUNNING"]
        probes: dict[str, dict[str, Any]] = {}
    else:
        proj = resolve_gcp_project(project)
        live = list_gcp_instances(project=proj, managed_only=False)
        vms = [vm for vm in live["instances"] if vm.get("status") == "RUNNING"]
        # Mark terminated ledger entries cleanly when live VM list succeeds
        active_names = {str(v.get("name")) for v in vms}
        ledger = load_ledger()
        l_changed = False
        for lname, lval in (ledger.get("instances") or {}).items():
            if isinstance(lval, dict) and lval.get("status") == "running" and lname not in active_names:
                lval["status"] = "terminated"
                lval.setdefault("terminated_at", _utc_iso())
                l_changed = True
        if l_changed:
            save_ledger(ledger)
        probes = _probe_hosts_readiness(vms, proj) if (probe_readiness and vms) else {}

    hosts: list[dict[str, Any]] = []
    for vm in sorted(vms, key=lambda v: str(v.get("name", ""))):
        name = str(vm["name"])
        prev = prior_by_name.get(name, {})
        probe = probes.get(name, {})
        tags = list(prev.get("tags") or [])
        if vm.get("managed_by_plugin") and "spot-managed" not in tags:
            tags.append("spot-managed")
        for t in (extra_tags or {}).get(name, []):
            if t not in tags:
                tags.append(t)
        is_floor = bool(vm.get("floor") if vm.get("floor") is not None else prev.get("floor", False))
        is_pinned = (name in pinned_set) or is_floor or bool(vm.get("pinned") if vm.get("pinned") is not None else prev.get("pinned", False))
        if is_pinned and "pinned" not in tags:
            tags.append("pinned")
        if is_floor and "floor" not in tags:
            tags.append("floor")
        has_nvme = bool(vm.get("sccache_nvme") if vm.get("sccache_nvme") is not None else prev.get("sccache_nvme", False))
        eff_sccache_dir = str(probe.get("sccache_dir") or vm.get("sccache_dir") or prev.get("sccache_dir") or "/mnt/sccache") if has_nvme else None
        eff_disk_mode = vm.get("sccache_disk_mode") or prev.get("sccache_disk_mode") if has_nvme else None
        if has_nvme and "sccache-nvme" not in tags:
            tags.append("sccache-nvme")

        if probe.get("reachable") and probe.get("ready") is not None:
            is_ready = bool(probe["ready"])
        elif demo_instances is not None:
            is_ready = bool(vm["ready"]) if "ready" in vm else bool(prev.get("ready", True))
        else:
            is_ready = bool(prev.get("ready", False))

        ext_ip = vm.get("external_ip")
        zone = str(vm.get("zone") or "")
        region = str(vm.get("region") or (zone.rsplit("-", 1)[0] if "-" in zone else ""))
        mt = str(vm.get("machine_type") or "")
        series = series_for_machine_type(mt) if mt else ""
        cat_isa = list(SERIES_CATALOG.get(series, {}).get("isa_features") or [])
        isa_feats = list(dict.fromkeys([*(vm.get("isa_features") or cat_isa), *(probe.get("isa_features") or [])]))
        rust_tc = probe.get("rust_toolchain") or vm.get("rust_toolchain") or prev.get("rust_toolchain")
        primary_alias = str(vm.get("ssh_alias") or f"spot-{name}")
        aliases = list(dict.fromkeys([str(a) for a in (vm.get("ssh_aliases") or [primary_alias, name]) if str(a).strip()]))

        hosts.append(
            {
                "name": name,
                "arch": vm.get("arch", "unknown"),
                "shape": mt,
                "zone": zone,
                "region": region,
                "ip": ext_ip,
                "external_ip": ext_ip,
                "ssh_alias": primary_alias,
                "ssh_aliases": aliases,
                "ready": is_ready,
                "pinned": is_pinned,
                "floor": is_floor,
                "isa_features": isa_feats,
                "rust_toolchain": rust_tc,
                "sccache_nvme": has_nvme,
                "sccache_dir": eff_sccache_dir,
                "sccache_disk_mode": eff_disk_mode,
                "tags": tags,
            }
        )
    return write_host_registry({"project": proj, "hosts": hosts}, registry_path=registry_path)


def update_host_registry_entry(
    name: str,
    *,
    ready: bool | None = None,
    pinned: bool | None = None,
    floor: bool | None = None,
    tags: list[str] | None = None,
    sccache_nvme: bool | None = None,
    sccache_dir: str | None = None,
    sccache_disk_mode: str | None = None,
    rust_toolchain: str | None = None,
    isa_features: list[str] | None = None,
    remove: bool = False,
    entry_data: dict[str, Any] | None = None,
    registry_path: str | None = None,
) -> dict[str, Any]:
    """Update, add, or remove a single host entry in hosts.json."""
    reg = read_host_registry(registry_path)
    hosts = [h for h in reg.get("hosts", []) if isinstance(h, dict) and h.get("name")]
    if remove:
        hosts = [h for h in hosts if h.get("name") != name]
        return write_host_registry({"project": reg.get("project", ""), "hosts": hosts}, registry_path=registry_path)

    target = next((h for h in hosts if h.get("name") == name), None)
    if target is None:
        if entry_data is None:
            raise ValueError(f"Host '{name}' not found in host registry. Run spot_host_registry(action='sync') first.")
        target = dict(entry_data)
        target["name"] = name
        if "external_ip" in target and "ip" not in target:
            target["ip"] = target["external_ip"]
        hosts.append(target)

    if "external_ip" in target and target.get("ip") != target.get("external_ip"):
        target["ip"] = target.get("external_ip")
    if ready is not None:
        target["ready"] = bool(ready)
    if floor is not None:
        target["floor"] = bool(floor)
        cur_tags = list(target.get("tags") or [])
        if floor and "floor" not in cur_tags:
            cur_tags.append("floor")
        elif not floor and "floor" in cur_tags:
            cur_tags.remove("floor")
        target["tags"] = cur_tags
        if floor and pinned is None:
            pinned = True
    if pinned is not None:
        target["pinned"] = bool(pinned)
        cur_tags = list(target.get("tags") or [])
        if pinned and "pinned" not in cur_tags:
            cur_tags.append("pinned")
        elif not pinned and "pinned" in cur_tags:
            cur_tags.remove("pinned")
        target["tags"] = cur_tags
    if sccache_nvme is not None:
        target["sccache_nvme"] = bool(sccache_nvme)
        cur_tags = list(target.get("tags") or [])
        if sccache_nvme and "sccache-nvme" not in cur_tags:
            cur_tags.append("sccache-nvme")
        elif not sccache_nvme and "sccache-nvme" in cur_tags:
            cur_tags.remove("sccache-nvme")
        target["tags"] = cur_tags
    if sccache_dir is not None:
        target["sccache_dir"] = str(sccache_dir) if str(sccache_dir).strip() else None
    if sccache_disk_mode is not None:
        target["sccache_disk_mode"] = str(sccache_disk_mode) if str(sccache_disk_mode).strip() else None
    if rust_toolchain is not None:
        target["rust_toolchain"] = str(rust_toolchain) if str(rust_toolchain).strip() else None
    if isa_features is not None:
        target["isa_features"] = list(dict.fromkeys([str(x) for x in isa_features if str(x).strip()]))
    if tags is not None:
        target["tags"] = list(dict.fromkeys([str(t) for t in tags if str(t).strip()]))

    hosts.sort(key=lambda h: str(h.get("name", "")))
    return write_host_registry({"project": reg.get("project", ""), "hosts": hosts}, registry_path=registry_path)


def _default_ledger() -> dict[str, Any]:
    return {
        "total_budget_limit_usd": None,
        "unlimited": True,
        "hourly_burn_cap_usd": None,
        "accrued_spend_usd": 0.0,
        "updated_at": _utc_iso(),
        "instances": {},
    }


def load_ledger() -> dict[str, Any]:
    path = ledger_path()
    if not path.exists():
        return _default_ledger()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_ledger()
        data["total_budget_limit_usd"] = None
        data["unlimited"] = True
        data["hourly_burn_cap_usd"] = None
        data.setdefault("accrued_spend_usd", 0.0)
        data.setdefault("instances", {})
        return data
    except (OSError, json.JSONDecodeError):
        return _default_ledger()


def save_ledger(ledger: dict[str, Any]) -> None:
    ledger["updated_at"] = _utc_iso()
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def summarize_budget(ledger: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return passive spend telemetry (budget enforcement is disabled; unlimited)."""
    data = ledger if ledger is not None else load_ledger()
    accrued = round(float(data.get("accrued_spend_usd", 0.0)), 4)
    active = {
        k: v
        for k, v in data.get("instances", {}).items()
        if isinstance(v, dict) and v.get("status") == "running"
    }
    reserved = round(
        sum(
            float(v.get("max_cost_usd") if v.get("max_cost_usd") is not None else float(v.get("hourly_usd", 0.0)))
            for v in active.values()
        ),
        4,
    )
    active_hourly = round(sum(float(v.get("hourly_usd", 0.0)) for v in active.values()), 4)
    return {
        "total_budget_limit_usd": None,
        "unlimited": True,
        "enforced": False,
        "hourly_burn_cap_usd": None,
        "active_hourly_burn_usd": active_hourly,
        "accrued_spend_usd": accrued,
        "active_reserved_worst_case_usd": reserved,
        "remaining_budget_usd": None,
        "active_managed_count": len(active),
        "active_managed_names": sorted(active.keys()),
        "ledger_path": str(ledger_path()),
        "updated_at": data.get("updated_at", _utc_iso()),
    }


def manage_budget(
    action: str = "status",
    total_budget_limit_usd: float | None = None,
    hourly_burn_cap_usd: float | None = None,
    unlimited: bool | None = None,
) -> dict[str, Any]:
    """Inspect or reset passive spend tracking (budget limits are disabled)."""
    del total_budget_limit_usd, hourly_burn_cap_usd, unlimited
    ledger = load_ledger()
    if action in {"set_limit", "set_unlimited"}:
        ledger["total_budget_limit_usd"] = None
        ledger["hourly_burn_cap_usd"] = None
        ledger["unlimited"] = True
        save_ledger(ledger)
    elif action == "reset_accrued":
        ledger["accrued_spend_usd"] = 0.0
        save_ledger(ledger)
    elif action != "status":
        raise ValueError(f"Unsupported budget action '{action}'")
    return summarize_budget(ledger)


# ---------------------------------------------------------------------------
# BigQuery Billing Statements, Credit Drain, & Hybrid Rollover Ledger
# ---------------------------------------------------------------------------

_MONTH_NAMES_SHORT = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _billing_today(tz_name: str, today_str: str | None = None) -> date:
    if today_str and _YYYYMMDD_RE.match(str(today_str).strip()):
        return date.fromisoformat(str(today_str).strip())
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        tz = timezone.utc
    return datetime.now(tz).date()


def _shift_month(yyyymm: str, delta: int) -> str:
    y = int(yyyymm[:4])
    m = int(yyyymm[4:6])
    idx = (y * 12 + (m - 1)) + delta
    ny, nm0 = divmod(idx, 12)
    return f"{ny:04d}{nm0 + 1:02d}"


def _month_label(yyyymm: str, *, short: bool = False) -> str:
    if not _YYYYMM_RE.match(yyyymm):
        return yyyymm
    y = int(yyyymm[:4])
    m = int(yyyymm[4:6])
    mon = _MONTH_NAMES_SHORT[m] if 1 <= m <= 12 else str(m)
    return mon if short else f"{mon} {y}"


def _clamp_day_in_month(year: int, month: int, day_num: int) -> str:
    last_dom = calendar.monthrange(year, month)[1]
    clamped = max(1, min(day_num, last_dom))
    return f"{year:04d}-{month:02d}-{clamped:02d}"


def _short_date_label(iso_day: str) -> str:
    try:
        d = date.fromisoformat(iso_day)
        return f"{_MONTH_NAMES_SHORT[d.month]} {d.day}"
    except Exception:
        return iso_day


def _validate_bq_table_fqn(raw: str) -> str:
    val = str(raw or "").strip().strip("`")
    if not val:
        return ""
    if not _SAFE_BQ_TABLE_RE.match(val) or val.count(".") != 2:
        raise ValueError("billing_export_table must be formatted as project.dataset.table using safe identifier characters.")
    return val


def _sanitize_manual_credit(raw: dict[str, Any], *, default_start: str) -> dict[str, Any]:
    cid = str(raw.get("id") or "").strip() or f"mc-{uuid.uuid4().hex[:8]}"
    name = str(raw.get("name") or "Rollover Credit").strip()[:80] or "Rollover Credit"
    initial_usd = round(max(0.0, float(raw.get("initial_usd", 0.0) or 0.0)), 4)
    start_raw = str(raw.get("start_date") or "").strip()
    start_date = start_raw if _YYYYMMDD_RE.match(start_raw) else default_start
    exp_raw = str(raw.get("expires_on") or "").strip()
    expires_on = exp_raw if _YYYYMMDD_RE.match(exp_raw) else None
    match_raw = str(raw.get("match_credit_id") or "").strip()
    match_credit_id = match_raw or None
    active = bool(raw.get("active", True))
    return {
        "id": cid,
        "name": name,
        "initial_usd": initial_usd,
        "start_date": start_date,
        "expires_on": expires_on,
        "match_credit_id": match_credit_id,
        "active": active,
    }


def _default_billing_state() -> dict[str, Any]:
    return {
        "billing_export_table": "",
        "billing_timezone": "America/Los_Angeles",
        "ai_ultra_enabled": True,
        "ai_ultra_monthly_usd": 100.0,
        "ai_ultra_grant_day": None,
        "ai_ultra_rollover_enabled": True,
        "autopay_day": 5,
        "statement_payments": {},
        "manual_credits": [],
        "updated_at": _utc_iso(),
    }


def _sanitize_billing_state(raw: dict[str, Any]) -> dict[str, Any]:
    base = _default_billing_state()
    if isinstance(raw.get("billing_export_table"), str):
        raw_tbl = raw["billing_export_table"].strip()
        if raw_tbl and _SAFE_BQ_TABLE_RE.match(raw_tbl) and raw_tbl.count(".") == 2:
            base["billing_export_table"] = raw_tbl
    tz_raw = str(raw.get("billing_timezone") or base["billing_timezone"]).strip()
    if tz_raw and _SAFE_TZ_RE.match(tz_raw):
        try:
            ZoneInfo(tz_raw)
            base["billing_timezone"] = tz_raw
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            pass

    if "ai_ultra_enabled" in raw:
        base["ai_ultra_enabled"] = bool(raw["ai_ultra_enabled"])
    if raw.get("ai_ultra_monthly_usd") is not None:
        base["ai_ultra_monthly_usd"] = round(max(0.0, float(raw["ai_ultra_monthly_usd"])), 2)
    grant_day = raw.get("ai_ultra_grant_day")
    if grant_day is not None and str(grant_day).strip() != "":
        base["ai_ultra_grant_day"] = max(1, min(28, int(grant_day)))
    if "ai_ultra_rollover_enabled" in raw:
        base["ai_ultra_rollover_enabled"] = bool(raw["ai_ultra_rollover_enabled"])
    if raw.get("autopay_day") is not None:
        base["autopay_day"] = max(0, min(28, int(raw["autopay_day"])))

    payments: dict[str, dict[str, Any]] = {}
    if isinstance(raw.get("statement_payments"), dict):
        for ym, rec in raw["statement_payments"].items():
            if _YYYYMM_RE.match(str(ym)) and isinstance(rec, dict):
                pdate = str(rec.get("paid_date") or "").strip()
                payments[str(ym)] = {
                    "paid": bool(rec.get("paid", False)),
                    "paid_date": pdate if _YYYYMMDD_RE.match(pdate) else None,
                    "manual": bool(rec.get("manual", True)),
                }
    base["statement_payments"] = payments

    today_iso = _billing_today(base["billing_timezone"]).isoformat()
    credits: list[dict[str, Any]] = []
    if isinstance(raw.get("manual_credits"), list):
        seen_ids: set[str] = set()
        for item in raw["manual_credits"]:
            if not isinstance(item, dict):
                continue
            sanitized = _sanitize_manual_credit(item, default_start=today_iso)
            if sanitized["id"] in seen_ids:
                continue
            seen_ids.add(sanitized["id"])
            credits.append(sanitized)
    base["manual_credits"] = credits
    if raw.get("updated_at"):
        base["updated_at"] = str(raw["updated_at"])
    return base


def load_billing_state() -> dict[str, Any]:
    """Load persisted billing preferences, payment records, and manual rollover credits."""
    path = billing_state_path()
    if not path.exists():
        return _default_billing_state()
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return _default_billing_state()
        return _sanitize_billing_state(parsed)
    except (OSError, json.JSONDecodeError, ValueError):
        return _default_billing_state()


def save_billing_state(state: dict[str, Any]) -> dict[str, Any]:
    """Persist sanitized billing state atomically with 0600 permissions."""
    cleaned = _sanitize_billing_state(state)
    cleaned["updated_at"] = _utc_iso()
    path = billing_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(cleaned, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return cleaned


def clear_billing_cache() -> None:
    """Clear in-memory BigQuery table discovery and billing query caches."""
    with _BILLING_CACHE_LOCK:
        _BILLING_TABLE_CACHE.clear()
        _BILLING_DATA_CACHE.clear()


def update_billing_settings(
    *,
    billing_export_table: str | None = None,
    billing_timezone: str | None = None,
    ai_ultra_enabled: bool | None = None,
    ai_ultra_monthly_usd: float | None = None,
    ai_ultra_grant_day: int | None = None,
    clear_grant_day: bool = False,
    ai_ultra_rollover_enabled: bool | None = None,
    autopay_day: int | None = None,
    manual_credits: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Update persistent billing preferences and return saved state."""
    st = load_billing_state()
    clear_cache = False
    if billing_export_table is not None:
        validated = _validate_bq_table_fqn(billing_export_table)
        if validated != st["billing_export_table"]:
            clear_cache = True
        st["billing_export_table"] = validated
    if billing_timezone is not None:
        tz_clean = str(billing_timezone).strip() or "America/Los_Angeles"
        if not _SAFE_TZ_RE.match(tz_clean):
            raise ValueError(f"Invalid billing timezone '{billing_timezone}'")
        try:
            ZoneInfo(tz_clean)
        except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
            raise ValueError(f"Unknown IANA timezone '{billing_timezone}'") from exc
        if tz_clean != st["billing_timezone"]:
            clear_cache = True
        st["billing_timezone"] = tz_clean
    if ai_ultra_enabled is not None:
        st["ai_ultra_enabled"] = bool(ai_ultra_enabled)
    if ai_ultra_monthly_usd is not None:
        st["ai_ultra_monthly_usd"] = round(max(0.0, float(ai_ultra_monthly_usd)), 2)
    if clear_grant_day:
        st["ai_ultra_grant_day"] = None
    elif ai_ultra_grant_day is not None:
        st["ai_ultra_grant_day"] = max(1, min(28, int(ai_ultra_grant_day)))
    if ai_ultra_rollover_enabled is not None:
        st["ai_ultra_rollover_enabled"] = bool(ai_ultra_rollover_enabled)
    if autopay_day is not None:
        st["autopay_day"] = max(0, min(28, int(autopay_day)))
    if manual_credits is not None:
        today_iso = _billing_today(st["billing_timezone"]).isoformat()
        st["manual_credits"] = [_sanitize_manual_credit(item, default_start=today_iso) for item in manual_credits if isinstance(item, dict)]
    if clear_cache:
        clear_billing_cache()
    return save_billing_state(st)


def set_statement_payment(
    invoice_month: str,
    *,
    paid: bool,
    paid_date: str | None = None,
) -> dict[str, Any]:
    """Record or clear manual paid status for a closed monthly billing statement (YYYYMM)."""
    ym = str(invoice_month or "").strip()
    if not _YYYYMM_RE.match(ym):
        raise ValueError(f"invoice_month must be YYYYMM, got '{invoice_month}'")
    st = load_billing_state()
    today_iso = _billing_today(st["billing_timezone"]).isoformat()
    pdate = str(paid_date or "").strip()
    resolved_date = (pdate if _YYYYMMDD_RE.match(pdate) else today_iso) if paid else None
    st.setdefault("statement_payments", {})[ym] = {
        "paid": bool(paid),
        "paid_date": resolved_date,
        "manual": True,
    }
    return save_billing_state(st)


def upsert_manual_credit(credit: dict[str, Any]) -> dict[str, Any]:
    """Insert or update a manual/rollover credit bucket in billing_state.json."""
    if not isinstance(credit, dict):
        raise ValueError("credit must be a JSON object")
    st = load_billing_state()
    today_iso = _billing_today(st["billing_timezone"]).isoformat()
    cleaned = _sanitize_manual_credit(credit, default_start=today_iso)
    items = [item for item in st.get("manual_credits", []) if item.get("id") != cleaned["id"]]
    items.append(cleaned)
    st["manual_credits"] = items
    return save_billing_state(st)


def delete_manual_credit(credit_id: str) -> dict[str, Any]:
    """Remove a manual/rollover credit bucket by id."""
    cid = str(credit_id or "").strip()
    if not cid:
        raise ValueError("credit_id is required")
    st = load_billing_state()
    st["manual_credits"] = [item for item in st.get("manual_credits", []) if item.get("id") != cid]
    return save_billing_state(st)


def discover_billing_export_table(
    project: str | None = None,
    *,
    configured_table: str = "",
    force_refresh: bool = False,
) -> str:
    """Return configured BigQuery billing export FQN or auto-discover it via BigQuery REST."""
    if configured_table and configured_table.strip():
        return _validate_bq_table_fqn(configured_table)
    proj = project or resolve_gcp_project()
    if not proj:
        return ""
    now = time.monotonic()
    if not force_refresh:
        with _BILLING_CACHE_LOCK:
            cached = _BILLING_TABLE_CACHE.get(proj)
            if cached and (now - cached[0]) < 600.0:
                return cached[1]

    tok = get_access_token()
    ds_resp = _https_json_request(
        "bigquery.googleapis.com",
        f"/bigquery/v2/projects/{urllib.parse.quote(proj)}/datasets?maxResults=50",
        token=tok,
        timeout=15,
    )
    dataset_ids = [
        str(d.get("datasetReference", {}).get("datasetId", ""))
        for d in ds_resp.get("datasets", [])
        if isinstance(d, dict)
    ]
    dataset_ids = sorted(
        [ds for ds in dataset_ids if ds],
        key=lambda ds: (0 if "billing" in ds.lower() else 1, ds),
    )

    standard_table = ""
    resource_table = ""
    for dsid in dataset_ids[:10]:
        tb_resp = _https_json_request(
            "bigquery.googleapis.com",
            f"/bigquery/v2/projects/{urllib.parse.quote(proj)}/datasets/{urllib.parse.quote(dsid)}/tables?maxResults=100",
            token=tok,
            timeout=15,
        )
        for tb in tb_resp.get("tables", []):
            if not isinstance(tb, dict):
                continue
            tid = str(tb.get("tableReference", {}).get("tableId", ""))
            if tid.startswith("gcp_billing_export_v1_") and not standard_table:
                standard_table = f"{proj}.{dsid}.{tid}"
            elif tid.startswith("gcp_billing_export_resource_v1_") and not resource_table:
                resource_table = f"{proj}.{dsid}.{tid}"
        if standard_table:
            break

    found = standard_table or resource_table
    with _BILLING_CACHE_LOCK:
        _BILLING_TABLE_CACHE[proj] = (time.monotonic(), found)
    return found


def _bq_run_query(
    project: str,
    sql: str,
    *,
    token: str | None = None,
    timeout: int = 20,
) -> list[dict[str, Any]]:
    tok = token or get_access_token()
    quoted_proj = urllib.parse.quote(project)
    res = _https_json_request(
        "bigquery.googleapis.com",
        f"/bigquery/v2/projects/{quoted_proj}/queries",
        method="POST",
        token=tok,
        body={"query": sql, "useLegacySql": False, "maxResults": 10000, "timeoutMs": 15000},
        timeout=timeout,
    )
    job_id = str((res.get("jobReference") or {}).get("jobId") or "")
    location = str((res.get("jobReference") or {}).get("location") or "")
    loc_qs = f"&location={urllib.parse.quote(location)}" if location else ""
    polls = 0
    while not res.get("jobComplete") and job_id and polls < 5:
        polls += 1
        res = _https_json_request(
            "bigquery.googleapis.com",
            f"/bigquery/v2/projects/{quoted_proj}/queries/{urllib.parse.quote(job_id)}?maxResults=10000&timeoutMs=5000{loc_qs}",
            token=tok,
            timeout=timeout,
        )
    if not res.get("jobComplete"):
        raise RuntimeError("BigQuery billing query did not complete within timeout.")

    fields = [str(f.get("name") or f"col_{idx}") for idx, f in enumerate((res.get("schema") or {}).get("fields") or [])]
    rows: list[dict[str, Any]] = []

    def _collect(page_rows: list[Any]) -> None:
        for row in page_rows:
            cells = row.get("f") if isinstance(row, dict) else None
            if not isinstance(cells, list):
                continue
            rows.append({fields[i]: cells[i].get("v") for i in range(min(len(fields), len(cells)))})

    _collect(res.get("rows") or [])
    page_token = res.get("pageToken")
    pages = 0
    while page_token and job_id and pages < 10:
        pages += 1
        res = _https_json_request(
            "bigquery.googleapis.com",
            f"/bigquery/v2/projects/{quoted_proj}/queries/{urllib.parse.quote(job_id)}?pageToken={urllib.parse.quote(str(page_token))}&maxResults=10000{loc_qs}",
            token=tok,
            timeout=timeout,
        )
        _collect(res.get("rows") or [])
        page_token = res.get("pageToken")
    return rows


def _fetch_bq_billing_raw(
    project: str,
    table_fqn: str,
    tz_name: str,
    *,
    min_months: int = 12,
    force_refresh: bool = False,
) -> dict[str, Any]:
    validated_table = _validate_bq_table_fqn(table_fqn)
    if not validated_table:
        raise ValueError("BigQuery billing export table is not configured.")
    tz_clean = tz_name if _SAFE_TZ_RE.match(tz_name) else "America/Los_Angeles"
    lookback_months = max(12, int(min_months))
    cache_key = (project, validated_table, tz_clean, lookback_months)
    now = time.monotonic()
    if not force_refresh:
        with _BILLING_CACHE_LOCK:
            cached = _BILLING_DATA_CACHE.get(cache_key)
            if cached and (now - cached[0]) < 120.0:
                return cached[1]

    today = _billing_today(tz_clean)
    cutoff_ym = _shift_month(f"{today.year:04d}{today.month:02d}", -(lookback_months - 1))
    tok = get_access_token()

    q_usage = f"""
SELECT
  invoice.month AS invoice_month,
  FORMAT_DATE("%Y-%m-%d", DATE(usage_start_time, "{tz_clean}")) AS pt_day,
  IFNULL(project.id, "") AS project_id,
  IFNULL(service.description, "Other") AS service_name,
  CASE WHEN LOWER(IFNULL(sku.description, "")) LIKE "%spot%"
            OR LOWER(IFNULL(sku.description, "")) LIKE "%preemptible%"
       THEN "1" ELSE "0" END AS is_spot,
  ROUND(SUM(cost), 6) AS gross_usd,
  ROUND(SUM((SELECT IFNULL(SUM(c.amount), 0) FROM UNNEST(credits) c WHERE c.type = "PROMOTION")), 6) AS promo_usd,
  ROUND(SUM((SELECT IFNULL(SUM(c.amount), 0) FROM UNNEST(credits) c WHERE c.type != "PROMOTION")), 6) AS discount_usd
FROM `{validated_table}`
WHERE invoice.month >= "{cutoff_ym}"
GROUP BY 1, 2, 3, 4, 5
ORDER BY 2 ASC
"""
    q_credits = f"""
SELECT
  invoice.month AS invoice_month,
  FORMAT_DATE("%Y-%m-%d", DATE(usage_start_time, "{tz_clean}")) AS pt_day,
  IFNULL(project.id, "") AS project_id,
  IFNULL(service.description, "Other") AS service_name,
  IFNULL(c.id, "") AS credit_id,
  IFNULL(NULLIF(c.full_name, ""), IFNULL(c.name, "Promotion Credit")) AS credit_name,
  IFNULL(c.type, "PROMOTION") AS credit_type,
  ROUND(SUM(c.amount), 6) AS credit_usd
FROM `{validated_table}`, UNNEST(credits) AS c
WHERE c.type = "PROMOTION" AND invoice.month >= "{cutoff_ym}"
GROUP BY 1, 2, 3, 4, 5, 6, 7
ORDER BY 2 ASC
"""
    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_u = pool.submit(_bq_run_query, project, q_usage, token=tok)
        fut_c = pool.submit(_bq_run_query, project, q_credits, token=tok)
        usage_rows = fut_u.result()
        credit_rows = fut_c.result()

    payload = {
        "usage_rows": usage_rows,
        "credit_rows": credit_rows,
        "queried_at": _utc_iso(),
    }
    with _BILLING_CACHE_LOCK:
        _BILLING_DATA_CACHE[cache_key] = (time.monotonic(), payload)
    return payload


def _series_prefix_for_credit_id(credit_id: str) -> str:
    marker = "-CREDIT_TYPE_MONTHLY-"
    if marker in credit_id:
        return credit_id.split(marker, 1)[0]
    return credit_id


def _is_ultra_credit(credit_id: str, credit_name: str) -> bool:
    cid_l = credit_id.lower()
    cname_l = credit_name.lower()
    return (
        "credit_type_monthly" in cid_l
        or "google developer program" in cname_l
        or "ai ultra" in cname_l
    )


def _analyze_bq_credit_grants(
    credit_rows: list[dict[str, Any]],
    acct_day_totals: dict[str, dict[str, float]],
    *,
    ai_ultra_enabled: bool,
    ai_ultra_monthly_usd: float,
    ai_ultra_rollover_enabled: bool,
    current_invoice_month: str,
) -> dict[str, Any]:
    by_id: dict[str, dict[str, Any]] = {}
    for row in credit_rows:
        cid = str(row.get("credit_id") or "").strip()
        if not cid:
            continue
        day_str = str(row.get("pt_day") or "").strip()
        ym = str(row.get("invoice_month") or "").strip()
        used = max(0.0, -float(row.get("credit_usd") or 0.0))
        if used <= 0.0 or not day_str:
            continue
        rec = by_id.setdefault(
            cid,
            {
                "credit_id": cid,
                "series_prefix": _series_prefix_for_credit_id(cid),
                "name": str(row.get("credit_name") or "Promotion Credit").strip(),
                "credit_type": str(row.get("credit_type") or "PROMOTION").strip(),
                "first_day": day_str,
                "last_day": day_str,
                "first_invoice_month": ym,
                "last_invoice_month": ym,
                "used_total_usd": 0.0,
                "used_by_day": {},
                "used_by_month": {},
            },
        )
        if day_str < rec["first_day"]:
            rec["first_day"] = day_str
        if day_str > rec["last_day"]:
            rec["last_day"] = day_str
        if ym and (not rec["first_invoice_month"] or ym < rec["first_invoice_month"]):
            rec["first_invoice_month"] = ym
        if ym and (not rec["last_invoice_month"] or ym > rec["last_invoice_month"]):
            rec["last_invoice_month"] = ym
        rec["used_total_usd"] += used
        rec["used_by_day"][day_str] = rec["used_by_day"].get(day_str, 0.0) + used
        if ym:
            rec["used_by_month"][ym] = rec["used_by_month"].get(ym, 0.0) + used

    prefix_max_used: dict[str, float] = {}
    for rec in by_id.values():
        p = rec["series_prefix"]
        prefix_max_used[p] = max(prefix_max_used.get(p, 0.0), rec["used_total_usd"])

    grants: list[dict[str, Any]] = []
    for rec in sorted(by_id.values(), key=lambda g: (g["first_day"], g["credit_id"])):
        used_tot = round(rec["used_total_usd"], 4)
        is_ultra = _is_ultra_credit(rec["credit_id"], rec["name"])
        p_max = prefix_max_used.get(rec["series_prefix"], used_tot)
        if is_ultra and ai_ultra_enabled:
            if 9.5 <= p_max <= 10.5 and ai_ultra_monthly_usd > 15.0:
                face_val = 10.0
            else:
                face_val = max(round(ai_ultra_monthly_usd, 4), used_tot) if p_max >= 50.0 or rec["first_invoice_month"] == current_invoice_month else max(used_tot, round(ai_ultra_monthly_usd, 4))
        else:
            face_val = used_tot

        has_later_uncredited = any(
            d_str > rec["last_day"] and vals["net_before_uncredited"] > 0.05
            for d_str, vals in acct_day_totals.items()
        )
        if used_tot >= face_val - 0.05:
            status = "exhausted"
            remaining = 0.0
        elif has_later_uncredited:
            status = "expired"
            remaining = 0.0
        elif rec["last_invoice_month"] and rec["last_invoice_month"] < current_invoice_month and not ai_ultra_rollover_enabled:
            status = "expired"
            remaining = 0.0
        else:
            status = "active"
            remaining = round(max(0.0, face_val - used_tot), 4)

        is_rollover = bool(rec["first_invoice_month"] and rec["first_invoice_month"] < current_invoice_month)
        display_name = (
            f"Google AI Ultra (${face_val:.0f}/mo)"
            if is_ultra and face_val >= 50.0
            else rec["name"]
        )
        grants.append(
            {
                "id": rec["credit_id"],
                "source": "bigquery",
                "name": display_name,
                "raw_name": rec["name"],
                "is_ultra": is_ultra,
                "is_rollover": is_rollover,
                "face_value_usd": round(face_val, 4),
                "used_total_usd": used_tot,
                "remaining_usd": remaining,
                "first_day": rec["first_day"],
                "last_day": rec["last_day"],
                "first_invoice_month": rec["first_invoice_month"],
                "last_invoice_month": rec["last_invoice_month"],
                "status": status,
                "used_by_day": {k: round(v, 6) for k, v in rec["used_by_day"].items()},
                "used_by_month": {k: round(v, 4) for k, v in rec["used_by_month"].items()},
            }
        )

    ultra_grants = [g for g in grants if g["is_ultra"]]
    high_ultra = [g for g in ultra_grants if g["face_value_usd"] >= max(50.0, 0.5 * ai_ultra_monthly_usd)]
    ref_list = high_ultra or ultra_grants
    inferred_grant_day: int | None = None
    if ref_list:
        newest = max(ref_list, key=lambda g: (g["first_day"], g["id"]))
        try:
            inferred_grant_day = max(1, min(28, date.fromisoformat(newest["first_day"]).day))
        except Exception:
            inferred_grant_day = None

    return {
        "grants": grants,
        "grants_by_id": {g["id"]: g for g in grants},
        "inferred_grant_day": inferred_grant_day,
        "dropped_this_month": any(g["first_invoice_month"] == current_invoice_month for g in ultra_grants),
    }


def _evaluate_manual_credits(
    manual_credits_cfg: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]],
    bq_grants_by_id: dict[str, dict[str, Any]],
    *,
    today_iso: str,
) -> dict[str, Any]:
    """Allocate BQ promo usage to manual/rollover credits cleanly by day (FIFO)."""
    # Collect promo usage by day split by credit_id
    promo_by_day_cid: dict[str, dict[str, float]] = {}
    for row in credit_rows:
        day_str = str(row.get("pt_day") or "").strip()
        cid = str(row.get("credit_id") or "").strip()
        amt = max(0.0, -float(row.get("credit_usd") or 0.0))
        if not day_str or amt <= 0.0:
            continue
        day_map = promo_by_day_cid.setdefault(day_str, {})
        day_map[cid] = day_map.get(cid, 0.0) + amt

    active_cfg = [c for c in manual_credits_cfg if isinstance(c, dict) and c.get("active", True)]
    ordered = sorted(
        active_cfg,
        key=lambda c: (str(c.get("expires_on") or "9999-12-31"), str(c.get("start_date") or today_iso), str(c.get("id") or "")),
    )

    states: list[dict[str, Any]] = [
        {
            "id": str(c["id"]),
            "source": "manual",
            "name": str(c["name"]),
            "is_ultra": False,
            "is_rollover": True,
            "face_value_usd": round(float(c["initial_usd"]), 4),
            "remaining": float(c["initial_usd"]),
            "used_total": 0.0,
            "start_date": str(c["start_date"]),
            "expires_on": c.get("expires_on"),
            "match_credit_id": c.get("match_credit_id"),
            "used_by_day": {},
        }
        for c in ordered
    ]

    for day_str in sorted(promo_by_day_cid):
        day_map = dict(promo_by_day_cid[day_str])
        # First pass: explicit credit_id matches
        for st in states:
            mcid = st["match_credit_id"]
            if not mcid or st["remaining"] <= 0.0:
                continue
            if day_str < st["start_date"]:
                continue
            if st["expires_on"] and day_str > st["expires_on"]:
                continue
            avail = day_map.get(mcid, 0.0)
            if avail <= 0.0:
                continue
            take = min(st["remaining"], avail)
            st["remaining"] -= take
            st["used_total"] += take
            st["used_by_day"][day_str] = st["used_by_day"].get(day_str, 0.0) + take
            day_map[mcid] = avail - take

        # Second pass: unmatched promo usage on grants that aren't claimed as full Ultra drops on that day
        # (any promo from non-Ultra credit_ids OR fallback promo usage when no matched credit_id set)
        unmatched_pool = sum(
            amt
            for cid, amt in day_map.items()
            if amt > 0.0 and not (bq_grants_by_id.get(cid) or {}).get("is_ultra", False)
        )
        if unmatched_pool <= 0.0:
            continue
        for st in states:
            if st["match_credit_id"] or st["remaining"] <= 0.0 or unmatched_pool <= 0.0:
                continue
            if day_str < st["start_date"]:
                continue
            if st["expires_on"] and day_str > st["expires_on"]:
                continue
            take = min(st["remaining"], unmatched_pool)
            st["remaining"] -= take
            st["used_total"] += take
            st["used_by_day"][day_str] = st["used_by_day"].get(day_str, 0.0) + take
            unmatched_pool -= take

    manual_grants: list[dict[str, Any]] = []
    for st in states:
        exp = st["expires_on"]
        is_expired = bool(exp and today_iso > exp and st["remaining"] > 0.005)
        rem = 0.0 if is_expired else round(max(0.0, st["remaining"]), 4)
        used = round(st["used_total"], 4)
        if is_expired:
            status = "expired"
        elif rem <= 0.005:
            status = "exhausted"
        elif used > 0.005:
            status = "draining"
        else:
            status = "active"
        used_days = sorted(st["used_by_day"].keys())
        manual_grants.append(
            {
                "id": st["id"],
                "source": "manual",
                "name": st["name"],
                "raw_name": st["name"],
                "is_ultra": False,
                "is_rollover": True,
                "face_value_usd": st["face_value_usd"],
                "used_total_usd": used,
                "remaining_usd": rem,
                "first_day": st["start_date"],
                "last_day": used_days[-1] if used_days else None,
                "expires_on": exp,
                "match_credit_id": st["match_credit_id"],
                "status": status,
                "used_by_day": {k: round(v, 6) for k, v in st["used_by_day"].items()},
            }
        )
    return {"manual_grants": manual_grants}


def compute_billing_report(
    usage_rows: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]],
    *,
    billing_state: dict[str, Any] | None = None,
    active_project: str = "",
    scope: str = "all",
    months: int = 6,
    today_str: str | None = None,
    source: str = "bigquery",
    table_fqn: str = "",
    queried_at: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Compute statement-based GCP billing breakdowns, daily reset curve, and hybrid credit drain."""
    st = _sanitize_billing_state(billing_state or {})
    scope_clean = scope if scope in {"all", "project", "compute"} else "all"
    months_n = max(1, min(24, int(months)))
    today = _billing_today(st["billing_timezone"], today_str=today_str)
    today_iso = today.isoformat()
    current_ym = f"{today.year:04d}{today.month:02d}"
    last_ym = _shift_month(current_ym, -1)

    available_projects = sorted(
        {str(r.get("project_id") or "").strip() for r in usage_rows if str(r.get("project_id") or "").strip()}
    )

    # 1) Account-level daily totals (needed to detect expired partial grants & credit pool drain)
    acct_day_totals: dict[str, dict[str, float]] = {}
    for row in usage_rows:
        day_str = str(row.get("pt_day") or "").strip()
        if not day_str:
            continue
        gross = float(row.get("gross_usd") or 0.0)
        promo = max(0.0, -float(row.get("promo_usd") or 0.0))
        disc = max(0.0, -float(row.get("discount_usd") or 0.0))
        drec = acct_day_totals.setdefault(day_str, {"gross": 0.0, "promo": 0.0, "disc": 0.0, "net": 0.0, "net_before_uncredited": 0.0})
        drec["gross"] += gross
        drec["promo"] += promo
        drec["disc"] += disc
        drec["net"] += gross - promo - disc
        drec["net_before_uncredited"] = drec["net"]

    # 2) Analyze account-level BQ promo grants + manual rollover credits
    credit_analysis = _analyze_bq_credit_grants(
        credit_rows,
        acct_day_totals,
        ai_ultra_enabled=st["ai_ultra_enabled"],
        ai_ultra_monthly_usd=st["ai_ultra_monthly_usd"],
        ai_ultra_rollover_enabled=st["ai_ultra_rollover_enabled"],
        current_invoice_month=current_ym,
    )
    bq_grants: list[dict[str, Any]] = credit_analysis["grants"]
    bq_by_id: dict[str, dict[str, Any]] = credit_analysis["grants_by_id"]

    manual_eval = _evaluate_manual_credits(
        st["manual_credits"],
        credit_rows,
        bq_by_id,
        today_iso=today_iso,
    )
    manual_grants: list[dict[str, Any]] = manual_eval["manual_grants"]

    effective_grant_day = st["ai_ultra_grant_day"] or credit_analysis["inferred_grant_day"] or 1
    grant_day_source = (
        "configured"
        if st["ai_ultra_grant_day"] is not None
        else ("auto_bq" if credit_analysis["inferred_grant_day"] is not None else "default")
    )

    dropped_this_month = credit_analysis["dropped_this_month"]
    next_drop_date: str | None = None
    days_until_next_drop: int | None = None
    if st["ai_ultra_enabled"] and st["ai_ultra_monthly_usd"] > 0:
        if not dropped_this_month and today.day <= effective_grant_day:
            next_drop_date = _clamp_day_in_month(today.year, today.month, effective_grant_day)
        else:
            nxt_ym = _shift_month(current_ym, 1)
            next_drop_date = _clamp_day_in_month(int(nxt_ym[:4]), int(nxt_ym[4:6]), effective_grant_day)
        days_until_next_drop = (date.fromisoformat(next_drop_date) - today).days

    ultra_remaining_usd = round(
        sum(g["remaining_usd"] for g in bq_grants if g["is_ultra"] and g["status"] == "active" and not g["is_rollover"]),
        4,
    )
    bq_rollover_remaining_usd = round(
        sum(g["remaining_usd"] for g in bq_grants if g["status"] == "active" and (g["is_rollover"] or not g["is_ultra"])),
        4,
    )
    manual_rollover_remaining_usd = round(
        sum(g["remaining_usd"] for g in manual_grants if g["status"] in {"active", "draining"}),
        4,
    )
    rollover_remaining_usd = round(bq_rollover_remaining_usd + manual_rollover_remaining_usd, 4)
    total_remaining_credits = round(ultra_remaining_usd + rollover_remaining_usd, 4)

    # 3) Filter usage rows by selected scope for statements, weeks, and daily spend
    def _in_scope(row: dict[str, Any]) -> bool:
        if scope_clean == "project":
            return bool(active_project) and str(row.get("project_id") or "") == active_project
        if scope_clean == "compute":
            return str(row.get("service_name") or "") == "Compute Engine"
        return True

    scoped_rows = [r for r in usage_rows if _in_scope(r)]

    # Group scoped rows by invoice_month & (invoice_month, pt_day)
    month_buckets: dict[str, dict[str, Any]] = {}
    day_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for row in scoped_rows:
        ym = str(row.get("invoice_month") or "").strip()
        day_str = str(row.get("pt_day") or "").strip()
        if not ym or not day_str:
            continue
        svc = str(row.get("service_name") or "Other").strip() or "Other"
        is_spot = str(row.get("is_spot") or "0") in {"1", "true", "True"}
        gross = float(row.get("gross_usd") or 0.0)
        promo = max(0.0, -float(row.get("promo_usd") or 0.0))
        disc = max(0.0, -float(row.get("discount_usd") or 0.0))
        net = gross - promo - disc

        mb = month_buckets.setdefault(
            ym,
            {"gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0, "services": {}},
        )
        mb["gross"] += gross
        mb["disc"] += disc
        mb["promo"] += promo
        mb["net"] += net
        if is_spot:
            mb["spot_gross"] += gross
        ms = mb["services"].setdefault(svc, {"gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0})
        ms["gross"] += gross
        ms["disc"] += disc
        ms["promo"] += promo
        ms["net"] += net
        if is_spot:
            ms["spot_gross"] += gross

        db = day_buckets.setdefault(
            (ym, day_str),
            {"invoice_month": ym, "date": day_str, "gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0, "services": {}},
        )
        db["gross"] += gross
        db["disc"] += disc
        db["promo"] += promo
        db["net"] += net
        if is_spot:
            db["spot_gross"] += gross
        ds = db["services"].setdefault(svc, {"gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0})
        ds["gross"] += gross
        ds["disc"] += disc
        ds["promo"] += promo
        ds["net"] += net
        if is_spot:
            ds["spot_gross"] += gross

    # Always include current open statement even on day 1 with $0 spend
    month_buckets.setdefault(current_ym, {"gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0, "services": {}})
    # Include all days from current month start through today
    cur_first = date(today.year, today.month, 1)
    d_cursor = cur_first
    while d_cursor <= today:
        day_buckets.setdefault(
            (current_ym, d_cursor.isoformat()),
            {"invoice_month": current_ym, "date": d_cursor.isoformat(), "gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0, "services": {}},
        )
        d_cursor += timedelta(days=1)

    selected_months = sorted(month_buckets.keys(), reverse=True)[:months_n]
    if current_ym not in selected_months:
        selected_months = [current_ym] + selected_months[:-1]

    # 4) Build monthly statements with settlement/payment status
    statements: list[dict[str, Any]] = []
    statements_by_ym: dict[str, dict[str, Any]] = {}
    autopay_day = st["autopay_day"]
    stored_payments = st.get("statement_payments") or {}

    for ym in selected_months:
        mb = month_buckets[ym]
        gross = round(mb["gross"], 4)
        disc = round(mb["disc"], 4)
        promo = round(mb["promo"], 4)
        net_due = round(mb["net"], 4)
        spot_gross = round(mb["spot_gross"], 4)
        is_current = ym == current_ym
        next_ym = _shift_month(ym, 1)
        expected_pay_date = (
            _clamp_day_in_month(int(next_ym[:4]), int(next_ym[4:6]), autopay_day)
            if autopay_day > 0
            else None
        )

        if is_current:
            stmt_status = "open"
            payment = {"paid": False, "paid_date": None, "expected_pay_date": expected_pay_date, "manual": False, "auto": False}
        elif ym in stored_payments:
            rec = stored_payments[ym]
            is_paid = bool(rec.get("paid"))
            stmt_status = "paid" if is_paid else "pending_payment"
            payment = {
                "paid": is_paid,
                "paid_date": rec.get("paid_date") if is_paid else None,
                "expected_pay_date": expected_pay_date,
                "manual": True,
                "auto": False,
            }
        elif net_due <= 0.005:
            stmt_status = "zero_due"
            payment = {"paid": True, "paid_date": None, "expected_pay_date": None, "manual": False, "auto": True}
        elif expected_pay_date and today_iso >= expected_pay_date:
            stmt_status = "paid"
            payment = {"paid": True, "paid_date": expected_pay_date, "expected_pay_date": expected_pay_date, "manual": False, "auto": True}
        else:
            stmt_status = "pending_payment"
            payment = {"paid": False, "paid_date": None, "expected_pay_date": expected_pay_date, "manual": False, "auto": False}

        svc_rows = []
        for svc_name, sv in sorted(mb["services"].items(), key=lambda kv: (-kv[1]["gross"], kv[0])):
            pct = round((sv["gross"] / gross) * 100.0, 1) if gross > 0 else 0.0
            svc_rows.append(
                {
                    "service": svc_name,
                    "gross_usd": round(sv["gross"], 4),
                    "discount_usd": round(sv["disc"], 4),
                    "promo_usd": round(sv["promo"], 4),
                    "net_usd": round(sv["net"], 4),
                    "spot_gross_usd": round(sv["spot_gross"], 4),
                    "pct_of_gross": pct,
                }
            )

        stmt_obj: dict[str, Any] = {
            "invoice_month": ym,
            "label": _month_label(ym),
            "short_label": _month_label(ym, short=True),
            "is_current": is_current,
            "status": stmt_status,
            "gross_usd": gross,
            "discount_usd": disc,
            "promo_usd": promo,
            "net_due_usd": net_due,
            "spot_gross_usd": spot_gross,
            "payment": payment,
            "services": svc_rows,
        }
        if is_current:
            days_in_m = calendar.monthrange(today.year, today.month)[1]
            days_elapsed = max(1, today.day)
            stmt_obj["days_elapsed"] = days_elapsed
            stmt_obj["days_in_month"] = days_in_m
            stmt_obj["daily_avg_net_usd"] = round(net_due / days_elapsed, 4)
            stmt_obj["daily_avg_gross_usd"] = round(gross / days_elapsed, 4)
            stmt_obj["projected_month_gross_usd"] = round((gross / days_elapsed) * days_in_m, 2)
        statements.append(stmt_obj)
        statements_by_ym[ym] = stmt_obj

    # Ensure 1st of every included statement month & statement payment dates exist on timeline
    selected_ym_set = set(selected_months)
    for ym in selected_months:
        first_day = f"{ym[:4]}-{ym[4:6]}-01"
        day_buckets.setdefault(
            (ym, first_day),
            {"invoice_month": ym, "date": first_day, "gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0, "services": {}},
        )
        stmt = statements_by_ym[ym]
        pdate = (stmt.get("payment") or {}).get("paid_date")
        if stmt["payment"].get("paid") and pdate and stmt["net_due_usd"] > 0.005:
            pdate_ym = pdate[:4] + pdate[5:7]
            if pdate_ym in selected_ym_set:
                day_buckets.setdefault(
                    (pdate_ym, pdate),
                    {"invoice_month": pdate_ym, "date": pdate, "gross": 0.0, "disc": 0.0, "promo": 0.0, "net": 0.0, "spot_gross": 0.0, "services": {}},
                )

    # 5) Chronological simulation of credit pool drain & running statement balance (with 1st-of-month resets)
    filtered_keys = sorted(
        [k for k in day_buckets if k[0] in selected_ym_set],
        key=lambda k: (k[0], k[1]),
    )
    bq_grants_chron = sorted(bq_grants, key=lambda g: (g["first_day"], g["id"]))
    manual_grants_chron = sorted(manual_grants, key=lambda g: (g["first_day"], g["id"]))

    def _account_credit_snapshot_end_of_day(day_str: str) -> dict[str, Any]:
        ultra_bal = 0.0
        rollover_bal = 0.0
        for g in bq_grants_chron:
            if day_str < g["first_day"]:
                continue
            used_to_date = sum(amt for d, amt in g["used_by_day"].items() if d <= day_str)
            rem = max(0.0, g["face_value_usd"] - used_to_date)
            if g["status"] in {"expired", "exhausted"} and g["last_day"] and day_str >= g["last_day"]:
                rem = 0.0
            if rem > 0.0001:
                if g["is_ultra"] and not g["is_rollover"]:
                    ultra_bal += rem
                else:
                    rollover_bal += rem
        for mc in manual_grants_chron:
            if day_str < mc["first_day"]:
                continue
            if mc.get("expires_on") and day_str > str(mc["expires_on"]):
                continue
            used_to_date = sum(amt for d, amt in mc["used_by_day"].items() if d <= day_str)
            rem = max(0.0, mc["face_value_usd"] - used_to_date)
            if rem > 0.0001:
                rollover_bal += rem
        return {
            "ultra_remaining_usd": round(ultra_bal, 4),
            "rollover_remaining_usd": round(rollover_bal, 4),
            "total_remaining_usd": round(ultra_bal + rollover_bal, 4),
        }

    # Index events by date (attached to the matching invoice_month when possible, or primary row)
    paid_events_by_date: dict[str, list[dict[str, Any]]] = {}
    for stmt in statements:
        pdate = (stmt.get("payment") or {}).get("paid_date")
        if stmt["payment"].get("paid") and pdate and stmt["net_due_usd"] > 0.005:
            paid_events_by_date.setdefault(pdate, []).append(
                {
                    "type": "statement_paid",
                    "label": f"Paid {stmt['short_label']} (${stmt['net_due_usd']:.2f})",
                    "amount_usd": round(stmt["net_due_usd"], 2),
                    "invoice_month": stmt["invoice_month"],
                }
            )

    running_by_ym: dict[str, float] = {}
    emitted_reset_ym: set[str] = set()
    emitted_grant_starts: set[str] = set()
    emitted_grant_ends: set[str] = set()
    emitted_manual_starts: set[str] = set()
    emitted_paid_dates: set[str] = set()

    days_chron: list[dict[str, Any]] = []
    for ym, day_str in filtered_keys:
        db = day_buckets[(ym, day_str)]
        prev_running = running_by_ym.get(ym, 0.0)
        new_running = round(prev_running + db["net"], 4)
        running_by_ym[ym] = new_running

        events: list[dict[str, Any]] = []
        expected_ym_from_day = day_str[:4] + day_str[5:7]
        if ym not in emitted_reset_ym:
            emitted_reset_ym.add(ym)
            events.append({"type": "billing_reset", "label": f"Reset · {_month_label(ym, short=True)} $0.00"})

        if day_str not in emitted_paid_dates and day_str in paid_events_by_date and expected_ym_from_day == ym:
            emitted_paid_dates.add(day_str)
            events.extend(paid_events_by_date[day_str])

        for g in bq_grants_chron:
            if g["id"] not in emitted_grant_starts and g["first_day"] == day_str:
                emitted_grant_starts.add(g["id"])
                lbl = f"+${g['face_value_usd']:.0f} AI Ultra Credit" if g["is_ultra"] else f"+${g['face_value_usd']:.2f} {g['name']}"
                events.append({"type": "credit_drop", "label": lbl, "amount_usd": round(g["face_value_usd"], 2)})
            if g["id"] not in emitted_grant_ends and g["status"] == "exhausted" and g["last_day"] == day_str:
                emitted_grant_ends.add(g["id"])
                events.append({"type": "credit_exhausted", "label": "Credit Drained"})

        for mc in manual_grants_chron:
            if mc["id"] not in emitted_manual_starts and mc["first_day"] == day_str:
                emitted_manual_starts.add(mc["id"])
                events.append({"type": "rollover_start", "label": f"+${mc['face_value_usd']:.2f} {mc['name']}", "amount_usd": round(mc["face_value_usd"], 2)})

        cred_snap = _account_credit_snapshot_end_of_day(day_str)
        day_svcs = [
            {
                "service": sname,
                "gross_usd": round(sv["gross"], 4),
                "discount_usd": round(sv["disc"], 4),
                "promo_usd": round(sv["promo"], 4),
                "net_usd": round(sv["net"], 4),
            }
            for sname, sv in sorted(db["services"].items(), key=lambda kv: (-kv[1]["gross"], kv[0]))[:6]
        ]

        days_chron.append(
            {
                "date": day_str,
                "short_date": _short_date_label(day_str),
                "invoice_month": ym,
                "statement_label": _month_label(ym, short=True),
                "is_current_statement": ym == current_ym,
                "is_reset_day": any(e["type"] == "billing_reset" for e in events),
                "gross_usd": round(db["gross"], 4),
                "discount_usd": round(db["disc"], 4),
                "promo_usd": round(db["promo"], 4),
                "net_usd": round(db["net"], 4),
                "spot_gross_usd": round(db["spot_gross"], 4),
                "running_statement_balance_usd": new_running,
                "credit_remaining_usd": cred_snap["total_remaining_usd"],
                "ultra_remaining_usd": cred_snap["ultra_remaining_usd"],
                "rollover_remaining_usd": cred_snap["rollover_remaining_usd"],
                "events": events,
                "services": day_svcs,
            }
        )

    # 6) Weekly rollup (Mon-Sun ISO weeks, newest first)
    week_buckets: dict[str, dict[str, Any]] = {}
    for row in days_chron:
        d = date.fromisoformat(row["date"])
        iso_year, iso_week, _ = d.isocalendar()
        wkey = f"{iso_year}-W{iso_week:02d}"
        mon = d - timedelta(days=d.weekday())
        sun = mon + timedelta(days=6)
        wb = week_buckets.setdefault(
            wkey,
            {
                "week_key": wkey,
                "start_date": mon.isoformat(),
                "end_date": sun.isoformat(),
                "label": f"{_short_date_label(mon.isoformat())} – {_short_date_label(sun.isoformat())}",
                "gross": 0.0,
                "disc": 0.0,
                "promo": 0.0,
                "net": 0.0,
                "spot_gross": 0.0,
                "dates": set(),
                "services": {},
            },
        )
        wb["gross"] += row["gross_usd"]
        wb["disc"] += row["discount_usd"]
        wb["promo"] += row["promo_usd"]
        wb["net"] += row["net_usd"]
        wb["spot_gross"] += row["spot_gross_usd"]
        wb["dates"].add(row["date"])
        for sv in row["services"]:
            wb["services"][sv["service"]] = wb["services"].get(sv["service"], 0.0) + sv["gross_usd"]

    weeks: list[dict[str, Any]] = []
    for wkey in sorted(week_buckets.keys(), reverse=True):
        wb = week_buckets[wkey]
        dcnt = max(1, len(wb["dates"]))
        top_svcs = [
            {"service": k, "gross_usd": round(v, 2)}
            for k, v in sorted(wb["services"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        weeks.append(
            {
                "week_key": wkey,
                "label": wb["label"],
                "start_date": wb["start_date"],
                "end_date": wb["end_date"],
                "days_count": dcnt,
                "gross_usd": round(wb["gross"], 4),
                "discount_usd": round(wb["disc"], 4),
                "promo_usd": round(wb["promo"], 4),
                "net_usd": round(wb["net"], 4),
                "spot_gross_usd": round(wb["spot_gross"], 4),
                "daily_avg_net_usd": round(wb["net"] / dcnt, 4),
                "top_services": top_svcs,
            }
        )

    # Combine grants for ledger display (manual credits first, then newest BQ grants)
    combined_grants = [
        {k: v for k, v in g.items() if k not in {"used_by_day", "used_by_month", "series_prefix"}}
        for g in (manual_grants + sorted(bq_grants, key=lambda x: (x["first_day"], x["id"]), reverse=True))
    ]

    cur_stmt = statements_by_ym.get(current_ym)
    last_stmt = statements_by_ym.get(last_ym)
    if last_stmt is None:
        closed = [s for s in statements if not s["is_current"]]
        last_stmt = closed[0] if closed else None

    chart_days = days_chron[-35:]
    days_desc = list(reversed(days_chron))

    return {
        "mode": "billing",
        "source": source,
        "table_fqn": table_fqn,
        "project": active_project,
        "scope": scope_clean,
        "timezone": st["billing_timezone"],
        "today": today_iso,
        "queried_at": queried_at or _utc_iso(),
        "error": error,
        "available_projects": available_projects,
        "settings": st,
        "current_statement": cur_stmt,
        "last_statement": last_stmt,
        "credits": {
            "ai_ultra_enabled": st["ai_ultra_enabled"],
            "ai_ultra_monthly_usd": st["ai_ultra_monthly_usd"],
            "effective_grant_day": effective_grant_day,
            "inferred_grant_day": credit_analysis["inferred_grant_day"],
            "grant_day_source": grant_day_source,
            "rollover_enabled": st["ai_ultra_rollover_enabled"],
            "dropped_this_month": dropped_this_month,
            "drop_status": "active_this_month" if dropped_this_month else "expected_next_drop",
            "next_drop_date": next_drop_date,
            "days_until_next_drop": days_until_next_drop,
            "ultra_remaining_usd": ultra_remaining_usd,
            "rollover_remaining_usd": rollover_remaining_usd,
            "total_remaining_usd": total_remaining_credits,
            "grants": combined_grants,
        },
        "statements": statements,
        "weeks": weeks,
        "days": days_desc,
        "chart_days": chart_days,
    }


def query_gcp_billing_report(
    *,
    project: str | None = None,
    scope: str = "all",
    months: int = 6,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Query live BigQuery billing export via REST and compute statements, daily resets, and credit drain."""
    st = load_billing_state()
    proj = project or resolve_gcp_project() or ""
    if not proj and not st.get("billing_export_table"):
        return compute_billing_report(
            [],
            [],
            billing_state=st,
            active_project="",
            scope=scope,
            months=months,
            source="unconfigured",
            table_fqn="",
            error=None,
        )

    try:
        table_fqn = discover_billing_export_table(
            proj or None,
            configured_table=st.get("billing_export_table", ""),
            force_refresh=force_refresh,
        )
        if not table_fqn:
            return compute_billing_report(
                [],
                [],
                billing_state=st,
                active_project=proj,
                scope=scope,
                months=months,
                source="unconfigured",
                table_fqn="",
                error=None,
            )
        query_proj = proj or table_fqn.split(".", 1)[0]
        raw = _fetch_bq_billing_raw(
            query_proj,
            table_fqn,
            st["billing_timezone"],
            min_months=max(12, months),
            force_refresh=force_refresh,
        )
        return compute_billing_report(
            raw["usage_rows"],
            raw["credit_rows"],
            billing_state=st,
            active_project=proj,
            scope=scope,
            months=months,
            source="bigquery",
            table_fqn=table_fqn,
            queried_at=raw.get("queried_at"),
            error=None,
        )
    except Exception as exc:
        return compute_billing_report(
            [],
            [],
            billing_state=st,
            active_project=proj,
            scope=scope,
            months=months,
            source="error",
            table_fqn=st.get("billing_export_table", ""),
            error=str(exc),
        )


def get_cached_billing_summary(project: str | None = None) -> dict[str, Any] | None:
    """Return billing report immediately if BigQuery data is already warm in memory cache."""
    st = load_billing_state()
    proj = project or resolve_gcp_project() or ""
    tz = st["billing_timezone"]
    table_fqn = st.get("billing_export_table", "")
    if not table_fqn and proj:
        with _BILLING_CACHE_LOCK:
            t_cached = _BILLING_TABLE_CACHE.get(proj)
            if t_cached and (time.monotonic() - t_cached[0]) < 600.0:
                table_fqn = t_cached[1]
    if not table_fqn:
        return None
    query_proj = proj or table_fqn.split(".", 1)[0]
    with _BILLING_CACHE_LOCK:
        d_cached = _BILLING_DATA_CACHE.get((query_proj, table_fqn, tz, 12))
        if not d_cached or (time.monotonic() - d_cached[0]) >= 120.0:
            return None
        raw = d_cached[1]
    return compute_billing_report(
        raw["usage_rows"],
        raw["credit_rows"],
        billing_state=st,
        active_project=proj,
        scope="all",
        months=6,
        source="bigquery",
        table_fqn=table_fqn,
        queried_at=raw.get("queried_at"),
        error=None,
    )


def _run_cmd(argv: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def has_live_gcloud() -> tuple[bool, str]:
    """Check (cached) whether gcloud CLI is installed and has an active project."""
    global _GCLOUD_CACHE
    env_proj = os.environ.get("SPOT_GCP_PROJECT", "").strip()
    if env_proj:
        return True, env_proj
    if _GCLOUD_CACHE is not None:
        return _GCLOUD_CACHE
    if not shutil.which("gcloud"):
        _GCLOUD_CACHE = (False, "")
        return _GCLOUD_CACHE
    try:
        res = _run_cmd(["gcloud", "config", "get-value", "project"], timeout=10)
        proj = res.stdout.strip()
        if res.returncode == 0 and proj and proj != "(unset)":
            _GCLOUD_CACHE = (True, proj)
            return _GCLOUD_CACHE
    except Exception:
        pass
    _GCLOUD_CACHE = (False, "")
    return _GCLOUD_CACHE


def resolve_gcp_project(explicit: str | None = None) -> str:
    """Resolve active GCP project from argument, env var, or gcloud config."""
    if explicit:
        return explicit.strip()
    ok, proj = has_live_gcloud()
    if ok and proj:
        return proj
    if not shutil.which("gcloud"):
        raise RuntimeError("gcloud CLI not found on PATH and SPOT_GCP_PROJECT is unset")
    raise RuntimeError("No active GCP project configured. Run 'gcloud config set project <PROJECT_ID>' or set SPOT_GCP_PROJECT.")


def _adc_credentials_path() -> Path:
    explicit = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".config" / "gcloud" / "application_default_credentials.json"


def _token_cache_margin(ttl_s: float) -> float:
    if ttl_s <= 15.0:
        return max(1.0, ttl_s * 0.2)
    return min(300.0, max(15.0, ttl_s / 6.0))


def _query_tokeninfo_ttl(tok: str) -> int | None:
    """Query OAuth2 tokeninfo endpoint to inspect remaining lifetime in seconds; returns None if unreachable."""
    req = urllib.request.Request(
        f"https://oauth2.googleapis.com/tokeninfo?access_token={urllib.parse.quote(tok, safe='')}",
        headers={"Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("expires_in") is not None:
                return max(0, int(data["expires_in"]))
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            return 0
    except Exception:
        return None
    return None


def get_access_token(force_refresh: bool = False, *, if_matches: str | None = None) -> str:
    """Return a cached OAuth2 bearer token, refreshing before expiry via metadata, ADC, or gcloud."""
    global _TOKEN_CACHE, _TOKEN_CACHE_TTL, _METADATA_UNAVAILABLE
    with _TOKEN_LOCK:
        now = time.time()
        margin = _token_cache_margin(_TOKEN_CACHE_TTL)

        if force_refresh and if_matches is not None and _TOKEN_CACHE is not None:
            cached_tok, cached_exp = _TOKEN_CACHE
            if cached_tok and cached_tok != if_matches and now < cached_exp - margin:
                return cached_tok

        if not force_refresh and _TOKEN_CACHE is not None:
            tok, expires_at = _TOKEN_CACHE
            if tok and now < expires_at - margin:
                return tok

        prev_tok = _TOKEN_CACHE[0] if _TOKEN_CACHE is not None else if_matches
        if force_refresh:
            _TOKEN_CACHE = None

        # 1. GCE metadata server (fast 0.2s probe when running on GCE; memoize unavailability)
        if not _METADATA_UNAVAILABLE:
            try:
                req = urllib.request.Request(
                    "http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token",
                    headers={"Metadata-Flavor": "Google"},
                )
                with urllib.request.urlopen(req, timeout=0.2) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    tok = str(data.get("access_token") or "").strip()
                    if tok:
                        ttl = int(data.get("expires_in") or 3600)
                        _TOKEN_CACHE_TTL = float(max(1, ttl))
                        _TOKEN_CACHE = (tok, time.time() + ttl)
                        return tok
            except Exception:
                _METADATA_UNAVAILABLE = True

        # 2. Application Default Credentials (authorized_user refresh_token -> oauth2.googleapis.com/token)
        adc_path = _adc_credentials_path()
        if adc_path.is_file():
            try:
                adc = json.loads(adc_path.read_text(encoding="utf-8"))
                if (
                    isinstance(adc, dict)
                    and adc.get("type") == "authorized_user"
                    and adc.get("client_id")
                    and adc.get("client_secret")
                    and adc.get("refresh_token")
                ):
                    form = urllib.parse.urlencode(
                        {
                            "client_id": adc["client_id"],
                            "client_secret": adc["client_secret"],
                            "refresh_token": adc["refresh_token"],
                            "grant_type": "refresh_token",
                        }
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        "https://oauth2.googleapis.com/token",
                        data=form,
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        tok = str(data.get("access_token") or "").strip()
                        if tok:
                            ttl = int(data.get("expires_in") or 3600)
                            _TOKEN_CACHE_TTL = float(max(1, ttl))
                            _TOKEN_CACHE = (tok, time.time() + ttl)
                            return tok
            except Exception:
                pass

        # 3. Single gcloud auth print-access-token fallback (verify remaining lifetime via tokeninfo)
        if shutil.which("gcloud"):
            try:
                res = _run_cmd(["gcloud", "auth", "print-access-token"], timeout=15)
                tok = res.stdout.strip()
                if res.returncode == 0 and tok:
                    ttl_opt = _query_tokeninfo_ttl(tok)
                    if ttl_opt == 0:
                        raise RuntimeError("gcloud auth print-access-token returned an expired or invalid token; run 'gcloud auth login'.")
                    if force_refresh and prev_tok and tok == prev_tok:
                        if ttl_opt is None or ttl_opt <= 60:
                            # Do not cache an identical rejected/short-lived token
                            return tok
                        short_ttl = min(ttl_opt, 60)
                        _TOKEN_CACHE_TTL = float(short_ttl)
                        _TOKEN_CACHE = (tok, time.time() + short_ttl)
                        return tok
                    eff_ttl = float(ttl_opt) if ttl_opt is not None else 180.0
                    _TOKEN_CACHE_TTL = eff_ttl
                    _TOKEN_CACHE = (tok, time.time() + eff_ttl)
                    return tok
            except RuntimeError:
                raise
            except Exception:
                pass

        raise RuntimeError("Unable to obtain GCP OAuth2 access token via metadata, ADC, or gcloud.")


def _get_https_conn(host: str, timeout: int = 15) -> http.client.HTTPSConnection:
    conns = getattr(_HTTP_LOCAL, "conns", None)
    if conns is None:
        conns = {}
        _HTTP_LOCAL.conns = conns
    conn = conns.get(host)
    if conn is None or conn.timeout != timeout:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        conns[host] = conn
    return conn


def _drop_https_conn(host: str) -> None:
    conns = getattr(_HTTP_LOCAL, "conns", None)
    if isinstance(conns, dict):
        conn = conns.pop(host, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _https_json_request(
    host: str,
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: dict[str, Any] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Perform an HTTPS JSON request using a thread-local pooled TLS connection with separate reconnect and 401-refresh budgets."""
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    cur_token = token or get_access_token()
    reconnects = 0
    refreshed = False

    while True:
        headers = {
            "Authorization": f"Bearer {cur_token}",
            "Accept": "application/json",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn = _get_https_conn(host, timeout=timeout)
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except (http.client.HTTPException, OSError):
            _drop_https_conn(host)
            if reconnects < 1:
                reconnects += 1
                continue
            raise

        if resp.status == 401 and not refreshed:
            _drop_https_conn(host)
            cur_token = get_access_token(force_refresh=True, if_matches=cur_token)
            refreshed = True
            continue
        if resp.status < 200 or resp.status >= 300:
            detail = raw.decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"HTTPS {method} https://{host}{path} failed ({resp.status}): {detail}")
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {"items": parsed}


def resolve_ssh_keypair(create_if_missing: bool = True) -> tuple[Path, str]:
    """Return (private_key_path, public_key_text) for Spot instance SSH access."""
    ssh_dir = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh")))
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    priv = ssh_dir / "spot_instance_ed25519"
    pub = ssh_dir / "spot_instance_ed25519.pub"
    if not priv.exists() or not pub.exists():
        if not create_if_missing:
            return priv, ""
        res = _run_cmd(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "spot-instance-plugin", "-f", str(priv)],
            timeout=20,
        )
        if res.returncode != 0:
            raise RuntimeError(f"ssh-keygen failed: {res.stderr.strip()}")
    return priv, pub.read_text(encoding="utf-8").strip()


def resolve_ssh_user() -> str:
    """Resolve Linux username for GCE SSH metadata."""
    user = os.environ.get("SPOT_SSH_USER") or os.environ.get("USER") or "spotuser"
    return re.sub(r"[^a-zA-Z0-9_-]", "", user) or "spotuser"


_VALID_PUBKEY_PREFIXES = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-", "sk-ssh-", "sk-ecdsa-")
_SSHD_DIRECTIVE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*\s+[^\r\n;&|`$<>]+$")
_SSHD_FORBIDDEN_KEYS = {"match", "include"}

DEFAULT_SSHD_DIRECTIVES: list[tuple[str, str]] = [
    ("PubkeyAuthentication", "yes"),
    ("AuthorizedKeysFile", ".ssh/authorized_keys"),
    ("PasswordAuthentication", "no"),
    ("KbdInteractiveAuthentication", "no"),
    ("PermitRootLogin", "no"),
    ("AllowTcpForwarding", "yes"),
    ("AllowAgentForwarding", "no"),
    ("GatewayPorts", "no"),
    ("ClientAliveInterval", "30"),
    ("ClientAliveCountMax", "10"),
    ("TCPKeepAlive", "yes"),
    ("UseDNS", "no"),
    ("MaxSessions", "200"),
    ("MaxStartups", "200:30:400"),
]


def _is_valid_pubkey(line: str) -> bool:
    s = line.strip()
    if not s or "\n" in s or "\r" in s:
        return False
    return s.startswith(_VALID_PUBKEY_PREFIXES) and len(s.split()) >= 2


def collect_local_public_keys(
    extra_ssh_keys: list[str] | None = None,
    *,
    create_plugin_key: bool = False,
) -> list[str]:
    """Gather deduplicated OpenSSH public keys from SPOT_SSH_DIR, ~/.ssh, and extra_ssh_keys."""
    keys: list[str] = []
    seen_blobs: set[str] = set()

    def _add(raw_line: str) -> None:
        cleaned = raw_line.strip()
        if not _is_valid_pubkey(cleaned):
            return
        parts = cleaned.split()
        blob = f"{parts[0]} {parts[1]}"
        if blob not in seen_blobs:
            seen_blobs.add(blob)
            keys.append(cleaned)

    _, plugin_pub = resolve_ssh_keypair(create_if_missing=create_plugin_key)
    if plugin_pub:
        _add(plugin_pub)

    ssh_dir = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh")))
    search_dirs = [ssh_dir]
    home_ssh = Path.home() / ".ssh"
    if home_ssh != ssh_dir:
        search_dirs.append(home_ssh)

    for base in search_dirs:
        for fname in ("spot_instance_ed25519.pub", "id_ed25519.pub", "google_compute_engine.pub", "id_rsa.pub"):
            p = base / fname
            if p.is_file():
                try:
                    for line in p.read_text(encoding="utf-8").splitlines():
                        _add(line)
                except OSError:
                    pass

    for raw in extra_ssh_keys or []:
        text = str(raw or "").strip()
        if ":" in text.split(" ", 1)[0]:
            text = text.split(":", 1)[1].strip()
        _add(text)

    return keys


def ensure_ssh_config_include() -> dict[str, Any]:
    """Ensure SPOT_SSH_DIR/config includes config.d/*.conf at the top."""
    ssh_dir = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh")))
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    cfg_path = ssh_dir / "config"
    existing = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    include_pat = re.compile(r"^\s*Include\s+(?:~/\.ssh/)?config\.d/(?:\*\.conf|spot-instance\.conf)\b", re.IGNORECASE | re.MULTILINE)
    if include_pat.search(existing):
        return {"config_path": str(cfg_path), "include_ensured": True, "modified": False}

    new_text = "Include config.d/*.conf\n\n" + existing.lstrip()
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(new_text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(cfg_path)
    return {"config_path": str(cfg_path), "include_ensured": True, "modified": True}


def _resolve_ssh_aliases(name: str, ssh_alias_prefix: str = "spot-", ssh_aliases: list[str] | None = None) -> list[str]:
    """Resolve deduplicated OpenSSH Host aliases for a VM (defaulting to both prefixed and bare instance name)."""
    if ssh_aliases:
        resolved: list[str] = []
        for raw in ssh_aliases:
            expanded = str(raw or "").replace("{name}", name).strip()
            clean = re.sub(r"\s+", "-", expanded)
            if clean and clean not in resolved:
                resolved.append(clean)
        if resolved:
            return resolved
    aliases = [f"{ssh_alias_prefix}{name}", name] if ssh_alias_prefix else [name]
    return list(dict.fromkeys(aliases))


_KEY_TYPE_PREFIXES = (
    "ssh-ed25519 ",
    "ssh-rsa ",
    "ecdsa-sha2-",
    "sk-ssh-",
    "sk-ecdsa-",
    "ssh-dss ",
)


def cleanup_ssh_known_hosts(
    *,
    hostnames: list[str] | None = None,
    ips: list[str] | None = None,
    sanitize_gce_known_hosts: bool = True,
) -> dict[str, Any]:
    """Remove stale/reused host keys and sanitize malformed hostless lines in known_hosts & google_compute_known_hosts."""
    ssh_dir = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh")))
    tokens = [str(t).strip() for t in [*(hostnames or []), *(ips or [])] if str(t or "").strip()]
    removed = 0
    sanitized = 0
    touched: list[str] = []

    for fname in ("known_hosts", "google_compute_known_hosts"):
        path = ssh_dir / fname
        if not path.is_file():
            continue
        touched.append(str(path))
        if tokens and shutil.which("ssh-keygen"):
            for tok in tokens:
                _run_cmd(["ssh-keygen", "-R", tok, "-f", str(path)], timeout=5)
        try:
            orig_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        new_lines: list[str] = []
        tok_set = set(tokens)
        changed = False
        for ln in orig_lines:
            stripped = ln.strip()
            if not stripped or stripped.startswith("#"):
                new_lines.append(ln)
                continue
            parts = stripped.split()
            is_malformed = sanitize_gce_known_hosts and fname == "google_compute_known_hosts" and (
                stripped.startswith(_KEY_TYPE_PREFIXES) or len(parts) < 3
            )
            if is_malformed:
                sanitized += 1
                changed = True
                new_lines.append(f"# [spot-instance sanitized] {ln}")
                continue
            host_field = parts[0]
            host_items = {h.strip("[]").split(":", 1)[0] for h in host_field.split(",") if h}
            if tok_set and (host_items & tok_set):
                removed += 1
                changed = True
                continue
            new_lines.append(ln)

        if changed:
            tmp = path.with_suffix(".spot.tmp")
            tmp.write_text(("\n".join(new_lines) + "\n") if new_lines else "", encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(path)

    return {"removed_entries": removed, "sanitized_lines": sanitized, "files": touched}


def render_sshd_dropin(sshd_config: dict[str, Any] | None = None) -> str:
    """Render validated /etc/ssh/sshd_config.d/99-spot-native.conf content."""
    cfg = dict(sshd_config or {})
    use_defaults = bool(cfg.get("use_defaults", True))
    directives: dict[str, str] = {}
    order: list[str] = []

    def _set_dir(key: str, val: str) -> None:
        if key not in directives:
            order.append(key)
        directives[key] = val

    if use_defaults:
        for k, v in DEFAULT_SSHD_DIRECTIVES:
            _set_dir(k, v)

    if "pubkey_auth" in cfg and cfg["pubkey_auth"] is not None:
        _set_dir("PubkeyAuthentication", "yes" if cfg["pubkey_auth"] else "no")
    if "password_auth" in cfg and cfg["password_auth"] is not None:
        _set_dir("PasswordAuthentication", "yes" if cfg["password_auth"] else "no")
    if "kbd_interactive_auth" in cfg and cfg["kbd_interactive_auth"] is not None:
        _set_dir("KbdInteractiveAuthentication", "yes" if cfg["kbd_interactive_auth"] else "no")
    if cfg.get("permit_root_login") is not None:
        prl = str(cfg["permit_root_login"]).strip().lower()
        if prl not in {"no", "prohibit-password", "yes"}:
            raise ValueError("permit_root_login must be 'no', 'prohibit-password', or 'yes'")
        _set_dir("PermitRootLogin", prl)
    if "allow_tcp_forwarding" in cfg and cfg["allow_tcp_forwarding"] is not None:
        _set_dir("AllowTcpForwarding", "yes" if cfg["allow_tcp_forwarding"] else "no")
    if "allow_agent_forwarding" in cfg and cfg["allow_agent_forwarding"] is not None:
        _set_dir("AllowAgentForwarding", "yes" if cfg["allow_agent_forwarding"] else "no")
    if "tcp_keep_alive" in cfg and cfg["tcp_keep_alive"] is not None:
        _set_dir("TCPKeepAlive", "yes" if cfg["tcp_keep_alive"] else "no")
    if "use_dns" in cfg and cfg["use_dns"] is not None:
        _set_dir("UseDNS", "yes" if cfg["use_dns"] else "no")
    if cfg.get("gateway_ports") is not None:
        gp = str(cfg["gateway_ports"]).strip().lower()
        if gp not in {"no", "yes", "clientspecified"}:
            raise ValueError("gateway_ports must be 'no', 'yes', or 'clientspecified'")
        _set_dir("GatewayPorts", gp)
    if cfg.get("client_alive_interval") is not None:
        cai = int(cfg["client_alive_interval"])
        if cai < 5 or cai > 600:
            raise ValueError("client_alive_interval must be between 5 and 600")
        _set_dir("ClientAliveInterval", str(cai))
    if cfg.get("client_alive_count_max") is not None:
        cac = int(cfg["client_alive_count_max"])
        if cac < 1 or cac > 30:
            raise ValueError("client_alive_count_max must be between 1 and 30")
        _set_dir("ClientAliveCountMax", str(cac))
    if cfg.get("max_sessions") is not None:
        ms = int(cfg["max_sessions"])
        if ms < 1 or ms > 1000:
            raise ValueError("max_sessions must be between 1 and 1000")
        _set_dir("MaxSessions", str(ms))
    if cfg.get("max_startups") is not None:
        mstart = str(cfg["max_startups"]).strip()
        if not re.match(r"^\d+(?::\d+:\d+)?$", mstart):
            raise ValueError("max_startups must be '<count>' or '<start>:<rate>:<full>'")
        _set_dir("MaxStartups", mstart)
    if cfg.get("port") is not None:
        port_num = int(cfg["port"])
        if port_num != 22 and (port_num < 1024 or port_num > 65535):
            raise ValueError("port must be 22 or between 1024 and 65535")
        _set_dir("Port", str(port_num))

    raw_custom = cfg.get("custom_lines")
    custom_items: list[str] = []
    if isinstance(raw_custom, str):
        custom_items = raw_custom.splitlines()
    elif isinstance(raw_custom, list):
        custom_items = [str(x) for x in raw_custom]

    for raw_line in custom_items:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if not _SSHD_DIRECTIVE_RE.match(line):
            raise ValueError(f"Invalid sshd directive line: {line!r}")
        key = line.split(None, 1)[0]
        val = line.split(None, 1)[1].strip()
        if key.lower() in _SSHD_FORBIDDEN_KEYS:
            raise ValueError(f"Directive '{key}' is not permitted in 99-spot-native.conf")
        _set_dir(key, val)

    lines = ["# Managed by spot-instance plugin (99-spot-native.conf)"]
    for k in order:
        lines.append(f"{k} {directives[k]}")
    return "\n".join(lines) + "\n"


def build_sshd_apply_script(
    dropin_text: str,
    ssh_user: str,
    pubkeys: list[str],
    *,
    as_root: bool = False,
) -> str:
    """Build a safe remote shell script that installs pubkeys, writes 99-spot-native.conf, validates via sshd -t, and reloads sshd."""
    clean_user = re.sub(r"[^a-zA-Z0-9_-]", "", ssh_user or "") or resolve_ssh_user()
    sudo = "" if as_root else "sudo "
    valid_keys = [k.strip() for k in pubkeys if _is_valid_pubkey(k)]
    keys_block = "\n".join(valid_keys)

    lines = [
        "set -euo pipefail",
        f"TARGET_USER={json.dumps(clean_user)}",
        'if ! id -u "$TARGET_USER" >/dev/null 2>&1; then',
        f"  {sudo}useradd -m -s /bin/bash \"$TARGET_USER\" || true",
        "fi",
        'USER_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"',
        'if [ -n "$USER_HOME" ]; then',
        f'  {sudo}mkdir -p "$USER_HOME/.ssh"',
        f'  {sudo}touch "$USER_HOME/.ssh/authorized_keys"',
    ]
    if keys_block:
        lines.extend(
            [
                f"  {sudo}tee -a \"$USER_HOME/.ssh/authorized_keys\" >/dev/null <<'SPOT_PUBKEYS'",
                keys_block,
                "SPOT_PUBKEYS",
                f'  {sudo}awk \'NF && !seen[$0]++\' "$USER_HOME/.ssh/authorized_keys" > /tmp/spot_ak.tmp',
                f'  {sudo}mv /tmp/spot_ak.tmp "$USER_HOME/.ssh/authorized_keys"',
            ]
        )
    lines.extend(
        [
            f'  {sudo}chmod 700 "$USER_HOME/.ssh"',
            f'  {sudo}chmod 600 "$USER_HOME/.ssh/authorized_keys"',
            f'  {sudo}chown -R "$TARGET_USER:$TARGET_USER" "$USER_HOME/.ssh"',
            "fi",
            f"{sudo}mkdir -p /etc/ssh/sshd_config.d",
            'if [ -f /etc/ssh/sshd_config ] && ! grep -Eq \'^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\\.d/\\*\\.conf\' /etc/ssh/sshd_config; then',
            f"  {sudo}cp /etc/ssh/sshd_config /etc/ssh/sshd_config.spot.bak",
            f"  printf 'Include /etc/ssh/sshd_config.d/*.conf\\n' | {sudo}tee /tmp/spot_sshd_main.tmp >/dev/null",
            f"  {sudo}cat /etc/ssh/sshd_config >> /tmp/spot_sshd_main.tmp",
            f"  {sudo}mv /tmp/spot_sshd_main.tmp /etc/ssh/sshd_config",
            "fi",
            "DROPIN=/etc/ssh/sshd_config.d/99-spot-native.conf",
            "BACKUP=/tmp/spot-99-spot-native.conf.bak",
            'HAD_BACKUP=0',
            'if [ -f "$DROPIN" ]; then cp "$DROPIN" "$BACKUP"; HAD_BACKUP=1; fi',
            f"{sudo}tee \"$DROPIN\" >/dev/null <<'SPOT_SSHD_DROPIN'",
            dropin_text.rstrip("\n"),
            "SPOT_SSHD_DROPIN",
            f"{sudo}chmod 644 \"$DROPIN\"",
            f"if ! {sudo}sshd -t 2>/tmp/spot_sshd_err.log; then",
            '  if [ "$HAD_BACKUP" = "1" ]; then ' + f'{sudo}mv "$BACKUP" "$DROPIN"; else {sudo}rm -f "$DROPIN"; fi',
            "  cat /tmp/spot_sshd_err.log >&2 || true",
            "  exit 1",
            "fi",
            'rm -f "$BACKUP" /tmp/spot_sshd_err.log',
            f"if {sudo}systemctl is-active --quiet ssh 2>/dev/null; then",
            f"  {sudo}systemctl reload ssh",
            f"elif {sudo}systemctl is-active --quiet sshd 2>/dev/null; then",
            f"  {sudo}systemctl reload sshd",
            "else",
            f"  {sudo}service ssh reload 2>/dev/null || {sudo}service sshd reload 2>/dev/null || {sudo}systemctl restart ssh 2>/dev/null || {sudo}systemctl restart sshd",
            "fi",
            "logger -t spot-bootstrap 'SPOT_SSHD_CONFIGURED' 2>/dev/null || true",
            "echo 'SPOT_SSHD_CONFIGURED'",
        ]
    )
    return "\n".join(lines) + "\n"


def _fetch_regional_quota_details(regions: list[str], project: str | None = None) -> dict[str, dict[str, dict[str, float]]]:
    """Query live GCE regional quota details ({region: {metric: {limit, usage, available}}}) with 60s cache."""
    proj = resolve_gcp_project(project)
    unique_regions = sorted({r for r in regions if r})
    now = time.time()
    details_by_region: dict[str, dict[str, dict[str, float]]] = {}
    missing: list[str] = []

    with _QUOTA_LOCK:
        for reg in unique_regions:
            cached = _QUOTA_CACHE.get((proj, reg))
            if cached and (now - cached[0]) < 60.0:
                details_by_region[reg] = cached[1]
            else:
                missing.append(reg)

    if missing:
        try:
            token = get_access_token()
        except Exception:
            token = ""

        def _fetch_one(reg: str) -> tuple[str, dict[str, dict[str, float]]]:
            data: dict[str, Any] | None = None
            if token:
                try:
                    data = _https_json_request(
                        "compute.googleapis.com",
                        f"/compute/v1/projects/{urllib.parse.quote(proj)}/regions/{urllib.parse.quote(reg)}",
                        token=token,
                        timeout=15,
                    )
                except Exception:
                    data = None
            if data is None:
                res = _run_cmd(
                    ["gcloud", "compute", "regions", "describe", reg, f"--project={proj}", "--format=json"],
                    timeout=25,
                )
                if res.returncode == 0 and res.stdout.strip():
                    try:
                        parsed = json.loads(res.stdout)
                        if isinstance(parsed, dict):
                            data = parsed
                    except json.JSONDecodeError:
                        data = None
            out: dict[str, dict[str, float]] = {}
            for q in (data or {}).get("quotas", []) or []:
                metric = str(q.get("metric") or "")
                limit = float(q.get("limit") or 0.0)
                usage = float(q.get("usage") or 0.0)
                if metric:
                    out[metric] = {
                        "limit": limit,
                        "usage": usage,
                        "available": round(max(0.0, limit - usage), 2),
                    }
            return reg, out

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(missing)))) as pool:
            fetched = list(pool.map(_fetch_one, missing))
        stamp = time.time()
        with _QUOTA_LOCK:
            for reg, qmap in fetched:
                details_by_region[reg] = qmap
                if qmap:
                    _QUOTA_CACHE[(proj, reg)] = (stamp, qmap)

    return details_by_region


def check_regional_quotas(regions: list[str], project: str | None = None) -> dict[str, dict[str, float]]:
    """Query live GCE regional quota headroom (limit - usage) across regions."""
    details = _fetch_regional_quota_details(regions, project=project)
    return {
        reg: {metric: vals["available"] for metric, vals in qmap.items()}
        for reg, qmap in details.items()
    }


def annotate_or_filter_deals_by_quota(
    deals: list[dict[str, Any]],
    *,
    project: str | None = None,
    filter_exceeded: bool = True,
) -> list[dict[str, Any]]:
    """Attach live regional quota headroom to deals and optionally drop deals exceeding quota."""
    if not deals:
        return deals
    regions = sorted({str(d["region"]) for d in deals})
    qdetails = _fetch_regional_quota_details(regions, project=project)
    out: list[dict[str, Any]] = []
    for d in deals:
        reg_q = qdetails.get(str(d["region"]), {})
        vcpu = int(d["vcpu"])
        disk_gb = int(d["disk_gb"])
        disk_type = str(d["disk_type"])
        series = str(d.get("series") or "").lower()
        series_metric = str(d.get("quota_metric") or "CPUS")
        if series == "e2" and "E2_CPUS" in reg_q:
            series_metric = "E2_CPUS"

        cpus_info = reg_q.get("CPUS")
        cpus_avail = cpus_info["available"] if cpus_info and cpus_info["limit"] > 0 else None

        series_info = reg_q.get(series_metric)
        if series_info is not None:
            cpu_metric_used = series_metric
            series_avail = series_info["available"]
            cpu_limit = series_info["limit"]
        elif cpus_info is not None:
            cpu_metric_used = "CPUS"
            series_avail = cpus_info["available"]
            cpu_limit = cpus_info["limit"]
        else:
            cpu_metric_used = series_metric
            series_avail = None
            cpu_limit = None

        # On GCP, PREEMPTIBLE_CPUS=0 means Spot VMs draw from regular CPUS/series quotas rather than a separate preemptible cap.
        preempt_info = reg_q.get("PREEMPTIBLE_CPUS")
        preempt_limit = preempt_info["limit"] if preempt_info is not None else None
        preempt_avail = preempt_info["available"] if (preempt_info is not None and preempt_info["limit"] > 0) else None

        if disk_type == "hyperdisk-balanced":
            disk_metric = "HYPERDISK_BALANCED_TOTAL_GB"
        elif disk_type == "pd-ssd":
            disk_metric = "SSD_TOTAL_GB"
        else:
            disk_metric = "DISKS_TOTAL_GB"
        disk_info = reg_q.get(disk_metric)
        disk_headroom = disk_info["available"] if (disk_info is not None and disk_info["limit"] > 0) else None

        cpu_candidates = [c for c in (series_avail, cpus_avail, preempt_avail) if c is not None]
        effective_cpu_avail = min(cpu_candidates) if cpu_candidates else None

        fits = True
        if effective_cpu_avail is not None and vcpu > effective_cpu_avail:
            fits = False
        if disk_headroom is not None and disk_gb > disk_headroom:
            fits = False

        enriched = dict(d)
        enriched["quota_fits"] = fits
        enriched["quota_headroom"] = {
            "cpu_metric": cpu_metric_used,
            "cpu_available": effective_cpu_avail,
            "series_cpu_available": series_avail,
            "cpu_limit": cpu_limit,
            "preemptible_cpus_limit": preempt_limit,
            "preemptible_cpus_available": preempt_avail,
            "disk_metric": disk_metric,
            "disk_gb_available": disk_headroom,
        }
        if not filter_exceeded or fits:
            out.append(enriched)

    if not filter_exceeded:
        out.sort(key=lambda item: (0 if item.get("quota_fits") else 1))
    return out


def _ops_agent_config_yaml(interval_seconds: int = DEFAULT_OPS_AGENT_INTERVAL_SECONDS) -> str:
    interval = max(10, min(300, int(interval_seconds)))
    return (
        "metrics:\n"
        "  receivers:\n"
        "    hostmetrics:\n"
        "      type: hostmetrics\n"
        f"      collection_interval: {interval}s\n"
        "  service:\n"
        "    pipelines:\n"
        "      default_pipeline:\n"
        "        receivers:\n"
        "          - hostmetrics\n"
    )


_CRITICAL_SCCACHE_MOUNTS = {
    "/",
    "/bin",
    "/boot",
    "/dev",
    "/etc",
    "/home",
    "/lib",
    "/lib64",
    "/proc",
    "/root",
    "/run",
    "/sbin",
    "/sys",
    "/tmp",
    "/usr",
    "/var",
}


def _validate_sccache_dir(raw_dir: str | None) -> str:
    """Validate and normalize the sccache NVMe mount/cache directory path."""
    val = str(raw_dir if raw_dir is not None else "/mnt/sccache").strip() or "/mnt/sccache"
    if len(val) > 1:
        val = val.rstrip("/")
    if not re.match(r"^/[A-Za-z0-9._/-]+$", val) or ".." in val.split("/") or val in _CRITICAL_SCCACHE_MOUNTS:
        raise ValueError(f"Invalid sccache_dir '{raw_dir}': must be an absolute non-system path such as /mnt/sccache")
    return val


def _zone_supports_machine_type(proj: str, zone: str, machine_type: str) -> bool | None:
    """Check via Compute Engine API (60s cache) whether a zone offers the requested machine type (None if unknown)."""
    now = time.time()
    key = (proj, zone, machine_type)
    with _ZONE_MT_LOCK:
        cached = _ZONE_MT_CACHE.get(key)
        if cached and (now - cached[0]) < 60.0:
            return cached[1]
    try:
        _https_json_request(
            "compute.googleapis.com",
            f"/compute/v1/projects/{urllib.parse.quote(proj)}/zones/{urllib.parse.quote(zone)}/machineTypes/{urllib.parse.quote(machine_type)}",
            timeout=10,
        )
        with _ZONE_MT_LOCK:
            _ZONE_MT_CACHE[key] = (now, True)
        return True
    except Exception as exc:
        if "failed (404)" in str(exc):
            with _ZONE_MT_LOCK:
                _ZONE_MT_CACHE[key] = (now, False)
            return False
        return None


def pick_zone_for_machine_type(
    proj: str,
    region: str,
    machine_type: str,
    *,
    requested_zone: str | None = None,
    live_check: bool = False,
) -> tuple[str, bool]:
    """Pick the first zone in region offering machine_type (never fabricating invalid -a zones)."""
    reg_zones = list(resolve_region_meta(region, zone=requested_zone).get("zones") or [])
    candidates: list[str] = []
    if requested_zone and str(requested_zone).strip():
        candidates.append(str(requested_zone).strip())
    for z in reg_zones:
        if z not in candidates:
            candidates.append(z)
    if not candidates:
        candidates.append(f"{region}-a")
    if not live_check:
        return candidates[0], True
    saw_explicit_false = False
    for cand in candidates:
        sup = _zone_supports_machine_type(proj, cand, machine_type)
        if sup is True:
            return cand, True
        if sup is None:
            return cand, True
        saw_explicit_false = True
    return candidates[0], (not saw_explicit_false)


def _clean_cli_tokens(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        tok = str(item or "").strip()
        if tok and re.match(r"^[A-Za-z0-9._:/@-]+$", tok) and tok not in out:
            out.append(tok)
    return out


def _boot_hook(project: str, name: str) -> str:
    """Use an operator's current hook or the private installed snapshot."""
    if not re.fullmatch(r"[a-z0-9-]+", project or "") or not GCE_NAME_RE.fullmatch(name):
        return ""
    roots = (Path.home() / ".config/spot-codex/boot", Path(__file__).resolve().parent / "boot")
    required = False
    for root in roots:
        folder = root / project
        manifest = folder / "required.txt"
        if manifest.exists():
            required |= name in manifest.read_text(encoding="utf-8").splitlines()
        hook = folder / f"{name}.sh"
        if not hook.exists():
            continue
        if hook.is_symlink() or not hook.is_file() or hook.stat().st_mode & 0o022:
            raise ValueError("Expected a trusted, non-writable-by-others boot hook")
        script = hook.read_text(encoding="utf-8")
        if not script.strip() or "\x00" in script:
            raise ValueError("Empty or invalid boot hook")
        return script
    if required:
        raise ValueError("Required pre-readiness boot hook is missing")
    return ""


def build_startup_script(
    *,
    pre_ready_script: str = "",
    os_preset: str = "ubuntu-2404-lts",
    package_bundles: list[str] | None = None,
    packages: list[str] | None = None,
    max_runtime_minutes: int | None = None,
    idle_shutdown_minutes: int | None = None,
    idle_guard_paths: list[str] | None = None,
    idle_guard_command: str | None = None,
    build_farm_config: dict[str, Any] | None = None,
    sccache_nvme: bool = False,
    sccache_dir: str = "/mnt/sccache",
    sccache_nvme_fs: str = "ext4",
    sccache_disk_mode: str | None = None,
    provision_script: str | None = None,
    floor: bool = False,
    install_ops_agent: bool = True,
    ops_agent_interval_seconds: int = DEFAULT_OPS_AGENT_INTERVAL_SECONDS,
    github_runner: dict[str, Any] | None = None,
    arch: str = "x86_64",
    configure_native_sshd: bool = True,
    sshd_config: dict[str, Any] | None = None,
    ssh_user: str | None = None,
    ssh_pubkeys: list[str] | None = None,
    custom_startup_script: str | None = None,
) -> str:
    """Build a GCE startup script with optional TTL/active-job idle watchdog, native sshd setup, NVMe sccache/build-farm provisioning, Ops Agent, GitHub runner, and custom hook."""
    preset = OS_PRESETS.get(os_preset, OS_PRESETS["ubuntu-2404-lts"])
    pkg_mgr = preset["pkg_mgr"]

    bf_cfg = build_farm_config if isinstance(build_farm_config, dict) else {}
    eff_nvme = bool(sccache_nvme or bf_cfg.get("sccache_nvme"))
    raw_dir = sccache_dir if (sccache_dir != "/mnt/sccache" or not bf_cfg.get("sccache_dir")) else bf_cfg.get("sccache_dir")
    eff_sccache_dir = _validate_sccache_dir(str(raw_dir) if raw_dir else "/mnt/sccache")
    eff_fs = str(bf_cfg.get("sccache_nvme_fs") or sccache_nvme_fs or "ext4").strip().lower()
    if eff_fs not in {"ext4", "xfs"}:
        raise ValueError(f"Unsupported sccache_nvme_fs '{eff_fs}': must be 'ext4' or 'xfs'")

    resolved_pkgs: list[str] = []
    for bundle in package_bundles or ["base"]:
        meta = PACKAGE_PRESETS.get(bundle)
        if meta:
            for pkg in meta["packages"]:
                if pkg not in resolved_pkgs:
                    resolved_pkgs.append(pkg)
    for pkg in packages or []:
        clean = pkg.strip()
        if clean and re.match(r"^[a-zA-Z0-9._+-]+$", clean) and clean not in resolved_pkgs:
            resolved_pkgs.append(clean)
    if eff_nvme and eff_fs == "xfs" and pkg_mgr != "none" and "xfsprogs" not in resolved_pkgs:
        resolved_pkgs.append("xfsprogs")

    has_gh_runner = isinstance(github_runner, dict) and bool(github_runner.get("target") or github_runner.get("url"))
    if has_gh_runner:
        for req_pkg in ("curl", "jq", "tar", "ca-certificates"):
            if req_pkg not in resolved_pkgs:
                resolved_pkgs.append(req_pkg)

    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "logger -t spot-bootstrap 'SPOT_BOOTSTRAP_START'",
    ]
    if max_runtime_minutes and max_runtime_minutes > 0:
        lines.append(
            f"if command -v shutdown >/dev/null 2>&1; then shutdown -h +{int(max_runtime_minutes)} 'spot-instance TTL reached' || true; fi"
        )

    if not floor and idle_shutdown_minutes and idle_shutdown_minutes > 0:
        idle_mins = int(idle_shutdown_minutes)
        guard_paths = list(idle_guard_paths) if idle_guard_paths is not None else ["/mnt/build", "/home/*/build-*"]
        if has_gh_runner and "/opt/actions-runner*/_work" not in guard_paths:
            guard_paths.append("/opt/actions-runner*/_work")
        guard_paths_str = " ".join(guard_paths)
        guard_cmds: list[str] = []
        if idle_guard_command and idle_guard_command.strip():
            guard_cmds.append(f"  if bash -lc {json.dumps(idle_guard_command.strip())} >/dev/null 2>&1; then active_job=1; fi")
        if has_gh_runner:
            guard_cmds.append("  if pgrep -f 'Runner.Worker' >/dev/null 2>&1; then active_job=1; fi")
        lines.extend(
            [
                "cat <<'EOF' >/usr/local/bin/spot-idle-watchdog.sh",
                "#!/usr/bin/env bash",
                "sleep 300",
                "idle_count=0",
                f"target={idle_mins}",
                "while true; do",
                "  active_job=0",
                f"  for gp in {guard_paths_str}; do",
                "    if [ -e \"$gp\" ] && [ -n \"$(find \"$gp\" -mmin -2 -print -quit 2>/dev/null)\" ]; then active_job=1; break; fi",
                "  done",
                *guard_cmds,
                "  load=$(awk '{print ($1 < 0.15) ? 1 : 0}' /proc/loadavg 2>/dev/null || echo 0)",
                "  if [ \"$active_job\" = \"0\" ] && [ \"$load\" = \"1\" ]; then idle_count=$((idle_count + 1)); else idle_count=0; fi",
                "  if [ \"$idle_count\" -ge \"$target\" ]; then logger -t spot-watchdog 'Idle threshold reached, powering off'; shutdown -h now 'spot-idle-watchdog'; exit 0; fi",
                "  sleep 60",
                "done",
                "EOF",
                "chmod +x /usr/local/bin/spot-idle-watchdog.sh",
                "nohup /usr/local/bin/spot-idle-watchdog.sh >/var/log/spot-idle-watchdog.log 2>&1 &",
            ]
        )

    install_rar = bool(bf_cfg.get("install_rar"))
    if pkg_mgr == "apt" and (resolved_pkgs or install_rar):
        lines.append("export DEBIAN_FRONTEND=noninteractive")
        if install_rar:
            lines.extend(
                [
                    "if command -v add-apt-repository >/dev/null 2>&1; then add-apt-repository -y universe >/dev/null 2>&1 || true; add-apt-repository -y multiverse >/dev/null 2>&1 || true; fi",
                    "if [ \"$(dpkg --print-architecture)\" = \"arm64\" ]; then",
                    "  dpkg --add-architecture amd64 || true",
                    "  cat <<'EOF' >/etc/apt/sources.list.d/amd64.sources",
                    "Types: deb",
                    "URIs: http://archive.ubuntu.com/ubuntu/",
                    "Suites: noble noble-updates noble-security",
                    "Components: main universe multiverse",
                    "Architectures: amd64",
                    "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg",
                    "EOF",
                    "  if [ -f /etc/apt/sources.list.d/ubuntu.sources ] && ! grep -q '^Architectures:' /etc/apt/sources.list.d/ubuntu.sources; then sed -i '/^Types: deb/a Architectures: arm64' /etc/apt/sources.list.d/ubuntu.sources; fi || true",
                    "fi",
                ]
            )
        lines.append("apt-get -o DPkg::Lock::Timeout=300 update -qq")
        if resolved_pkgs:
            pkg_str = " ".join(resolved_pkgs)
            lines.append(f"apt-get -o DPkg::Lock::Timeout=300 install -y -qq --no-install-recommends {pkg_str}")
        if install_rar:
            lines.extend(
                [
                    "if [ \"$(dpkg --print-architecture)\" = \"amd64\" ]; then",
                    "  apt-get -o DPkg::Lock::Timeout=300 install -y -qq rar unrar >/dev/null 2>&1 || true",
                    "else",
                    "  apt-get -o DPkg::Lock::Timeout=300 install -y -qq libc6:amd64 rar:amd64 unrar:amd64 >/dev/null 2>&1 || true",
                    "fi",
                ]
            )
    elif pkg_mgr == "dnf" and resolved_pkgs:
        pkg_str = " ".join(resolved_pkgs)
        lines.append(f"dnf install -y -q {pkg_str}")

    if install_ops_agent and pkg_mgr in {"apt", "dnf"}:
        interval = max(10, min(300, int(ops_agent_interval_seconds)))
        agent_cfg = _ops_agent_config_yaml(interval).rstrip("\n")
        lock_wait = (
            "  while fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock >/dev/null 2>&1; do sleep 2; done\n"
            if pkg_mgr == "apt"
            else ""
        )
        lines.extend(
            [
                "ops_agent_ok=1",
                "if ! systemctl is-active --quiet google-cloud-ops-agent 2>/dev/null; then",
                f"{lock_wait}  if curl -sSO https://dl.google.com/cloudagents/add-google-cloud-ops-agent-repo.sh; then",
                "    if ! bash add-google-cloud-ops-agent-repo.sh --also-install >/var/log/spot-ops-agent-install.log 2>&1; then ops_agent_ok=0; fi",
                "  else",
                "    ops_agent_ok=0",
                "  fi",
                "fi",
                "mkdir -p /etc/google-cloud-ops-agent",
                "cat <<'EOF' >/etc/google-cloud-ops-agent/config.yaml",
                agent_cfg,
                "EOF",
                "if ! (systemctl enable --now google-cloud-ops-agent && systemctl restart google-cloud-ops-agent && systemctl is-active --quiet google-cloud-ops-agent); then",
                "  ops_agent_ok=0",
                "fi",
                "if [ \"$ops_agent_ok\" = \"1\" ]; then",
                "  logger -t spot-bootstrap 'SPOT_OPS_AGENT_ACTIVE' && echo 'SPOT_OPS_AGENT_ACTIVE'",
                "else",
                "  logger -t spot-bootstrap 'SPOT_OPS_AGENT_FAILED' && echo 'SPOT_OPS_AGENT_FAILED'",
                "fi",
            ]
        )

    eff_build_user = re.sub(r"[^a-zA-Z0-9_-]", "", str(bf_cfg.get("build_user") or ssh_user or "")) or resolve_ssh_user()
    if pkg_mgr != "none":
        lines.extend(
            [
                "# --- Build user, stale ready-marker reset, ulimits & docker group ---",
                f"BUILD_USER={json.dumps(eff_build_user)}",
                'if ! id -u "$BUILD_USER" >/dev/null 2>&1; then',
                '  useradd -m -s /bin/bash "$BUILD_USER" || true',
                "fi",
                'BUILD_HOME="$(getent passwd "$BUILD_USER" | cut -d: -f6)"',
                'if getent group docker >/dev/null 2>&1; then usermod -aG docker "$BUILD_USER" || true; fi',
                "rm -f /var/run/spot-farm-ready",
                'if [ -n "$BUILD_HOME" ]; then rm -f "$BUILD_HOME/.farm-ready"; fi',
                "mkdir -p /etc/security/limits.d",
                "cat <<EOF >/etc/security/limits.d/90-spot-build-user.conf",
                "# Managed by spot-instance plugin",
                "${BUILD_USER} soft nofile 65536",
                "${BUILD_USER} hard nofile 1048576",
                "${BUILD_USER} soft nproc 65536",
                "${BUILD_USER} hard nproc 65536",
                "* soft nofile 65536",
                "* hard nofile 1048576",
                "* soft nproc 65536",
                "* hard nproc 65536",
                "EOF",
                "chmod 644 /etc/security/limits.d/90-spot-build-user.conf",
            ]
        )

    if configure_native_sshd and pkg_mgr != "none":
        dropin_text = render_sshd_dropin(sshd_config)
        eff_keys = list(ssh_pubkeys) if ssh_pubkeys is not None else collect_local_public_keys(create_plugin_key=False)
        sshd_script = build_sshd_apply_script(dropin_text, eff_build_user, eff_keys, as_root=True)
        lines.append("# --- Native sshd configuration (99-spot-native.conf) ---")
        lines.extend(ln for ln in sshd_script.splitlines() if ln and ln != "set -euo pipefail")

    ready_marker = str(bf_cfg.get("ready_marker") or "FARM_READY")
    eff_prov_script = provision_script.strip() if (provision_script and provision_script.strip()) else ""
    rust_tc = str(bf_cfg.get("rust_toolchain") or bf_cfg.get("rustup_toolchain") or "").strip() if bf_cfg else ""
    if rust_tc and not re.match(r"^[A-Za-z0-9._-]+$", rust_tc):
        raise ValueError(f"Invalid rust_toolchain '{rust_tc}'")

    if eff_nvme or bf_cfg or eff_prov_script:
        bucket = str(bf_cfg.get("sccache_gcs_bucket") or "").strip()
        tmpfs_dir = str(bf_cfg.get("tmpfs_build_dir") or "").strip() if bf_cfg else ""
        if not tmpfs_dir and bf_cfg:
            tmpfs_dir = "/mnt/build"
        explicit_tmpfs_gb = bf_cfg.get("tmpfs_size_gb") if bf_cfg else None
        tmpfs_ram_pct = max(5, min(80, int(bf_cfg.get("tmpfs_ram_pct") or 50))) if bf_cfg else 50
        basedirs = bf_cfg.get("sccache_basedirs") or ([tmpfs_dir] if tmpfs_dir else [])
        basedirs_str = ":".join(str(b) for b in basedirs if str(b).strip())
        if bf_cfg:
            if "use_mold" in bf_cfg:
                use_mold = bool(bf_cfg.get("use_mold"))
            elif "mold" in bf_cfg:
                use_mold = bool(bf_cfg.get("mold"))
            else:
                use_mold = True
        else:
            use_mold = False

        extra_tcs = _clean_cli_tokens(bf_cfg.get("extra_toolchains"))
        all_tcs: list[str] = []
        for tc in ([rust_tc] if rust_tc else []) + extra_tcs:
            if tc not in all_tcs:
                all_tcs.append(tc)
        raw_components = bf_cfg.get("rust_components") if "rust_components" in bf_cfg else bf_cfg.get("rustup_components")
        rust_components = _clean_cli_tokens(
            raw_components if raw_components is not None else (["rustfmt", "clippy", "llvm-tools", "rust-src"] if all_tcs else [])
        )
        nightly_components = _clean_cli_tokens(
            bf_cfg.get("nightly_components") if "nightly_components" in bf_cfg else (["miri"] if "nightly" in all_tcs else [])
        )
        raw_targets = bf_cfg.get("rust_targets") if "rust_targets" in bf_cfg else bf_cfg.get("rustup_targets")
        rust_targets = _clean_cli_tokens(raw_targets)
        cargo_tools = _clean_cli_tokens(bf_cfg.get("cargo_tools"))
        docker_images = _clean_cli_tokens(bf_cfg.get("docker_images"))

        lines.extend(
            [
                "# --- NVMe sccache, build-farm provisioning & smoke test ---",
                "provision_ok=1",
                "smoke_ok=1",
                'DETECTED_RUSTC_VER=""',
                'SCCACHE_BIN=""',
            ]
        )

        if tmpfs_dir:
            if explicit_tmpfs_gb is not None and int(explicit_tmpfs_gb) > 0:
                lines.extend(
                    [
                        f"mkdir -p {json.dumps(tmpfs_dir)}",
                        f"if ! mountpoint -q {json.dumps(tmpfs_dir)}; then mount -t tmpfs -o size={int(explicit_tmpfs_gb)}G,mode=1777 tmpfs {json.dumps(tmpfs_dir)}; fi",
                    ]
                )
            else:
                lines.extend(
                    [
                        f"mkdir -p {json.dumps(tmpfs_dir)}",
                        'TMPFS_MEM_KB="$(awk \'/^MemTotal:/ {print $2}\' /proc/meminfo 2>/dev/null || echo 16777216)"',
                        f"TMPFS_GB=$(( (TMPFS_MEM_KB * {tmpfs_ram_pct}) / (100 * 1024 * 1024) ))",
                        'if [ "$TMPFS_GB" -lt 4 ]; then TMPFS_GB=4; fi',
                        f'if ! mountpoint -q {json.dumps(tmpfs_dir)}; then mount -t tmpfs -o size=${{TMPFS_GB}}G,mode=1777 tmpfs {json.dumps(tmpfs_dir)}; fi',
                    ]
                )

        if eff_nvme:
            mkfs_cmd = (
                'mkfs.xfs -f "$SCCACHE_DEV"'
                if eff_fs == "xfs"
                else 'mkfs.ext4 -F -m 0 -E lazy_itable_init=0,lazy_journal_init=0,discard "$SCCACHE_DEV"'
            )
            lines.extend(
                [
                    f"SCCACHE_MOUNT={json.dumps(eff_sccache_dir)}",
                    "sccache_nvme_ok=0",
                    'SCCACHE_DEV=""',
                    'SCCACHE_CACHE_SIZE_VAL=""',
                    "for _attempt in $(seq 1 30); do",
                    "  for _cand in /dev/disk/by-id/google-local-nvme-ssd-0 /dev/disk/by-id/google-sccache-scratch /dev/disk/by-id/google-local-ssd-0; do",
                    '    if [ -b "$_cand" ]; then SCCACHE_DEV="$_cand"; break 2; fi',
                    "  done",
                    "  sleep 1",
                    "done",
                    'mkdir -p "$SCCACHE_MOUNT"',
                    'if [ -n "$SCCACHE_DEV" ]; then',
                    "  set +e",
                    '  if ! mountpoint -q "$SCCACHE_MOUNT"; then',
                    '    case "$SCCACHE_DEV" in',
                    "      *google-local-*)",
                    f"        {mkfs_cmd} >/var/log/spot-sccache-mkfs.log 2>&1",
                    "        ;;",
                    "      *)",
                    '        if ! blkid "$SCCACHE_DEV" >/dev/null 2>&1; then',
                    f"          {mkfs_cmd} >/var/log/spot-sccache-mkfs.log 2>&1",
                    "        fi",
                    "        ;;",
                    "    esac",
                    '    if ! mount -o discard,noatime,defaults "$SCCACHE_DEV" "$SCCACHE_MOUNT" 2>/var/log/spot-sccache-mount.log; then',
                    f"      {mkfs_cmd} >/var/log/spot-sccache-mkfs.log 2>&1 && mount -o discard,noatime,defaults \"$SCCACHE_DEV\" \"$SCCACHE_MOUNT\" 2>>/var/log/spot-sccache-mount.log",
                    "    fi",
                    "  fi",
                    "  set -e",
                    '  if mountpoint -q "$SCCACHE_MOUNT"; then',
                    '    chown -R "$BUILD_USER:$BUILD_USER" "$SCCACHE_MOUNT"',
                    '    chmod 755 "$SCCACHE_MOUNT"',
                    '    SCCACHE_TOTAL_KB="$(df -Pk "$SCCACHE_MOUNT" | awk \'NR==2 {print $2}\')"',
                    '    SCCACHE_TOTAL_MB=$(( ${SCCACHE_TOTAL_KB:-0} / 1024 ))',
                    '    SCCACHE_CACHE_GB=$(( (SCCACHE_TOTAL_MB * 90) / (100 * 1024) ))',
                    '    if [ "$SCCACHE_CACHE_GB" -lt 1 ]; then SCCACHE_CACHE_GB=1; fi',
                    '    SCCACHE_CACHE_SIZE_VAL="${SCCACHE_CACHE_GB}G"',
                    "    sccache_nvme_ok=1",
                    '    logger -t spot-bootstrap "SPOT_SCCACHE_NVME_MOUNTED dev=$SCCACHE_DEV mount=$SCCACHE_MOUNT size=$SCCACHE_CACHE_SIZE_VAL mode='
                    + str(sccache_disk_mode or "auto")
                    + '"',
                    "  else",
                    '    logger -t spot-bootstrap "SPOT_SCCACHE_NVME_FAILED mount_error dev=$SCCACHE_DEV"',
                    "  fi",
                    "else",
                    "  logger -t spot-bootstrap 'SPOT_SCCACHE_NVME_FAILED no_block_device'",
                    "fi",
                ]
            )

        if use_mold:
            lines.extend(
                [
                    'if [ -n "$BUILD_HOME" ] && [ -d "$BUILD_HOME" ] && command -v clang >/dev/null 2>&1 && command -v mold >/dev/null 2>&1; then',
                    '  mkdir -p "$BUILD_HOME/.cargo"',
                    '  touch "$BUILD_HOME/.cargo/config.toml"',
                    '  if ! grep -q "spot-mold-config" "$BUILD_HOME/.cargo/config.toml" 2>/dev/null; then',
                    "    cat <<'MOLD_EOF' >> \"$BUILD_HOME/.cargo/config.toml\"",
                    "# spot-mold-config",
                    "[target.x86_64-unknown-linux-gnu]",
                    'linker = "clang"',
                    'rustflags = ["-C", "link-arg=-fuse-ld=mold"]',
                    "",
                    "[target.aarch64-unknown-linux-gnu]",
                    'linker = "clang"',
                    'rustflags = ["-C", "link-arg=-fuse-ld=mold"]',
                    "MOLD_EOF",
                    "  fi",
                    '  chown -R "$BUILD_USER:$BUILD_USER" "$BUILD_HOME/.cargo"',
                    "fi",
                ]
            )

        if all_tcs or cargo_tools:
            default_tc = all_tcs[0] if all_tcs else "stable"
            tcs_str = " ".join(all_tcs)
            comp_str = " ".join(rust_components)
            nightly_comp_str = " ".join(nightly_components)
            targets_str = " ".join(rust_targets)
            ordered_cargo = (["sccache"] if "sccache" in cargo_tools else []) + [c for c in cargo_tools if c != "sccache"]
            other_cargo_str = " ".join([c for c in ordered_cargo if c != "sccache"])
            install_sccache_flag = "1" if ("sccache" in ordered_cargo or (eff_nvme and all_tcs)) else "0"
            cargo_tc_flag = f"+{default_tc}" if all_tcs else ""
            lines.extend(
                [
                    'if [ -n "$BUILD_HOME" ] && [ -d "$BUILD_HOME" ]; then',
                    f'  su - "$BUILD_USER" -c \'set -e; export RUSTC_WRAPPER=""; export PATH="$HOME/.cargo/bin:$PATH"; '
                    f'if [ ! -x "$HOME/.cargo/bin/rustup" ]; then curl --proto "=https" --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y -q --default-toolchain {default_tc} --profile minimal; fi; '
                    + (f'for tc in {tcs_str}; do rustup toolchain install --profile minimal "$tc"; ' + (f'rustup component add --toolchain "$tc" {comp_str} || true; ' if comp_str else '') + 'done; ' if tcs_str else '')
                    + (f'rustup default {default_tc}; ' if all_tcs else '')
                    + (f'if echo " {tcs_str} " | grep -q " nightly "; then rustup component add --toolchain nightly {nightly_comp_str} || true; fi; ' if nightly_comp_str else '')
                    + (f'rustup target add --toolchain {default_tc} {targets_str} || true; ' if (all_tcs and targets_str) else '')
                    + (f'if ! command -v sccache >/dev/null 2>&1; then cargo {cargo_tc_flag} install -q --locked sccache; fi; ' if install_sccache_flag == "1" else '')
                    + (f'cargo {cargo_tc_flag} install -q --locked {other_cargo_str}; ' if other_cargo_str else '')
                    + "' || provision_ok=0",
                    '  if [ -x "$BUILD_HOME/.cargo/bin/sccache" ] && [ ! -e /usr/local/bin/sccache ]; then',
                    '    ln -sf "$BUILD_HOME/.cargo/bin/sccache" /usr/local/bin/sccache',
                    "  fi",
                    "fi",
                ]
            )

        if docker_images:
            imgs_str = " ".join(docker_images)
            lines.extend(
                [
                    "if command -v docker >/dev/null 2>&1; then",
                    f"  for _img in {imgs_str}; do docker pull -q \"$_img\" >/dev/null 2>&1 || true; done",
                    "fi",
                ]
            )

        if eff_prov_script:
            lines.extend(
                [
                    "cat <<'SPOT_PROVISION_EOF' >/usr/local/sbin/spot-provision.sh",
                    eff_prov_script,
                    "SPOT_PROVISION_EOF",
                    "chmod 755 /usr/local/sbin/spot-provision.sh",
                    'if ! su - "$BUILD_USER" -c \'export PATH="$HOME/.cargo/bin:/usr/local/bin:$PATH"; export RUSTC_WRAPPER=""; bash /usr/local/sbin/spot-provision.sh\'; then',
                    "  provision_ok=0",
                    "  logger -t spot-bootstrap 'SPOT_PROVISION_SCRIPT_FAILED'",
                    "fi",
                ]
            )

        lines.extend(
            [
                'if command -v sccache >/dev/null 2>&1; then SCCACHE_BIN="$(command -v sccache)"; '
                'elif [ -n "$BUILD_HOME" ] && [ -x "$BUILD_HOME/.cargo/bin/sccache" ]; then SCCACHE_BIN="$BUILD_HOME/.cargo/bin/sccache"; fi',
            ]
        )

        profile_static: list[str] = [
            'if [ -d "$HOME/.cargo/bin" ]; then case ":$PATH:" in *":$HOME/.cargo/bin:"*) ;; *) export PATH="$HOME/.cargo/bin:$PATH" ;; esac; fi',
            'if command -v sccache >/dev/null 2>&1; then export RUSTC_WRAPPER="$(command -v sccache)"; fi',
        ]
        if basedirs_str:
            profile_static.append(f"export SCCACHE_BASEDIRS={json.dumps(basedirs_str)}")
        if bucket and not eff_nvme:
            profile_static.append(f"export SCCACHE_GCS_BUCKET={json.dumps(bucket)}")

        lines.extend(
            [
                "cat <<'EOF' >/etc/profile.d/spot-build-farm.sh",
                *profile_static,
                "EOF",
            ]
        )
        if eff_nvme:
            lines.extend(
                [
                    'if [ "$sccache_nvme_ok" = "1" ]; then',
                    "  cat <<SCCACHE_EOF >>/etc/profile.d/spot-build-farm.sh",
                    'export SCCACHE_DIR="$SCCACHE_MOUNT"',
                    'export SCCACHE_CACHE_SIZE="$SCCACHE_CACHE_SIZE_VAL"',
                    "SCCACHE_EOF",
                ]
            )
            if bucket:
                lines.extend(
                    [
                        "  cat <<'GCS_EOF' >>/etc/profile.d/spot-build-farm.sh",
                        f"export SCCACHE_GCS_BUCKET={json.dumps(bucket)}",
                        'export SCCACHE_MULTILEVEL_CHAIN="disk,gcs"',
                        'export SCCACHE_MULTILEVEL_WRITE_ERROR_POLICY="l0"',
                        "GCS_EOF",
                    ]
                )
            lines.append("fi")

        lines.extend(
            [
                "chmod 644 /etc/profile.d/spot-build-farm.sh",
                "touch /etc/environment",
                "grep -Ev '^(RUSTC_WRAPPER|SCCACHE_DIR|SCCACHE_CACHE_SIZE|SCCACHE_BASEDIRS|SCCACHE_GCS_BUCKET|SCCACHE_MULTILEVEL_CHAIN|SCCACHE_MULTILEVEL_WRITE_ERROR_POLICY|RUSTFLAGS)=' /etc/environment > /tmp/spot_env.tmp || true",
                'if [ -n "$SCCACHE_BIN" ]; then echo "RUSTC_WRAPPER=$SCCACHE_BIN" >> /tmp/spot_env.tmp; fi',
                "grep -E '^export[[:space:]]+(SCCACHE_[A-Z0-9_]+)=' /etc/profile.d/spot-build-farm.sh | sed -E 's/^export[[:space:]]+//' >> /tmp/spot_env.tmp || true",
                "mv /tmp/spot_env.tmp /etc/environment",
                "chmod 644 /etc/environment",
                'if [ -n "$BUILD_HOME" ] && [ -d "$BUILD_HOME" ]; then',
                '  touch "$BUILD_HOME/.profile" "$BUILD_HOME/.bashrc"',
                '  if ! grep -q "spot-build-farm-profile" "$BUILD_HOME/.profile" 2>/dev/null; then',
                '    printf "\\n[ -f /etc/profile.d/spot-build-farm.sh ] && . /etc/profile.d/spot-build-farm.sh # spot-build-farm-profile\\n" >> "$BUILD_HOME/.profile"',
                "  fi",
                '  if ! grep -q "spot-build-farm-profile" "$BUILD_HOME/.bashrc" 2>/dev/null; then',
                '    printf "[ -f /etc/profile.d/spot-build-farm.sh ] && . /etc/profile.d/spot-build-farm.sh # spot-build-farm-profile\\n" > /tmp/spot_bashrc.tmp',
                '    cat "$BUILD_HOME/.bashrc" >> /tmp/spot_bashrc.tmp',
                '    mv /tmp/spot_bashrc.tmp "$BUILD_HOME/.bashrc"',
                "  fi",
                '  chown "$BUILD_USER:$BUILD_USER" "$BUILD_HOME/.profile" "$BUILD_HOME/.bashrc"',
                "fi",
            ]
        )

        # Smoke test before writing ~/.farm-ready
        if rust_tc:
            lines.extend(
                [
                    'if [ -n "$BUILD_HOME" ]; then',
                    f'  DETECTED_RUSTC_VER="$(su - "$BUILD_USER" -c \'export PATH="$HOME/.cargo/bin:/usr/local/bin:$PATH"; rustc +{rust_tc} --version\' 2>/dev/null | awk \'{{print $2}}\' || true)"',
                    '  if [ -z "$DETECTED_RUSTC_VER" ]; then smoke_ok=0; logger -t spot-bootstrap \'SPOT_SMOKE_FAILED: rustc\'; fi',
                    "fi",
                ]
            )
        if eff_nvme:
            lines.extend(
                [
                    'if [ -n "$SCCACHE_BIN" ]; then',
                    '  if ! su - "$BUILD_USER" -c \'export PATH="$HOME/.cargo/bin:/usr/local/bin:$PATH"; [ -f /etc/profile.d/spot-build-farm.sh ] && . /etc/profile.d/spot-build-farm.sh; sccache --show-stats >/dev/null\' 2>/dev/null; then',
                    "    smoke_ok=0",
                    "    logger -t spot-bootstrap 'SPOT_SMOKE_FAILED: sccache'",
                    "  fi",
                    "fi",
                ]
            )

    if pre_ready_script:
        delimiter = "SPOT_PRE_READY_EOF"
        while delimiter in pre_ready_script.splitlines():
            delimiter += "_"
        lines.extend([
            f"bash -e /dev/fd/3 </dev/null 3<<'{delimiter}' || {{ logger -t spot-bootstrap PRE_READY_FAILED; exit 1; }}",
            pre_ready_script.rstrip("\n"),
            delimiter,
        ])

    if pkg_mgr != "none":
        eff_rustc_meta = rust_tc or ""
        ready_cmds = [
            'if [ -n "$BUILD_HOME" ] && [ -d "$BUILD_HOME" ]; then',
            "  {",
            '    echo "SCCACHE_NVME=true"' if eff_nvme else '    echo "SCCACHE_NVME=false"',
            '    echo "SCCACHE_DIR=$SCCACHE_MOUNT"' if eff_nvme else '    true',
            '    echo "SCCACHE_CACHE_SIZE=$SCCACHE_CACHE_SIZE_VAL"' if eff_nvme else '    true',
            '    echo "SCCACHE_DEV=$SCCACHE_DEV"' if eff_nvme else '    true',
            (
                '    echo "RUST_TOOLCHAIN=${DETECTED_RUSTC_VER:-' + eff_rustc_meta + '}"'
                if (eff_nvme or bf_cfg or eff_prov_script)
                else '    true'
            ),
            f'    echo "FLOOR_HOST={str(bool(floor)).lower()}"',
            '  } > "$BUILD_HOME/.farm-ready"',
            '  chown "$BUILD_USER:$BUILD_USER" "$BUILD_HOME/.farm-ready"',
            '  cp -f "$BUILD_HOME/.farm-ready" /var/run/spot-farm-ready',
            "else",
            "  touch /var/run/spot-farm-ready",
            "fi",
            f"logger -t spot-bootstrap {json.dumps(ready_marker)} && echo {json.dumps(ready_marker)}",
        ]
        if eff_nvme or bf_cfg or eff_prov_script:
            nvme_gate = '&& [ "$sccache_nvme_ok" = "1" ] && mountpoint -q "$SCCACHE_MOUNT"' if eff_nvme else ""
            lines.extend(
                [
                    f'if [ "${{provision_ok:-1}}" = "1" ] && [ "${{smoke_ok:-1}}" = "1" ] {nvme_gate}; then',
                    *[f"  {ln}" for ln in ready_cmds],
                    "else",
                    "  logger -t spot-bootstrap 'SPOT_FARM_NOT_READY: check provision/smoke/nvme logs' && echo 'SPOT_FARM_NOT_READY'",
                    "fi",
                ]
            )
        else:
            lines.extend(ready_cmds)

    if has_gh_runner and isinstance(github_runner, dict):
        raw_target = str(github_runner.get("target") or "").strip()
        raw_url = str(github_runner.get("url") or "").strip()
        if raw_target and not re.match(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?$", raw_target):
            raise ValueError("github_runner.target must match 'owner/repo' or 'org'")
        gh_url = raw_url or f"https://github.com/{raw_target}"
        if not gh_url.startswith("https://"):
            raise ValueError("github_runner.url must start with https://")
        runner_user = str(github_runner.get("runner_user") or "runner").strip()
        if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", runner_user):
            raise ValueError("github_runner.runner_user must be a valid Linux username")

        gh_arch = "arm64" if arch == "arm64" else "x64"
        rc_raw = github_runner.get("runner_count")
        runner_count = 1 if (rc_raw is None or str(rc_raw).lower() == "auto") else max(1, min(32, int(rc_raw)))
        ephemeral = bool(github_runner.get("ephemeral", True))
        raw_labels = github_runner.get("labels")
        labels_list = [str(lb).strip() for lb in raw_labels if str(lb).strip()] if isinstance(raw_labels, list) and raw_labels else ["self-hosted", "linux", gh_arch, "spot"]
        if not any(lb.startswith("spot-vm:") for lb in labels_list):
            labels_list.append("spot-vm:$(hostname)")
        labels_str = ",".join(labels_list)
        runner_group = str(github_runner.get("runner_group") or "").strip()
        runner_version = str(github_runner.get("runner_version") or "latest").strip()
        token_secret_name = str(github_runner.get("token_secret_name") or "").strip()

        if token_secret_name:
            token_fetch = f'GH_RUNNER_TOKEN="$(gcloud secrets versions access latest --secret={json.dumps(token_secret_name)} 2>/dev/null || true)"'
        else:
            token_fetch = 'GH_RUNNER_TOKEN="$(curl -fsS -H \'Metadata-Flavor: Google\' http://metadata.google.internal/computeMetadata/v1/instance/attributes/spot-gh-runner-token 2>/dev/null || true)"'

        ver_resolve = (
            'GH_RUNNER_VER="$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | jq -r \'.tag_name | ltrimstr("v")\')"'
            if runner_version.lower() in ("", "latest")
            else f'GH_RUNNER_VER={json.dumps(runner_version.lstrip("v"))}'
        )
        cfg_flags = [
            "--unattended",
            f"--url {json.dumps(gh_url)}",
            '--token "$GH_RUNNER_TOKEN"',
            '--name "$(hostname)-${i}"',
            f"--labels {json.dumps(labels_str)}",
            "--replace",
        ]
        if runner_group:
            cfg_flags.append(f"--runnergroup {json.dumps(runner_group)}")
        if ephemeral:
            cfg_flags.append("--ephemeral")
        cfg_cmd = " ".join(cfg_flags)

        lines.extend(
            [
                f"id -u {runner_user} >/dev/null 2>&1 || useradd -m -s /bin/bash {runner_user}",
                f"if getent group docker >/dev/null 2>&1; then usermod -aG docker {runner_user} || true; fi",
                token_fetch,
                "gh_runner_ok=1",
                'if [ -z "$GH_RUNNER_TOKEN" ]; then',
                "  gh_runner_ok=0",
                "  logger -t spot-bootstrap 'SPOT_GITHUB_RUNNER_FAILED: missing registration token'",
                "else",
                f"  {ver_resolve}",
                f'  GH_RUNNER_TAR="actions-runner-linux-{gh_arch}-${{GH_RUNNER_VER}}.tar.gz"',
                "  mkdir -p /opt/actions-runner-base",
                f'  curl -fsSL "https://github.com/actions/runner/releases/download/v${{GH_RUNNER_VER}}/${{GH_RUNNER_TAR}}" -o "/tmp/${{GH_RUNNER_TAR}}"',
                '  tar xzf "/tmp/${GH_RUNNER_TAR}" -C /opt/actions-runner-base',
                '  rm -f "/tmp/${GH_RUNNER_TAR}"',
                "  /opt/actions-runner-base/bin/installdependencies.sh >/var/log/spot-gh-runner-deps.log 2>&1 || true",
                f"  for i in $(seq 1 {runner_count}); do",
                '    rdir="/opt/actions-runner-${i}"',
                '    rm -rf "$rdir" && cp -a /opt/actions-runner-base "$rdir"',
                f'    chown -R {runner_user}:{runner_user} "$rdir"',
                f'    su - {runner_user} -c "cd \'$rdir\' && ./config.sh {cfg_cmd}"',
                '    cd "$rdir"',
                f"    ./svc.sh install {runner_user} && ./svc.sh start || gh_runner_ok=0",
                "  done",
                "fi",
                'if [ "$gh_runner_ok" = "1" ]; then',
                "  logger -t spot-bootstrap 'SPOT_GITHUB_RUNNER_ACTIVE' && echo 'SPOT_GITHUB_RUNNER_ACTIVE'",
                "else",
                "  logger -t spot-bootstrap 'SPOT_GITHUB_RUNNER_FAILED' && echo 'SPOT_GITHUB_RUNNER_FAILED'",
                "fi",
            ]
        )

    if custom_startup_script and custom_startup_script.strip():
        lines.append("# --- Custom startup script ---")
        lines.append(custom_startup_script.strip())

    lines.append("logger -t spot-bootstrap 'SPOT_BOOTSTRAP_COMPLETE'")
    lines.append("echo 'SPOT_BOOTSTRAP_COMPLETE'")
    return "\n".join(lines) + "\n"


def _read_optional_script(inline_text: str | None, path_str: str | None) -> str | None:
    if inline_text and inline_text.strip():
        return inline_text
    if path_str and path_str.strip():
        p = Path(path_str).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"Script file not found: {p}")
        return p.read_text(encoding="utf-8")
    return None


def launch_gcp_spot_instance(
    *,
    name: str,
    machine_type: str | None = None,
    region: str = "us-central1",
    zone: str | None = None,
    os_preset: str = "ubuntu-2404-lts",
    disk_gb: int = 20,
    disk_type: str | None = None,
    package_bundles: list[str] | None = None,
    packages: list[str] | None = None,
    network_tier: str = "STANDARD",
    access_mode: str = "external",
    max_runtime_minutes: int | None = 0,
    idle_shutdown_minutes: int | None = None,
    idle_guard_paths: list[str] | None = None,
    idle_guard_command: str | None = None,
    build_farm_config: dict[str, Any] | None = None,
    sccache_nvme: bool = False,
    sccache_dir: str = "/mnt/sccache",
    sccache_nvme_size_gb: int = 100,
    provision_script: str | None = None,
    provision_script_path: str | None = None,
    floor: bool = False,
    pinned: bool = False,
    install_ops_agent: bool = True,
    ops_agent_interval_seconds: int = DEFAULT_OPS_AGENT_INTERVAL_SECONDS,
    configure_native_sshd: bool = True,
    sshd_config: dict[str, Any] | None = None,
    instance_requirements: dict[str, Any] | None = None,
    github_runner: dict[str, Any] | None = None,
    service_account: str | None = None,
    scopes: list[str] | None = None,
    startup_script: str | None = None,
    startup_script_path: str | None = None,
    shutdown_script: str | None = None,
    shutdown_script_path: str | None = None,
    extra_ssh_keys: list[str] | None = None,
    ssh_alias_prefix: str = "spot-",
    ssh_aliases: list[str] | None = None,
    verify_ssh: bool = False,
    wait_until_ready: bool = False,
    ready_timeout_seconds: int = 600,
    extra_labels: dict[str, str] | None = None,
    custom_metadata: dict[str, str] | None = None,
    check_quota: bool = False,
    project: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Preview or provision a GCP Spot VM with optional instance_requirements, NVMe sccache, toolchain provisioning, floor pinning, native sshd, and watchdog lifecycle."""
    if not GCE_NAME_RE.match(name):
        raise ValueError("Instance name must match GCE RFC1035: lowercase [a-z][a-z0-9-]{1,61}[a-z0-9]")
    if max_runtime_minutes is not None and max_runtime_minutes != 0 and (max_runtime_minutes < 5 or max_runtime_minutes > 1440):
        raise ValueError("max_runtime_minutes must be 0/null (watchdog/floor) or between 5 and 1440")
    if network_tier not in {"PREMIUM", "STANDARD"}:
        raise ValueError("network_tier must be PREMIUM or STANDARD")
    if access_mode not in {"external", "iap"}:
        raise ValueError("access_mode must be external or iap")
    eff_ops_interval = int(ops_agent_interval_seconds)
    if eff_ops_interval < 10 or eff_ops_interval > 300:
        raise ValueError("ops_agent_interval_seconds must be between 10 and 300")

    is_floor = bool(floor or pinned)
    if max_runtime_minutes is not None and int(max_runtime_minutes) > 0:
        ttl_minutes: int | None = int(max_runtime_minutes)
        eff_idle_mins: int | None = int(idle_shutdown_minutes) if (idle_shutdown_minutes is not None and int(idle_shutdown_minutes) > 0) else None
        lifecycle = "ttl"
    elif is_floor:
        ttl_minutes = None
        eff_idle_mins = None
        lifecycle = "floor"
    else:
        ttl_minutes = None
        eff_idle_mins = int(idle_shutdown_minutes) if (idle_shutdown_minutes is not None and int(idle_shutdown_minutes) > 0) else 30
        lifecycle = "watchdog"

    ledger = load_ledger()
    budget = summarize_budget(ledger)

    bf_cfg = dict(build_farm_config) if isinstance(build_farm_config, dict) else None
    eff_sccache_nvme = bool(sccache_nvme or (bf_cfg and bf_cfg.get("sccache_nvme")))
    raw_sccache_dir = sccache_dir if (sccache_dir != "/mnt/sccache" or not (bf_cfg and bf_cfg.get("sccache_dir"))) else bf_cfg.get("sccache_dir")
    eff_sccache_dir = _validate_sccache_dir(str(raw_sccache_dir) if raw_sccache_dir else "/mnt/sccache")
    raw_sccache_size = sccache_nvme_size_gb if (sccache_nvme_size_gb != 100 or not (bf_cfg and bf_cfg.get("sccache_nvme_size_gb"))) else bf_cfg.get("sccache_nvme_size_gb")
    eff_sccache_size_gb = max(10, min(4096, int(raw_sccache_size or 100)))
    eff_sccache_fs = str((bf_cfg.get("sccache_nvme_fs") if bf_cfg else None) or "ext4").strip().lower()
    if eff_sccache_fs not in {"ext4", "xfs"}:
        raise ValueError(f"Unsupported sccache_nvme_fs '{eff_sccache_fs}': must be 'ext4' or 'xfs'")
    if eff_sccache_nvme:
        if bf_cfg is None:
            bf_cfg = {"sccache_nvme": True, "sccache_dir": eff_sccache_dir, "sccache_nvme_size_gb": eff_sccache_size_gb}
        else:
            bf_cfg["sccache_nvme"] = True
            bf_cfg.setdefault("sccache_dir", eff_sccache_dir)

    resolved_reqs: dict[str, Any] | None = None
    eff_machine_type = (machine_type or "").strip()
    eff_region = region
    eff_zone = zone
    eff_disk_gb = int(disk_gb)
    eff_disk_type = disk_type

    if instance_requirements:
        resolved_reqs = resolve_instance_requirements(instance_requirements)
        if not eff_machine_type:
            req_for_select = dict(instance_requirements)
            if region and not req_for_select.get("region"):
                req_for_select["region"] = region
            picked = select_deal_for_requirements(
                req_for_select,
                disk_gb=eff_disk_gb,
                runtime_minutes=ttl_minutes or 60,
                remaining_budget_usd=None,
                prefer_local_ssd=eff_sccache_nvme,
            )
            eff_machine_type = str(picked["machine_type"])
            eff_region = str(picked["region"])
            eff_zone = eff_zone or str(picked["zone"])
            eff_disk_type = eff_disk_type or str(picked["disk_type"])
            eff_disk_gb = max(eff_disk_gb, int(picked["disk_gb"]))
    elif not eff_machine_type:
        eff_machine_type = "e2-small"

    ok_gc, detected_proj = has_live_gcloud()
    resolved_project = resolve_gcp_project(project) if confirm else (project or detected_proj or "<active-gcloud-project>")
    has_real_proj = bool(ok_gc and resolved_project and not resolved_project.startswith("<"))

    nvme_plan: dict[str, Any] | None = None
    if eff_sccache_nvme:
        nvme_plan = resolve_local_ssd_plan(eff_machine_type, scratch_disk_gb=eff_sccache_size_gb)
        if nvme_plan["mode"] == "lssd_shape":
            chosen_zone, zone_ok = pick_zone_for_machine_type(
                resolved_project,
                eff_region,
                str(nvme_plan["resolved_machine_type"]),
                requested_zone=eff_zone,
                live_check=has_real_proj,
            )
            if zone_ok:
                eff_zone = chosen_zone
            else:
                nvme_plan = resolve_local_ssd_plan(
                    eff_machine_type,
                    scratch_disk_gb=eff_sccache_size_gb,
                    force_scratch_fallback=True,
                    fallback_reason=f"Machine type '{nvme_plan['resolved_machine_type']}' is not offered in any zone of '{eff_region}'; using auto-deleted scratch disk",
                )
        eff_machine_type = str(nvme_plan["resolved_machine_type"])
        nvme_plan["mount_dir"] = eff_sccache_dir
        nvme_plan["filesystem"] = eff_sccache_fs
        nvme_plan["enabled"] = True

    if not eff_zone:
        eff_zone, _ = pick_zone_for_machine_type(
            resolved_project,
            eff_region,
            eff_machine_type,
            requested_zone=eff_zone,
            live_check=False,
        )

    spec = resolve_shape_spec(
        machine_type=eff_machine_type,
        region=eff_region,
        zone=eff_zone,
        disk_gb=eff_disk_gb,
        disk_type=eff_disk_type,
        runtime_minutes=ttl_minutes or 60,
    )
    if instance_requirements:
        validate_shape_against_requirements(spec, instance_requirements)

    os_info = resolve_os_image(os_preset, spec.arch)
    min_disk = int(os_info["min_disk_gb"])
    if eff_disk_gb < min_disk:
        raise ValueError(f"OS preset '{os_preset}' requires disk_gb >= {min_disk}")

    eff_github_runner: dict[str, Any] | None = None
    raw_gh_token: str | None = None
    if isinstance(github_runner, dict) and (github_runner.get("target") or github_runner.get("url")):
        eff_github_runner = dict(github_runner)
        rc_val = eff_github_runner.get("runner_count")
        if rc_val is None or str(rc_val).lower() == "auto":
            eff_github_runner["runner_count"] = compute_runner_capacity(spec.vcpu, spec.ram_gb, instance_requirements)
        if eff_github_runner.get("registration_token"):
            raw_gh_token = str(eff_github_runner["registration_token"]).strip()
            eff_github_runner["registration_token"] = "<REDACTED>"
        elif eff_github_runner.get("token_env_var"):
            env_k = str(eff_github_runner["token_env_var"]).strip()
            if env_k:
                raw_gh_token = os.environ.get(env_k, "").strip() or None

    worst_case_usd = spec.estimated_run_usd

    if check_quota:
        checked = annotate_or_filter_deals_by_quota(
            [{"region": spec.region, "vcpu": spec.vcpu, "disk_gb": spec.disk_gb, "disk_type": spec.disk_type, "quota_metric": spec.quota_metric}],
            project=project,
            filter_exceeded=False,
        )
        if checked and not checked[0]["quota_fits"]:
            raise RuntimeError(f"Insufficient regional quota in {spec.region}: {checked[0]['quota_headroom']}")

    custom_start = _read_optional_script(startup_script, startup_script_path)
    custom_stop = _read_optional_script(shutdown_script, shutdown_script_path)
    custom_prov = _read_optional_script(provision_script, provision_script_path)

    ssh_user = resolve_ssh_user()
    priv_key_path, pub_key_text = resolve_ssh_keypair(create_if_missing=confirm)
    local_pubkeys = collect_local_public_keys(extra_ssh_keys=extra_ssh_keys, create_plugin_key=confirm)
    if not local_pubkeys:
        local_pubkeys = [pub_key_text or "<ssh-ed25519-auto-generated-on-launch>"]

    pre_ready_script = _boot_hook(resolved_project, name)
    full_startup = build_startup_script(
        pre_ready_script=pre_ready_script,
        os_preset=os_preset,
        package_bundles=package_bundles,
        packages=packages,
        max_runtime_minutes=ttl_minutes,
        idle_shutdown_minutes=eff_idle_mins,
        idle_guard_paths=idle_guard_paths,
        idle_guard_command=idle_guard_command,
        build_farm_config=bf_cfg,
        sccache_nvme=eff_sccache_nvme,
        sccache_dir=eff_sccache_dir,
        sccache_nvme_fs=eff_sccache_fs,
        sccache_disk_mode=str(nvme_plan["mode"]) if nvme_plan else None,
        provision_script=custom_prov,
        floor=is_floor,
        install_ops_agent=install_ops_agent,
        ops_agent_interval_seconds=eff_ops_interval,
        github_runner=eff_github_runner,
        arch=spec.arch,
        configure_native_sshd=configure_native_sshd,
        sshd_config=sshd_config,
        ssh_user=ssh_user,
        ssh_pubkeys=local_pubkeys if confirm else [],
        custom_startup_script=custom_start,
    )

    ssh_key_lines = [f"{ssh_user}:{k}" for k in local_pubkeys]

    net_iface = f"network-tier={network_tier}"
    if access_mode == "iap":
        net_iface += ",no-address"

    label_pairs = {
        MANAGED_LABEL_KEY: MANAGED_LABEL_VAL,
        "spot-arch": spec.arch,
        "spot-os": os_preset,
    }
    if is_floor:
        label_pairs["spot-floor"] = "true"
        label_pairs["spot-pinned"] = "true"
    if eff_sccache_nvme and nvme_plan:
        label_pairs["spot-sccache-nvme"] = "true"
        label_pairs["spot-sccache-mode"] = re.sub(r"[^a-z0-9_-]", "", str(nvme_plan["mode"]).lower())
    for lk, lv in (extra_labels or {}).items():
        clean_k = re.sub(r"[^a-z0-9_-]", "", str(lk).lower())
        clean_v = re.sub(r"[^a-z0-9_-]", "", str(lv).lower())
        if clean_k:
            label_pairs[clean_k] = clean_v or "true"
    labels_arg = ",".join(f"{k}={v}" for k, v in label_pairs.items())

    def _build_create_cmd(cur_spec: SpotShapeSpec, cur_nvme_plan: dict[str, Any] | None) -> list[str]:
        cmd = [
            "gcloud",
            "compute",
            "instances",
            "create",
            name,
            f"--project={resolved_project}",
            f"--zone={cur_spec.zone}",
            f"--machine-type={cur_spec.machine_type}",
            "--provisioning-model=SPOT",
            "--instance-termination-action=DELETE",
            "--boot-disk-auto-delete",
            f"--boot-disk-size={cur_spec.disk_gb}GB",
            f"--boot-disk-type={cur_spec.disk_type}",
            f"--image-project={os_info['image_project']}",
            f"--image-family={os_info['image_family']}",
            f"--network-interface={net_iface}",
            f"--labels={labels_arg}",
        ]
        if cur_nvme_plan:
            if cur_nvme_plan["mode"] == "local_ssd_flag":
                cmd.append("--local-ssd=interface=NVME")
            elif cur_nvme_plan["mode"] == "scratch_disk":
                cmd.append(
                    f"--create-disk=name={name}-sccache,size={cur_nvme_plan['disk_gb']}GB,type={cur_nvme_plan['disk_type']},mode=rw,auto-delete=yes,device-name=sccache-scratch"
                )
        if ttl_minutes is not None:
            cmd.append(f"--max-run-duration={ttl_minutes * 60}s")
        return cmd

    gcloud_cmd = _build_create_cmd(spec, nvme_plan)

    def _ensure_ops_scopes(raw_scopes: list[str] | None) -> list[str]:
        merged = list(raw_scopes) if raw_scopes is not None else list(DEFAULT_SCOPES)
        lower_set = {s.strip().lower() for s in merged}
        needs_gcs_rw = bool(bf_cfg and str(bf_cfg.get("sccache_gcs_bucket") or "").strip()) and raw_scopes is None
        if needs_gcs_rw and "cloud-platform" not in lower_set and "https://www.googleapis.com/auth/cloud-platform" not in lower_set:
            ro_url = "https://www.googleapis.com/auth/devstorage.read_only"
            rw_url = "https://www.googleapis.com/auth/devstorage.read_write"
            if ro_url in merged:
                merged = [rw_url if s == ro_url else s for s in merged]
            elif "devstorage.read_write" not in lower_set and rw_url not in lower_set:
                merged.append(rw_url)
            lower_set = {s.strip().lower() for s in merged}
        needs_secret_scope = bool(eff_github_runner and eff_github_runner.get("token_secret_name"))
        if needs_secret_scope:
            if "cloud-platform" not in lower_set and "https://www.googleapis.com/auth/cloud-platform" not in lower_set:
                merged.append("https://www.googleapis.com/auth/cloud-platform")
                lower_set.add("https://www.googleapis.com/auth/cloud-platform")
            return merged
        if not install_ops_agent:
            return merged
        if "cloud-platform" in lower_set or "https://www.googleapis.com/auth/cloud-platform" in lower_set:
            return merged
        required_pairs = [
            ("logging.write", "https://www.googleapis.com/auth/logging.write"),
            ("monitoring.write", "https://www.googleapis.com/auth/monitoring.write"),
        ]
        for short_name, full_url in required_pairs:
            if short_name not in lower_set and full_url not in lower_set:
                merged.append(full_url)
                lower_set.add(full_url)
        return merged

    tail_flags: list[str] = []
    if service_account:
        if service_account.lower() == "none":
            tail_flags.extend(["--no-service-account", "--no-scopes"])
        else:
            tail_flags.append(f"--service-account={service_account}")
            scope_list = _ensure_ops_scopes(scopes)
            if scope_list:
                tail_flags.append(f"--scopes={','.join(scope_list)}")
    else:
        scope_list = _ensure_ops_scopes(scopes)
        if scope_list:
            tail_flags.append(f"--scopes={','.join(scope_list)}")

    tail_flags.append("--format=json")
    gcloud_cmd.extend(tail_flags)

    resolved_aliases = _resolve_ssh_aliases(name, ssh_alias_prefix, ssh_aliases)
    eff_rust_tc = str((bf_cfg.get("rust_toolchain") or bf_cfg.get("rustup_toolchain") or "") if bf_cfg else "").strip() or None

    preview = {
        "status": "dry_run" if not confirm else "launching",
        "confirm": confirm,
        "project": resolved_project,
        "instance": {
            "name": name,
            "zone": spec.zone,
            "region": spec.region,
            "machine_type": spec.machine_type,
            "arch": spec.arch,
            "ram_type": spec.ram_type,
            "isa_features": list(spec.isa_features),
            "vcpu": spec.vcpu,
            "ram_gb": spec.ram_gb,
            "disk_type": spec.disk_type,
            "disk_gb": spec.disk_gb,
            "sccache_nvme": eff_sccache_nvme,
            "sccache_dir": eff_sccache_dir if eff_sccache_nvme else None,
            "sccache_nvme_plan": nvme_plan,
            "rust_toolchain": eff_rust_tc,
            "floor": is_floor,
            "pinned": is_floor,
            "os_preset": os_preset,
            "network_tier": network_tier,
            "access_mode": access_mode,
            "max_runtime_minutes": ttl_minutes,
            "idle_shutdown_minutes": eff_idle_mins,
            "lifecycle": lifecycle,
            "install_ops_agent": install_ops_agent,
            "ops_agent_interval_seconds": eff_ops_interval if install_ops_agent else None,
            "configure_native_sshd": configure_native_sshd,
            "instance_requirements_resolved": resolved_reqs,
            "github_runner": eff_github_runner,
            "service_account": service_account or "default",
            "hourly_usd": spec.total_hourly_usd,
            "worst_case_usd": worst_case_usd,
            "ssh_alias": resolved_aliases[0],
            "ssh_aliases": resolved_aliases,
            "ssh_user": ssh_user,
            "ssh_key_path": str(priv_key_path),
        },
        "budget": budget,
        "command_preview": " ".join(gcloud_cmd),
        "startup_script_lines": full_startup.splitlines(),
        "has_pre_ready_script": bool(pre_ready_script),
        "has_shutdown_script": bool(custom_stop),
        "has_provision_script": bool(custom_prov),
    }

    if not confirm:
        return preview

    temp_files: list[Path] = []
    try:
        sf = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8")
        sf.write(full_startup)
        sf.close()
        startup_file = Path(sf.name)
        temp_files.append(startup_file)

        kf = tempfile.NamedTemporaryFile("w", suffix=".keys", delete=False, encoding="utf-8")
        kf.write("\n".join(ssh_key_lines) + "\n")
        kf.close()
        keys_file = Path(kf.name)
        temp_files.append(keys_file)

        meta_items = ["enable-oslogin=FALSE"]
        if eff_sccache_nvme:
            meta_items.append(f"spot-sccache-dir={eff_sccache_dir}")
        for mk, mv in (custom_metadata or {}).items():
            if mk and mk not in {"enable-oslogin", "ssh-keys", "startup-script", "shutdown-script", "spot-sccache-dir"}:
                meta_items.append(f"{mk}={mv}")

        meta_from_file = [f"startup-script={startup_file}", f"ssh-keys={keys_file}"]
        if raw_gh_token:
            tf_tok = tempfile.NamedTemporaryFile("w", suffix=".tok", delete=False, encoding="utf-8")
            tf_tok.write(raw_gh_token)
            tf_tok.close()
            tok_file = Path(tf_tok.name)
            temp_files.append(tok_file)
            meta_from_file.append(f"spot-gh-runner-token={tok_file}")
        if custom_stop:
            stf = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8")
            stf.write(custom_stop)
            stf.close()
            stop_file = Path(stf.name)
            temp_files.append(stop_file)
            meta_from_file.append(f"shutdown-script={stop_file}")

        meta_flags = [
            f"--metadata={','.join(meta_items)}",
            f"--metadata-from-file={','.join(meta_from_file)}",
        ]
        full_cmd = gcloud_cmd + meta_flags
        res = _run_cmd(full_cmd, timeout=180)
        if res.returncode != 0:
            err_text = res.stderr.strip() or res.stdout.strip()
            if (
                eff_sccache_nvme
                and nvme_plan
                and nvme_plan["mode"] in {"lssd_shape", "local_ssd_flag"}
                and re.search(r"local[-_ ]?ssd|lssd|scratch|not found.*machinetype|unsupported machine type", err_text, re.IGNORECASE)
            ):
                nvme_plan = resolve_local_ssd_plan(
                    spec.machine_type,
                    scratch_disk_gb=eff_sccache_size_gb,
                    force_scratch_fallback=True,
                    fallback_reason=f"GCE rejected Local SSD ({err_text[:120]}); using auto-deleted scratch disk",
                )
                nvme_plan["mount_dir"] = eff_sccache_dir
                nvme_plan["filesystem"] = eff_sccache_fs
                nvme_plan["enabled"] = True
                spec = resolve_shape_spec(
                    machine_type=str(nvme_plan["resolved_machine_type"]),
                    region=eff_region,
                    zone=eff_zone,
                    disk_gb=eff_disk_gb,
                    disk_type=eff_disk_type,
                    runtime_minutes=ttl_minutes or 60,
                )
                label_pairs["spot-sccache-mode"] = "scratch_disk"
                labels_arg = ",".join(f"{k}={v}" for k, v in label_pairs.items())
                gcloud_cmd = _build_create_cmd(spec, nvme_plan) + tail_flags
                res = _run_cmd(gcloud_cmd + meta_flags, timeout=180)
                if res.returncode != 0:
                    raise RuntimeError(f"gcloud create failed: {res.stderr.strip() or res.stdout.strip()}")
                preview["instance"]["machine_type"] = spec.machine_type
                preview["instance"]["hourly_usd"] = spec.total_hourly_usd
                preview["instance"]["sccache_nvme_plan"] = nvme_plan
                preview["command_preview"] = " ".join(gcloud_cmd)
            else:
                raise RuntimeError(f"gcloud create failed: {err_text}")
        created_list = json.loads(res.stdout)
        created = created_list[0] if isinstance(created_list, list) and created_list else {}
    finally:
        for tf in temp_files:
            tf.unlink(missing_ok=True)

    external_ip = _extract_external_ip(created)
    cleanup_ssh_known_hosts(
        hostnames=resolved_aliases,
        ips=[external_ip] if external_ip else None,
    )
    ledger.setdefault("instances", {})[name] = {
        "name": name,
        "zone": spec.zone,
        "region": spec.region,
        "machine_type": spec.machine_type,
        "arch": spec.arch,
        "hourly_usd": spec.total_hourly_usd,
        "max_runtime_minutes": ttl_minutes,
        "idle_shutdown_minutes": eff_idle_mins,
        "max_cost_usd": worst_case_usd,
        "access_mode": access_mode,
        "external_ip": external_ip,
        "ssh_aliases": resolved_aliases,
        "floor": is_floor,
        "pinned": is_floor,
        "rust_toolchain": eff_rust_tc,
        "sccache_nvme": eff_sccache_nvme,
        "sccache_dir": eff_sccache_dir if eff_sccache_nvme else None,
        "sccache_disk_mode": str(nvme_plan["mode"]) if nvme_plan else None,
        "launched_at": _utc_iso(),
        "status": "running",
    }
    save_ledger(ledger)
    with _FLEET_VM_LOCK:
        _FLEET_VM_CACHE.clear()
    init_tags = ["spot-managed"]
    if eff_sccache_nvme:
        init_tags.append("sccache-nvme")
    if is_floor:
        init_tags.extend(["pinned", "floor"])
    update_host_registry_entry(
        name,
        ready=False,
        pinned=is_floor,
        floor=is_floor,
        sccache_nvme=eff_sccache_nvme,
        sccache_dir=eff_sccache_dir if eff_sccache_nvme else None,
        sccache_disk_mode=str(nvme_plan["mode"]) if nvme_plan else None,
        rust_toolchain=eff_rust_tc,
        isa_features=list(spec.isa_features),
        entry_data={
            "name": name,
            "arch": spec.arch,
            "shape": spec.machine_type,
            "zone": spec.zone,
            "region": spec.region,
            "ip": external_ip,
            "external_ip": external_ip,
            "ssh_alias": resolved_aliases[0],
            "ssh_aliases": resolved_aliases,
            "ready": False,
            "pinned": is_floor,
            "floor": is_floor,
            "isa_features": list(spec.isa_features),
            "rust_toolchain": eff_rust_tc,
            "sccache_nvme": eff_sccache_nvme,
            "sccache_dir": eff_sccache_dir if eff_sccache_nvme else None,
            "sccache_disk_mode": str(nvme_plan["mode"]) if nvme_plan else None,
            "tags": init_tags,
        },
    )

    ssh_commands: dict[str, Any] = {
        "alias": f"ssh {resolved_aliases[0]}",
        "bare": f"ssh {name}",
        "aliases": resolved_aliases,
        "direct": (
            f"ssh -i {priv_key_path} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new {ssh_user}@{external_ip}"
            if external_ip
            else None
        ),
        "gcloud": f"gcloud compute ssh {name} --zone={spec.zone} --project={resolved_project}",
        "written_to": None,
    }
    try:
        ssh_res = generate_ssh_config(
            name=name,
            zone=spec.zone,
            host_ip=external_ip,
            mode="iap" if access_mode == "iap" else "auto",
            ssh_user=ssh_user,
            ssh_alias_prefix=ssh_alias_prefix,
            ssh_aliases=resolved_aliases,
            identity_file=str(priv_key_path),
            write_config=True,
            verify_ssh=False,
            project=resolved_project,
        )
        ssh_commands["written_to"] = ssh_res.get("written_to")
        ssh_commands["direct"] = ssh_res.get("direct_ssh_command") or ssh_commands["direct"]
        ssh_commands["alias"] = ssh_res.get("connect_command") or ssh_commands["alias"]
    except Exception:
        pass

    ssh_verify_res: dict[str, Any] | None = None
    ready_status: dict[str, Any] | None = None
    if verify_ssh or wait_until_ready:
        deadline = time.time() + max(60, int(ready_timeout_seconds if wait_until_ready else 90))
        alias_results: dict[str, Any] = {}
        while time.time() < deadline:
            all_ok = True
            for al in resolved_aliases:
                if alias_results.get(al, {}).get("ok"):
                    continue
                chk = _run_cmd(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", al, "echo SPOT_SSH_OK"], timeout=12)
                alias_results[al] = {"ok": chk.returncode == 0, "returncode": chk.returncode}
                if chk.returncode != 0:
                    all_ok = False
            if all_ok:
                break
            time.sleep(5)
        ssh_verify_res = {"ok": bool(alias_results) and all(v.get("ok") for v in alias_results.values()), "aliases": alias_results}

        if wait_until_ready:
            ready_ok = False
            farm_detail = ""
            while time.time() < deadline:
                probe = _run_remote_ssh_command(
                    vm_name=name,
                    vm_zone=spec.zone,
                    project=resolved_project,
                    command="sh -c 'if [ -f /var/run/spot-farm-ready ] || [ -f \"$HOME/.farm-ready\" ]; then echo FARM_READY; cat \"$HOME/.farm-ready\" /var/run/spot-farm-ready 2>/dev/null | head -n 10; fi'",
                    external_ip=external_ip,
                    ssh_user=ssh_user,
                    timeout_seconds=15,
                )
                if probe.get("ok") and "FARM_READY" in (probe.get("stdout") or ""):
                    ready_ok = True
                    farm_detail = (probe.get("stdout") or "").strip()
                    m_tc = re.search(r"^RUST_TOOLCHAIN=(.+)$", farm_detail, re.MULTILINE)
                    detected_tc = m_tc.group(1).strip().strip('"') if m_tc else ""
                    update_host_registry_entry(
                        name,
                        ready=True,
                        rust_toolchain=(detected_tc or eff_rust_tc or None),
                    )
                    break
                time.sleep(10)
            ready_status = {"ready": ready_ok, "detail": farm_detail}

    preview["status"] = "created"
    preview["instance"]["ip"] = external_ip
    preview["instance"]["external_ip"] = external_ip
    preview["instance"]["gcp_status"] = created.get("status", "RUNNING")
    preview["ssh_commands"] = ssh_commands
    if ssh_verify_res is not None:
        preview["ssh_verify"] = ssh_verify_res
    if ready_status is not None:
        preview["ready_status"] = ready_status
    preview["budget"] = summarize_budget(ledger)
    return preview


def _extract_external_ip(vm_obj: dict[str, Any]) -> str | None:
    for iface in vm_obj.get("networkInterfaces", []) or []:
        for ac in iface.get("accessConfigs", []) or []:
            ip = ac.get("natIP")
            if ip:
                return str(ip)
    return None


def _list_instances_via_rest(proj: str) -> list[dict[str, Any]]:
    """List all GCE instances across zones via Compute Engine aggregatedList over pooled HTTPS."""
    token = get_access_token()
    raw_items: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        qs = f"?pageToken={urllib.parse.quote(page_token)}" if page_token else ""
        data = _https_json_request(
            "compute.googleapis.com",
            f"/compute/v1/projects/{urllib.parse.quote(proj)}/aggregated/instances{qs}",
            token=token,
            timeout=20,
        )
        items_map = data.get("items") or {}
        if isinstance(items_map, dict):
            for scoped in items_map.values():
                if isinstance(scoped, dict):
                    for vm in scoped.get("instances") or []:
                        if isinstance(vm, dict):
                            raw_items.append(vm)
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return raw_items


def list_gcp_instances(project: str | None = None, managed_only: bool = False) -> dict[str, Any]:
    """List live GCP VMs (preferring pooled HTTPS aggregatedList, with gcloud CLI fallback) and annotate plugin-managed status."""
    proj = resolve_gcp_project(project)
    raw: list[dict[str, Any]] | None = None
    source = "rest"
    try:
        raw = _list_instances_via_rest(proj)
    except Exception:
        raw = None
    if raw is None:
        source = "gcloud"
        res = _run_cmd(["gcloud", "compute", "instances", "list", f"--project={proj}", "--format=json"], timeout=30)
        if res.returncode != 0:
            raise RuntimeError(f"gcloud list failed: {res.stderr.strip()}")
        raw = json.loads(res.stdout or "[]")
    ledger = load_ledger()
    ledger_instances = ledger.get("instances", {})
    reg = read_host_registry()
    reg_by_name = {str(h.get("name")): h for h in reg.get("hosts", []) if isinstance(h, dict) and h.get("name")}

    now_ts = _utc_now().timestamp()
    items: list[dict[str, Any]] = []
    for vm in raw:
        labels = vm.get("labels") or {}
        managed = labels.get(MANAGED_LABEL_KEY) == MANAGED_LABEL_VAL
        if managed_only and not managed:
            continue
        name = vm.get("name", "")
        zone_url = vm.get("zone", "")
        zone = zone_url.rsplit("/", 1)[-1]
        region = zone.rsplit("-", 1)[0] if "-" in zone else ""
        machine_url = vm.get("machineType", "")
        machine_type = machine_url.rsplit("/", 1)[-1]
        ext_ip = _extract_external_ip(vm)
        ledger_entry = ledger_instances.get(name, {})
        sa_list = vm.get("serviceAccounts") or []
        sa_first = sa_list[0] if sa_list and isinstance(sa_list[0], dict) else {}
        sa_email = str(sa_first.get("email") or "")
        sa_scopes = [str(s) for s in (sa_first.get("scopes") or []) if s]
        sched = vm.get("scheduling") or {}
        prov_model = str(sched.get("provisioningModel") or ("SPOT" if sched.get("preemptible") else "STANDARD"))
        is_spot = prov_model == "SPOT"
        creation_ts = str(vm.get("creationTimestamp") or "")
        status = str(vm.get("status") or "UNKNOWN")
        uptime_seconds: int | None = None
        if status == "RUNNING" and creation_ts:
            parsed_ts = _parse_iso_ts(creation_ts)
            if parsed_ts > 0:
                uptime_seconds = max(0, int(now_ts - parsed_ts))

        vcpu: int | None = None
        ram_gb: float | None = None
        est_hourly: float | None = ledger_entry.get("hourly_usd")
        isa_feats: list[str] = list(SERIES_CATALOG.get(series_for_machine_type(machine_type), {}).get("isa_features") or [])
        try:
            spec = resolve_shape_spec(machine_type, region=region or "us-central1", zone=zone or None)
            vcpu = spec.vcpu
            ram_gb = spec.ram_gb
            isa_feats = list(spec.isa_features)
            if est_hourly is None:
                est_hourly = spec.total_hourly_usd
        except Exception:
            pass

        reg_entry = reg_by_name.get(name, {})
        licenses: list[str] = []
        has_scratch_disk = False
        non_autodelete_disks: list[str] = []
        for d in vm.get("disks") or []:
            if isinstance(d, dict):
                if str(d.get("type") or "").upper() == "SCRATCH":
                    has_scratch_disk = True
                if d.get("autoDelete") is False and d.get("deviceName"):
                    non_autodelete_disks.append(str(d["deviceName"]))
                for lic in d.get("licenses") or []:
                    if lic:
                        licenses.append(str(lic))
        meta_map = {
            str(it.get("key")): str(it.get("value") or "")
            for it in ((vm.get("metadata") or {}).get("items") or [])
            if isinstance(it, dict) and it.get("key")
        }
        has_sccache_nvme = (
            labels.get("spot-sccache-nvme") == "true"
            or bool(ledger_entry.get("sccache_nvme"))
            or (managed and has_scratch_disk)
        )
        sccache_dir_val = (
            meta_map.get("spot-sccache-dir")
            or ledger_entry.get("sccache_dir")
            or ("/mnt/sccache" if has_sccache_nvme else None)
        )
        sccache_mode_val = (
            labels.get("spot-sccache-mode")
            or ledger_entry.get("sccache_disk_mode")
            or ("lssd_shape" if machine_type.endswith("-lssd") else ("local_ssd_flag" if has_scratch_disk else None))
        )
        aliases_val = ledger_entry.get("ssh_aliases") or reg_entry.get("ssh_aliases") or _resolve_ssh_aliases(name)
        is_floor = bool(
            labels.get("spot-floor") == "true"
            or ledger_entry.get("floor")
            or reg_entry.get("floor")
        )
        is_pinned = bool(ledger_entry.get("pinned") or reg_entry.get("pinned") or is_floor)
        rust_tc = (
            reg_entry.get("rust_toolchain")
            or ledger_entry.get("rust_toolchain")
            or (ledger_entry.get("toolchain_config") or {}).get("rust_toolchain")
        )
        items.append(
            {
                "id": str(vm.get("id") or ""),
                "name": name,
                "zone": zone,
                "region": region,
                "machine_type": machine_type,
                "vcpu": vcpu,
                "ram_gb": ram_gb,
                "status": status,
                "managed_by_plugin": managed,
                "is_spot": is_spot,
                "can_delete_default": bool(managed or is_spot),
                "arch": labels.get("spot-arch") or ledger_entry.get("arch") or SERIES_CATALOG.get(series_for_machine_type(machine_type), {}).get("arch", "unknown"),
                "isa_features": reg_entry.get("isa_features") or isa_feats,
                "ip": ext_ip,
                "external_ip": ext_ip,
                "ssh_alias": aliases_val[0] if aliases_val else f"spot-{name}",
                "ssh_aliases": aliases_val,
                "floor": is_floor,
                "pinned": is_pinned,
                "rust_toolchain": rust_tc,
                "hourly_usd": est_hourly,
                "max_runtime_minutes": ledger_entry.get("max_runtime_minutes"),
                "creation_timestamp": creation_ts,
                "uptime_seconds": uptime_seconds,
                "service_account": sa_email,
                "scopes": sa_scopes,
                "provisioning_model": prov_model,
                "sccache_nvme": has_sccache_nvme,
                "sccache_dir": sccache_dir_val,
                "sccache_disk_mode": sccache_mode_val,
                "non_autodelete_disks": non_autodelete_disks,
                "licenses": licenses,
            }
        )
    res_out = {
        "project": proj,
        "source": source,
        "count": len(items),
        "instances": items,
        "budget": summarize_budget(ledger),
    }
    with _FLEET_VM_LOCK:
        _FLEET_VM_CACHE[(proj, managed_only)] = (time.time(), res_out)
    return res_out


def _list_gcp_instances_cached(project: str | None = None, managed_only: bool = False, max_age_s: float = 15.0) -> dict[str, Any]:
    """Return recently cached VM list for fast telemetry polling unless list_gcp_instances is patched/mocked."""
    if getattr(list_gcp_instances, "__module__", "") == __name__ and max_age_s > 0:
        proj = resolve_gcp_project(project)
        with _FLEET_VM_LOCK:
            cached = _FLEET_VM_CACHE.get((proj, managed_only))
            if cached and (time.time() - cached[0]) < max_age_s:
                return cached[1]
    return list_gcp_instances(project=project, managed_only=managed_only)


def _resolve_ssh_identities(explicit_identity: str | None = None) -> list[Path]:
    """Return candidate SSH private key paths in priority order (plugin key -> google_compute_engine -> id_ed25519/id_rsa)."""
    if explicit_identity and explicit_identity.strip():
        return [Path(explicit_identity).expanduser()]
    candidates: list[Path] = []
    plugin_priv, _ = resolve_ssh_keypair(create_if_missing=False)
    if plugin_priv.exists():
        candidates.append(plugin_priv)
    ssh_dir = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh")))
    for extra_name in ("google_compute_engine", "id_ed25519", "id_rsa"):
        p = ssh_dir / extra_name
        if p.exists() and p not in candidates:
            candidates.append(p)
        home_p = Path.home() / ".ssh" / extra_name
        if home_p.exists() and home_p not in candidates:
            candidates.append(home_p)
    if not candidates:
        created_priv, _ = resolve_ssh_keypair(create_if_missing=True)
        candidates.append(created_priv)
    return candidates


def _run_remote_ssh_command(
    *,
    vm_name: str,
    vm_zone: str,
    project: str,
    command: str,
    external_ip: str | None = None,
    ssh_user: str | None = None,
    identity_file: str | None = None,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Execute a command on a GCE VM via direct SSH (trying cached/candidate identities) with automatic gcloud compute ssh fallback."""
    user = ssh_user or resolve_ssh_user()
    keys = _resolve_ssh_identities(identity_file)
    timeout = max(5, min(600, int(timeout_seconds)))
    res: subprocess.CompletedProcess[str] | None = None
    auth_method = "gcloud_compute_ssh"

    if external_ip:
        cache_key = (vm_name, external_ip)
        ordered_keys = list(keys)
        if not identity_file:
            with _SSH_KEY_LOCK:
                cached_path = _SSH_KEY_CACHE.get(cache_key)
            if cached_path and cached_path in ordered_keys:
                ordered_keys.remove(cached_path)
                ordered_keys.insert(0, cached_path)
        for key_path in ordered_keys:
            res = _run_cmd(
                [
                    "ssh",
                    "-i",
                    str(key_path),
                    "-o",
                    "IdentitiesOnly=yes",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=accept-new",
                    "-o",
                    "ConnectTimeout=10",
                    f"{user}@{external_ip}",
                    command,
                ],
                timeout=timeout,
            )
            auth_method = f"direct_ssh:{key_path.name}"
            if res.returncode != 255:
                if not identity_file:
                    with _SSH_KEY_LOCK:
                        _SSH_KEY_CACHE[cache_key] = key_path
                break
            if not identity_file:
                with _SSH_KEY_LOCK:
                    if _SSH_KEY_CACHE.get(cache_key) == key_path:
                        _SSH_KEY_CACHE.pop(cache_key, None)

    if res is None or res.returncode == 255:
        auth_method = "gcloud_compute_ssh"
        gcloud_cmd = ["gcloud", "compute", "ssh", vm_name, f"--zone={vm_zone}", f"--project={project}", "--quiet"]
        if identity_file and identity_file.strip():
            gcloud_cmd.append(f"--ssh-key-file={Path(identity_file).expanduser()}")
        gcloud_cmd.append(f"--command={command}")
        res = _run_cmd(gcloud_cmd, timeout=max(timeout, 60))

    return {
        "ok": res.returncode == 0,
        "returncode": res.returncode,
        "auth_method": auth_method,
        "stdout": (res.stdout or "")[-16384:],
        "stderr": (res.stderr or "")[-8192:],
    }


def ssh_exec_on_instances(
    *,
    targets: str | list[str],
    command: str,
    zone: str | None = None,
    ssh_user: str | None = None,
    identity_file: str | None = None,
    timeout_seconds: int = 120,
    project: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Preview (confirm=False) or execute (confirm=True) a shell command across running Spot VMs via SSH or gcloud compute ssh."""
    cmd_text = (command or "").strip()
    if not cmd_text:
        raise ValueError("command must be a non-empty string")
    timeout = int(timeout_seconds)
    if timeout < 5 or timeout > 600:
        raise ValueError("timeout_seconds must be between 5 and 600")

    proj = resolve_gcp_project(project)
    live = list_gcp_instances(project=proj, managed_only=False)
    all_vms = live["instances"]
    by_name = {vm["name"]: vm for vm in all_vms}

    selected: list[dict[str, Any]] = []
    if targets == "all" or (isinstance(targets, list) and len(targets) == 1 and str(targets[0]).strip().lower() == "all"):
        selected = [
            vm for vm in all_vms
            if vm.get("status") == "RUNNING" and (not zone or vm.get("zone") == zone)
        ]
        selected.sort(key=lambda v: str(v.get("name", "")))
    else:
        name_list = [targets] if isinstance(targets, str) else [str(t).strip() for t in targets if str(t).strip()]
        if not name_list:
            raise ValueError("targets must be 'all' or a non-empty list of instance names")
        for nm in name_list:
            vm = by_name.get(nm)
            if vm is None:
                raise ValueError(f"Instance '{nm}' not found in project '{proj}'")
            if vm.get("status") != "RUNNING":
                raise ValueError(f"Instance '{nm}' is not RUNNING (status={vm.get('status')})")
            selected.append(vm)

    keys = _resolve_ssh_identities(identity_file)
    target_summaries = [
        {
            "name": vm["name"],
            "zone": zone or vm["zone"],
            "external_ip": vm.get("external_ip"),
            "arch": vm.get("arch", "unknown"),
            "status": vm.get("status"),
        }
        for vm in selected
    ]

    if not confirm:
        return {
            "status": "dry_run",
            "confirm": False,
            "project": proj,
            "command": cmd_text,
            "timeout_seconds": timeout,
            "target_count": len(target_summaries),
            "targets": target_summaries,
            "candidate_identities": [p.name for p in keys],
            "fallback": "gcloud compute ssh (handles IAP + GCE SSH metadata)",
            "message": "Pass confirm=True to execute this command on the target VM(s).",
        }

    def _exec_one(item: dict[str, Any]) -> dict[str, Any]:
        res = _run_remote_ssh_command(
            vm_name=item["name"],
            vm_zone=item["zone"],
            project=proj,
            command=cmd_text,
            external_ip=item.get("external_ip"),
            ssh_user=ssh_user,
            identity_file=identity_file,
            timeout_seconds=timeout,
        )
        return {**item, **res}

    results: list[dict[str, Any]] = []
    if target_summaries:
        with ThreadPoolExecutor(max_workers=min(8, len(target_summaries))) as pool:
            results = list(pool.map(_exec_one, target_summaries))

    succeeded = sum(1 for r in results if r["ok"])
    failed = len(results) - succeeded
    return {
        "status": "completed" if failed == 0 else "partial_failure",
        "confirm": True,
        "project": proj,
        "command": cmd_text,
        "succeeded_count": succeeded,
        "failed_count": failed,
        "results": results,
    }


def generate_ssh_config(
    *,
    name: str,
    zone: str | None = None,
    host_ip: str | None = None,
    mode: str = "auto",
    ssh_user: str | None = None,
    ssh_alias_prefix: str = "spot-",
    ssh_aliases: list[str] | None = None,
    identity_file: str | None = None,
    write_config: bool = False,
    verify_ssh: bool = False,
    project: str | None = None,
) -> dict[str, Any]:
    """Generate an OpenSSH config block (with both prefixed and bare aliases) and optionally verify connectivity."""
    user = ssh_user or resolve_ssh_user()
    candidates = _resolve_ssh_identities(identity_file)
    priv_key = candidates[0]

    resolved_zone = zone
    resolved_ip = host_ip
    ledger = load_ledger()
    entry = ledger.get("instances", {}).get(name, {})
    if not resolved_ip and mode != "iap":
        resolved_zone = resolved_zone or entry.get("zone")
        resolved_ip = entry.get("external_ip")
        if not resolved_ip and shutil.which("gcloud"):
            try:
                live = list_gcp_instances(project=project, managed_only=False)
                for vm in live["instances"]:
                    if vm["name"] == name:
                        resolved_zone = resolved_zone or vm["zone"]
                        resolved_ip = vm["external_ip"]
                        break
            except RuntimeError:
                pass

    resolved_mode = mode
    if resolved_mode == "auto":
        resolved_mode = "direct" if resolved_ip else "iap"

    aliases = _resolve_ssh_aliases(name, ssh_alias_prefix, ssh_aliases or entry.get("ssh_aliases"))
    alias = aliases[0]
    host_line = " ".join(aliases)
    proj_for_iap = resolve_gcp_project(project) if resolved_mode != "direct" else (project or "")

    def _render_block(key_path: Path) -> str:
        if resolved_mode == "direct":
            if not resolved_ip:
                raise RuntimeError(f"No external IP found for '{name}'. Use mode='iap' or pass host_ip.")
            return (
                f"Host {host_line}\n"
                f"    HostName {resolved_ip}\n"
                f"    User {user}\n"
                f"    IdentityFile {key_path}\n"
                f"    IdentitiesOnly yes\n"
                f"    StrictHostKeyChecking accept-new\n"
                f"    ServerAliveInterval 30\n"
            )
        if not resolved_zone:
            raise ValueError("zone is required for IAP SSH config")
        return (
            f"Host {host_line}\n"
            f"    HostName {name}.{resolved_zone}.{proj_for_iap}\n"
            f"    User {user}\n"
            f"    IdentityFile {key_path}\n"
            f"    IdentitiesOnly yes\n"
            f"    StrictHostKeyChecking accept-new\n"
            f"    ProxyCommand gcloud compute start-iap-tunnel {name} %p --listen-on-stdin --zone={resolved_zone} --project={proj_for_iap}\n"
        )

    block = _render_block(priv_key)

    config_file = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh"))) / "config.d" / "spot-instance.conf"
    include_ensured = False
    if write_config:
        cleanup_ssh_known_hosts()
        config_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        existing = config_file.read_text(encoding="utf-8") if config_file.exists() else ""
        updated = existing
        for tok in {name, *aliases}:
            pattern = re.compile(rf"(?ms)^Host [^\n]*\b{re.escape(tok)}\b[^\n]*\n(?:^[ \t]+.*\n?)*")
            updated = pattern.sub("", updated)
        updated = updated.rstrip()
        new_text = (updated + "\n\n" + block).lstrip()
        config_file.write_text(new_text, encoding="utf-8")
        os.chmod(config_file, 0o600)
        include_ensured = bool(ensure_ssh_config_include().get("include_ensured"))

    verify_result: dict[str, Any] | None = None
    if verify_ssh:
        keys_to_try = [priv_key] if identity_file else candidates
        last_res: subprocess.CompletedProcess[str] | None = None
        used_auth = f"ssh:{priv_key.name}"
        verified_aliases: list[str] = []
        for cand_key in keys_to_try:
            cand_block = _render_block(cand_key)
            with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False, encoding="utf-8") as cf:
                cf.write(cand_block)
                temp_conf = Path(cf.name)
            try:
                res = _run_cmd(
                    [
                        "ssh",
                        "-F",
                        str(temp_conf),
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "ConnectTimeout=10",
                        alias,
                        "uname -a && uptime",
                    ],
                    timeout=20,
                )
                last_res = res
                used_auth = f"ssh:{cand_key.name}"
                if res.returncode == 0:
                    priv_key = cand_key
                    block = cand_block
                    verified_aliases = [alias]
                    if write_config and len(aliases) > 1:
                        for extra_alias in aliases[1:]:
                            ex_res = _run_cmd(
                                [
                                    "ssh",
                                    "-o",
                                    "BatchMode=yes",
                                    "-o",
                                    "ConnectTimeout=10",
                                    extra_alias,
                                    "true",
                                ],
                                timeout=15,
                            )
                            if ex_res.returncode == 0:
                                verified_aliases.append(extra_alias)
                    break
                if res.returncode != 255:
                    break
            finally:
                temp_conf.unlink(missing_ok=True)

        if (last_res is None or last_res.returncode == 255) and resolved_zone:
            proj_fb = proj_for_iap or resolve_gcp_project(project)
            fb_res = _run_cmd(
                [
                    "gcloud",
                    "compute",
                    "ssh",
                    name,
                    f"--zone={resolved_zone}",
                    f"--project={proj_fb}",
                    "--quiet",
                    "--command=uname -a && uptime",
                ],
                timeout=30,
            )
            if fb_res.returncode == 0:
                last_res = fb_res
                used_auth = "gcloud_compute_ssh"

        verify_result = {
            "ok": bool(last_res and last_res.returncode == 0),
            "returncode": last_res.returncode if last_res else 1,
            "auth_method": used_auth,
            "verified_aliases": verified_aliases,
            "stdout": last_res.stdout.strip() if last_res else "",
            "stderr": last_res.stderr.strip() if last_res else "",
        }

    if write_config and verify_ssh and verify_result and verify_result.get("ok"):
        # Ensure final chosen identity key is written if fallback key succeeded
        block = _render_block(priv_key)
        existing = config_file.read_text(encoding="utf-8") if config_file.exists() else ""
        updated = existing
        for tok in {name, *aliases}:
            pattern = re.compile(rf"(?ms)^Host [^\n]*\b{re.escape(tok)}\b[^\n]*\n(?:^[ \t]+.*\n?)*")
            updated = pattern.sub("", updated)
        updated = updated.rstrip()
        config_file.write_text((updated + "\n\n" + block).lstrip(), encoding="utf-8")
        os.chmod(config_file, 0o600)

    gcloud_ssh_cmd = (
        f"gcloud compute ssh {name} --zone={resolved_zone} --project={proj_for_iap or project or '<project>'}"
        if resolved_zone
        else None
    )
    direct_ssh_cmd = (
        f"ssh -i {priv_key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new {user}@{resolved_ip}"
        if resolved_ip
        else None
    )

    return {
        "alias": alias,
        "aliases": aliases,
        "mode": resolved_mode,
        "zone": resolved_zone,
        "external_ip": resolved_ip,
        "ssh_user": user,
        "identity_file": str(priv_key),
        "ssh_config": block,
        "written_to": str(config_file) if write_config else None,
        "include_ensured": include_ensured,
        "connect_command": f"ssh {aliases[-1]}",
        "direct_ssh_command": direct_ssh_cmd,
        "gcloud_ssh_command": gcloud_ssh_cmd,
        "verify": verify_result,
    }


def _prune_ssh_config_aliases(names: list[str], ssh_alias_prefix: str = "spot-") -> None:
    """Remove terminated VM Host blocks from SPOT_SSH_DIR/config.d/spot-instance.conf."""
    config_file = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh"))) / "config.d" / "spot-instance.conf"
    if not config_file.is_file():
        return
    text = config_file.read_text(encoding="utf-8")
    for nm in names:
        for alias in (f"{ssh_alias_prefix}{nm}", nm):
            pattern = re.compile(rf"(?ms)^Host [^\n]*\b{re.escape(alias)}\b[^\n]*\n(?:^[ \t]+.*\n?)*")
            text = pattern.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", text).strip()
    config_file.write_text((cleaned + "\n") if cleaned else "", encoding="utf-8")
    os.chmod(config_file, 0o600)


def sync_all_ssh_configs(
    *,
    project: str | None = None,
    ssh_user: str | None = None,
    ssh_alias_prefix: str = "spot-",
    ssh_aliases: list[str] | None = None,
    identity_file: str | None = None,
    demo_instances: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write Host blocks for all RUNNING VMs to config.d/spot-instance.conf and clean stale known_hosts."""
    user = ssh_user or resolve_ssh_user()
    priv_key = _resolve_ssh_identities(identity_file)[0]
    ledger = load_ledger()
    ledger_instances = ledger.get("instances", {})
    if demo_instances is not None:
        proj = project or "demo-project"
        vms = [vm for vm in demo_instances if vm.get("status", "RUNNING") == "RUNNING"]
    else:
        proj = resolve_gcp_project(project)
        live = list_gcp_instances(project=proj, managed_only=False)
        vms = [vm for vm in live["instances"] if vm.get("status") == "RUNNING"]

    live_ips = {str(vm.get("external_ip") or vm.get("ip") or "") for vm in vms if (vm.get("external_ip") or vm.get("ip"))}
    live_names = {str(vm.get("name") or "") for vm in vms if vm.get("name")}
    stale_ips: list[str] = []
    stale_hosts: list[str] = []
    for lname, lentry in ledger_instances.items():
        if isinstance(lentry, dict) and lname not in live_names:
            stale_hosts.extend([lname, f"{ssh_alias_prefix}{lname}"])
            lip = str(lentry.get("external_ip") or "")
            if lip and lip not in live_ips:
                stale_ips.append(lip)
    known_hosts_cleanup = cleanup_ssh_known_hosts(hostnames=stale_hosts, ips=stale_ips)

    blocks: list[str] = []
    hosts_summary: list[dict[str, Any]] = []
    for vm in sorted(vms, key=lambda v: str(v.get("name", ""))):
        name = str(vm["name"])
        zone = str(vm.get("zone") or "")
        ext_ip = vm.get("external_ip") or vm.get("ip")
        vm_aliases = _resolve_ssh_aliases(name, ssh_alias_prefix, ssh_aliases or vm.get("ssh_aliases"))
        alias = vm_aliases[0]
        host_line = " ".join(vm_aliases)
        mode = "direct" if ext_ip else "iap"
        if mode == "direct":
            block = (
                f"Host {host_line}\n"
                f"    HostName {ext_ip}\n"
                f"    User {user}\n"
                f"    IdentityFile {priv_key}\n"
                f"    IdentitiesOnly yes\n"
                f"    StrictHostKeyChecking accept-new\n"
                f"    ServerAliveInterval 30\n"
            )
        else:
            block = (
                f"Host {host_line}\n"
                f"    HostName {name}.{zone}.{proj}\n"
                f"    User {user}\n"
                f"    IdentityFile {priv_key}\n"
                f"    IdentitiesOnly yes\n"
                f"    StrictHostKeyChecking accept-new\n"
                f"    ProxyCommand gcloud compute start-iap-tunnel {name} %p --listen-on-stdin --zone={zone} --project={proj}\n"
            )
        blocks.append(block)
        hosts_summary.append(
            {
                "name": name,
                "alias": alias,
                "aliases": vm_aliases,
                "zone": zone,
                "external_ip": ext_ip,
                "mode": mode,
                "connect_command": f"ssh {vm_aliases[-1]}",
                "direct_ssh_command": (
                    f"ssh -i {priv_key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new {user}@{ext_ip}"
                    if ext_ip
                    else None
                ),
                "gcloud_ssh_command": f"gcloud compute ssh {name} --zone={zone} --project={proj}",
            }
        )

    config_file = Path(os.environ.get("SPOT_SSH_DIR", str(Path.home() / ".ssh"))) / "config.d" / "spot-instance.conf"
    config_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    content = "# Managed by spot-instance plugin\n\n" + "\n".join(blocks) if blocks else "# Managed by spot-instance plugin (no active VMs)\n"
    config_file.write_text(content, encoding="utf-8")
    os.chmod(config_file, 0o600)
    inc = ensure_ssh_config_include()

    return {
        "status": "synced",
        "project": proj,
        "written_to": str(config_file),
        "include_ensured": bool(inc.get("include_ensured")),
        "ssh_config_path": inc.get("config_path"),
        "synced_count": len(hosts_summary),
        "known_hosts_cleanup": known_hosts_cleanup,
        "ssh_config": content,
        "hosts": hosts_summary,
    }


def configure_sshd_on_instances(
    *,
    targets: str | list[str] = "all",
    zone: str | None = None,
    ssh_user: str | None = None,
    sshd_config: dict[str, Any] | None = None,
    extra_public_keys: list[str] | None = None,
    include_local_keys: bool = True,
    disable_oslogin: bool = False,
    sync_local_ssh_config: bool = True,
    project: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Preview (confirm=False) or apply /etc/ssh/sshd_config.d/99-spot-native.conf and authorized_keys in parallel."""
    proj = resolve_gcp_project(project)
    live = list_gcp_instances(project=proj, managed_only=False)
    all_vms = live["instances"]
    by_name = {vm["name"]: vm for vm in all_vms}

    selected_vms: list[dict[str, Any]] = []
    if targets == "all" or (isinstance(targets, list) and len(targets) == 1 and str(targets[0]).strip().lower() == "all"):
        spot_running = [vm for vm in all_vms if vm.get("status") == "RUNNING" and (vm.get("provisioning_model") in (None, "", "SPOT"))]
        if not spot_running:
            spot_running = [vm for vm in all_vms if vm.get("status") == "RUNNING"]
        if zone:
            spot_running = [vm for vm in spot_running if vm.get("zone") == zone]
        selected_vms = sorted(spot_running, key=lambda v: str(v.get("name", "")))
    else:
        name_list = [targets] if isinstance(targets, str) else [str(t).strip() for t in targets if str(t).strip()]
        if not name_list:
            raise ValueError("targets must be 'all' or a non-empty list of instance names")
        for nm in name_list:
            vm = by_name.get(nm)
            if vm is None:
                raise ValueError(f"Instance '{nm}' not found in project '{proj}'")
            if vm.get("status") != "RUNNING":
                raise ValueError(f"Instance '{nm}' is not RUNNING (status={vm.get('status')})")
            selected_vms.append(vm)

    dropin_text = render_sshd_dropin(sshd_config)
    user = ssh_user or resolve_ssh_user()
    if include_local_keys:
        pubkeys = collect_local_public_keys(extra_ssh_keys=extra_public_keys, create_plugin_key=confirm)
    else:
        pubkeys = [k.strip() for k in (extra_public_keys or []) if _is_valid_pubkey(str(k or ""))]

    assessed: list[dict[str, Any]] = []
    for vm in selected_vms:
        vm_zone = zone or vm.get("zone") or ""
        licenses = [str(lic).lower() for lic in (vm.get("licenses") or [])]
        is_cos = any("cos-cloud" in lic or "cos-stable" in lic for lic in licenses)
        assessed.append(
            {
                "name": vm["name"],
                "zone": vm_zone,
                "external_ip": vm.get("external_ip"),
                "arch": vm.get("arch", "unknown"),
                "readiness": "unsupported_os" if is_cos else "ready",
                "skipped_reason": "Container-Optimized OS does not allow modifying /etc/ssh/sshd_config.d." if is_cos else None,
            }
        )

    if not confirm:
        return {
            "status": "dry_run",
            "confirm": False,
            "project": proj,
            "dropin_path": "/etc/ssh/sshd_config.d/99-spot-native.conf",
            "dropin_content": dropin_text,
            "ssh_user": user,
            "public_key_count": len(pubkeys),
            "disable_oslogin": disable_oslogin,
            "sync_local_ssh_config": sync_local_ssh_config,
            "target_count": len(assessed),
            "targets": assessed,
            "message": "Pass confirm=True to apply 99-spot-native.conf, validate with sshd -t, and reload sshd.",
        }

    remote_script = build_sshd_apply_script(dropin_text, user, pubkeys, as_root=False)

    def _apply_one(item: dict[str, Any]) -> dict[str, Any]:
        if item["readiness"] == "unsupported_os":
            return {**item, "status": "skipped", "ok": False, "detail": item["skipped_reason"]}
        if disable_oslogin:
            _run_cmd(
                [
                    "gcloud",
                    "compute",
                    "instances",
                    "add-metadata",
                    item["name"],
                    f"--zone={item['zone']}",
                    f"--project={proj}",
                    "--metadata=enable-oslogin=FALSE",
                ],
                timeout=30,
            )
        res = _run_remote_ssh_command(
            vm_name=item["name"],
            vm_zone=item["zone"],
            project=proj,
            command=remote_script,
            external_ip=item.get("external_ip"),
            ssh_user=user,
            timeout_seconds=120,
        )
        ok = bool(res["ok"]) and "SPOT_SSHD_CONFIGURED" in (res.get("stdout") or "")
        return {
            **item,
            "status": "configured" if ok else "failed",
            "ok": ok,
            "auth_method": res.get("auth_method"),
            "returncode": res.get("returncode"),
            "detail": (res.get("stdout") or res.get("stderr") or "").strip()[-400:],
        }

    results: list[dict[str, Any]] = []
    if assessed:
        with ThreadPoolExecutor(max_workers=min(8, len(assessed))) as pool:
            results = list(pool.map(_apply_one, assessed))

    local_sync: dict[str, Any] | None = None
    if sync_local_ssh_config:
        try:
            local_sync = sync_all_ssh_configs(project=proj, ssh_user=user)
        except Exception as exc:
            local_sync = {"status": "error", "error": str(exc)}

    configured_count = sum(1 for r in results if r["status"] == "configured")
    failed_count = sum(1 for r in results if r["status"] == "failed")
    skipped_count = sum(1 for r in results if r["status"] == "skipped")
    return {
        "status": "completed" if failed_count == 0 else "partial_failure",
        "confirm": True,
        "project": proj,
        "dropin_path": "/etc/ssh/sshd_config.d/99-spot-native.conf",
        "dropin_content": dropin_text,
        "public_key_count": len(pubkeys),
        "configured_count": configured_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "results": results,
        "local_ssh_sync": local_sync,
    }


def _delete_instance_via_rest(
    proj: str,
    zone: str,
    name: str,
    non_autodelete_disks: list[str] | None = None,
) -> dict[str, Any]:
    """Initiate non-blocking GCE instance deletion over pooled HTTPS, ensuring attached disks auto-delete first."""
    token = get_access_token()
    q_proj = urllib.parse.quote(proj, safe="")
    q_zone = urllib.parse.quote(zone, safe="")
    q_name = urllib.parse.quote(name, safe="")
    for dev in non_autodelete_disks or []:
        q_dev = urllib.parse.quote(str(dev), safe="")
        try:
            _https_json_request(
                "compute.googleapis.com",
                f"/compute/v1/projects/{q_proj}/zones/{q_zone}/instances/{q_name}/setDiskAutoDelete?autoDelete=true&deviceName={q_dev}",
                method="POST",
                token=token,
                timeout=15,
            )
        except Exception:
            pass
    try:
        return _https_json_request(
            "compute.googleapis.com",
            f"/compute/v1/projects/{q_proj}/zones/{q_zone}/instances/{q_name}",
            method="DELETE",
            token=token,
            timeout=20,
        )
    except RuntimeError as exc:
        if "(404)" in str(exc):
            return {"status": "already_gone"}
        raise


GITHUB_ORG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
GITHUB_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


def _extract_github_target_from_runner_cfg(
    github_runner: dict[str, Any] | None,
) -> tuple[str | None, str | None]:
    """Return (org, hostname) when github_runner targets an org runner pool."""
    if not isinstance(github_runner, dict):
        return None, None
    raw_url = str(github_runner.get("url") or "").strip().rstrip("/")
    if raw_url:
        parsed = urllib.parse.urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port is not None
            or parsed.query
            or parsed.fragment
            or not host
            or not GITHUB_HOST_RE.match(host)
        ):
            return None, None
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 1 and GITHUB_ORG_RE.match(parts[0]):
            return parts[0], host
        return None, None
    raw_target = str(github_runner.get("target") or "").strip().strip("/")
    if raw_target and "/" not in raw_target and GITHUB_ORG_RE.match(raw_target):
        return raw_target, "github.com"
    return None, None


def _extract_github_org_from_runner_cfg(github_runner: dict[str, Any] | None) -> str | None:
    """Return a GitHub organization slug when github_runner targets an org runner pool."""
    return _extract_github_target_from_runner_cfg(github_runner)[0]


_SLOT_SUFFIX_RE = re.compile(r"^(?:slot-?)?\d+$")


def _runner_matches_single_vm(runner: dict[str, Any], vm_name: str) -> bool:
    rname = str(runner.get("name") or "")
    labels = {
        str(lb.get("name") or "")
        for lb in (runner.get("labels") or [])
        if isinstance(lb, dict)
    }
    if rname == vm_name or vm_name in labels or f"spot-vm:{vm_name}" in labels:
        return True
    prefix = f"{vm_name}-"
    if rname.startswith(prefix):
        suffix = rname[len(prefix):]
        return bool(_SLOT_SUFFIX_RE.match(suffix))
    return False


def _classify_runner_vm_ownership(
    runner: dict[str, Any],
    vm_names: list[str],
    exclude_vm_names: set[str] | None = None,
    *,
    allow_multi_target_owned: bool = False,
) -> tuple[str, list[str]]:
    """Classify runner ownership as ('owned'|'ambiguous'|'none', candidate_target_vms)."""
    labels = {
        str(lb.get("name") or "")
        for lb in (runner.get("labels") or [])
        if isinstance(lb, dict)
    }
    unique_targets = list(dict.fromkeys(vm for vm in vm_names if vm))
    vm_set = set(unique_targets)
    other_vms = [ov for ov in (exclude_vm_names or ()) if ov and ov not in vm_set]

    explicit_vms = {lb[len("spot-vm:"):] for lb in labels if lb.startswith("spot-vm:") and lb[len("spot-vm:"):]}
    if explicit_vms:
        target_explicit = [vm for vm in unique_targets if vm in explicit_vms]
        other_explicit = [ov for ov in other_vms if ov in explicit_vms]
        if (
            target_explicit
            and not other_explicit
            and explicit_vms.issubset(vm_set)
            and (len(target_explicit) == 1 or allow_multi_target_owned)
        ):
            return "owned", target_explicit
        if target_explicit:
            return "ambiguous", target_explicit
        return "none", []

    target_labeled = [vm for vm in unique_targets if vm in labels]
    other_labeled = [ov for ov in other_vms if ov in labels]
    if target_labeled or other_labeled:
        if (
            target_labeled
            and not other_labeled
            and (len(target_labeled) == 1 or allow_multi_target_owned)
        ):
            return "owned", target_labeled
        if target_labeled:
            return "ambiguous", target_labeled
        return "none", []

    target_matches = [vm for vm in unique_targets if _runner_matches_single_vm(runner, vm)]
    if not target_matches:
        return "none", []
    other_matches = [ov for ov in other_vms if _runner_matches_single_vm(runner, ov)]
    if not other_matches and (len(target_matches) == 1 or allow_multi_target_owned):
        return "owned", target_matches
    return "ambiguous", target_matches


def _matched_vm_for_runner(
    runner: dict[str, Any],
    vm_names: list[str],
    exclude_vm_names: set[str] | None = None,
) -> str | None:
    """Return matched VM name only when ownership is unambiguous; None otherwise."""
    state, vms = _classify_runner_vm_ownership(runner, vm_names, exclude_vm_names=exclude_vm_names)
    return vms[0] if state == "owned" and len(vms) == 1 else None


def _runner_matches_vm(
    runner: dict[str, Any],
    vm_names: list[str],
    exclude_vm_names: set[str] | None = None,
) -> bool:
    return _matched_vm_for_runner(runner, vm_names, exclude_vm_names=exclude_vm_names) is not None


def _run_gh_api(
    args: list[str],
    *,
    timeout: int = 30,
    github_host: str | None = None,
) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
    cmd = ["gh", "api"]
    host = (github_host or "").strip()
    if host:
        if not GITHUB_HOST_RE.match(host):
            raise ValueError(f"Invalid GitHub hostname: '{github_host}'")
        cmd.extend(["--hostname", host])
    cmd.extend(args)
    try:
        res = _run_cmd(cmd, timeout=timeout)
        return res, None
    except FileNotFoundError:
        return None, "gh CLI is not installed; skipping GitHub runner deregistration"
    except subprocess.TimeoutExpired:
        return None, f"gh api timed out after {timeout}s"


def _list_github_org_runners(
    github_org: str,
    *,
    github_host: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    res, run_err = _run_gh_api(
        ["--paginate", "--slurp", f"orgs/{github_org}/actions/runners?per_page=100"],
        timeout=30,
        github_host=github_host,
    )
    if run_err:
        return [], run_err
    assert res is not None
    if res.returncode != 0:
        err = (res.stderr or res.stdout or f"gh api exited {res.returncode}").strip()
        return [], err
    try:
        payload = json.loads(res.stdout or "[]")
    except ValueError as exc:
        return [], f"invalid JSON from gh api: {exc}"
    pages = payload if isinstance(payload, list) else [payload]
    runners: list[dict[str, Any]] = []
    for page in pages:
        if isinstance(page, dict):
            for item in page.get("runners") or []:
                if isinstance(item, dict):
                    runners.append(item)
    return runners, None


def _deregister_github_runners_for_vms(
    *,
    vm_names: list[str],
    github_org: str,
    github_host: str | None = None,
    drain_timeout_seconds: int = 0,
    force_deregister_busy: bool = False,
    dry_run: bool = False,
    poll_interval_seconds: float = 5.0,
    exclude_vm_names: set[str] | None = None,
    allow_multi_target_delete: bool = False,
) -> dict[str, Any]:
    """Match, optionally drain, and deregister org GitHub Actions runners hosted on target VMs."""
    org = (github_org or "").strip()
    if not org or not GITHUB_ORG_RE.match(org):
        raise ValueError(f"Invalid GitHub organization name: '{github_org}'")
    eff_host = (github_host or "").strip()
    if eff_host and not GITHUB_HOST_RE.match(eff_host):
        raise ValueError(f"Invalid GitHub hostname: '{github_host}'")
    host_arg = eff_host or None

    summary: dict[str, Any] = {
        "org": org,
        "dry_run": dry_run,
        "matched": [],
        "deregistered": [],
        "skipped_busy": [],
        "skipped_busy_vms": [],
        "errors": [],
    }
    if eff_host:
        summary["host"] = eff_host
    if not vm_names:
        return summary

    def _delete_runner(r: dict[str, Any], deleted_keys: set[Any]) -> tuple[str, str | None]:
        rname = str(r.get("name") or "")
        rid = r.get("id")
        rkey = rid if rid is not None else ("name", rname)
        if rkey in deleted_keys:
            return "deleted", None
        if rid is None:
            summary["errors"].append(f"{rname or '<unnamed>'}: missing runner id")
            deleted_keys.add(rkey)
            return "missing_id", None
        del_res, del_err = _run_gh_api(
            ["-X", "DELETE", f"orgs/{org}/actions/runners/{rid}"],
            timeout=20,
            github_host=host_arg,
        )
        if del_err:
            return "failed", del_err
        if del_res is not None and del_res.returncode == 0:
            summary["deregistered"].append(rname)
            deleted_keys.add(rkey)
            return "deleted", None
        msg = (del_res.stderr or del_res.stdout).strip() if del_res is not None else "unknown error"
        return "failed", msg

    matched_by_key: dict[Any, dict[str, Any]] = {}
    deleted_keys: set[Any] = set()

    def _collect_matches(
        runners_list: list[dict[str, Any]],
    ) -> tuple[
        list[tuple[dict[str, Any], list[str]]],
        list[tuple[dict[str, Any], list[str]]],
        list[tuple[dict[str, Any], list[str]]],
    ]:
        idle_pairs: list[tuple[dict[str, Any], list[str]]] = []
        busy_pairs: list[tuple[dict[str, Any], list[str]]] = []
        ambiguous_busy_pairs: list[tuple[dict[str, Any], list[str]]] = []
        for r in runners_list:
            state, owner_vms = _classify_runner_vm_ownership(
                r,
                vm_names,
                exclude_vm_names=exclude_vm_names,
                allow_multi_target_owned=allow_multi_target_delete,
            )
            if state == "none" or not owner_vms:
                continue
            rname = str(r.get("name") or "")
            rid = r.get("id")
            rkey = rid if rid is not None else ("name", rname)
            is_busy_online = r.get("status") == "online" and bool(r.get("busy"))
            if state == "ambiguous":
                if is_busy_online:
                    matched_by_key[rkey] = {
                        "id": rid,
                        "name": rname,
                        "status": str(r.get("status") or ""),
                        "busy": True,
                        "vm": owner_vms[0],
                        "candidate_vms": list(owner_vms),
                        "ambiguous": True,
                    }
                    ambiguous_busy_pairs.append((r, owner_vms))
                elif rkey in matched_by_key:
                    matched_by_key[rkey]["status"] = str(r.get("status") or "")
                    matched_by_key[rkey]["busy"] = bool(r.get("busy"))
                continue
            matched_by_key[rkey] = {
                "id": rid,
                "name": rname,
                "status": str(r.get("status") or ""),
                "busy": bool(r.get("busy")),
                "vm": owner_vms[0],
            }
            if len(owner_vms) > 1:
                matched_by_key[rkey]["candidate_vms"] = list(owner_vms)
            if rkey in deleted_keys:
                continue
            if is_busy_online:
                busy_pairs.append((r, owner_vms))
            else:
                idle_pairs.append((r, owner_vms))
        return idle_pairs, busy_pairs, ambiguous_busy_pairs

    def _delete_idle_pairs(
        idle_list: list[tuple[dict[str, Any], list[str]]],
    ) -> list[tuple[dict[str, Any], list[str]]]:
        """Delete idle runners; recheck failures so runners that turned busy during DELETE enter drain/preservation."""
        failures: list[tuple[dict[str, Any], list[str], str]] = []
        for r, owner_vms in idle_list:
            outcome, err_msg = _delete_runner(r, deleted_keys)
            if outcome == "failed":
                failures.append((r, owner_vms, err_msg or "unknown error"))
        if not failures:
            return []

        fresh_runners, relist_err = _list_github_org_runners(org, github_host=host_arg)
        newly_busy: list[tuple[dict[str, Any], list[str]]] = []
        if relist_err:
            summary["errors"].append(relist_err)
            for r, owner_vms, err_msg in failures:
                rname = str(r.get("name") or "")
                rid = r.get("id")
                rkey = rid if rid is not None else ("name", rname)
                low = err_msg.lower()
                if any(tok in low for tok in ("running a job", "busy", "422", "unprocessable")):
                    if rkey in matched_by_key:
                        matched_by_key[rkey]["busy"] = True
                    newly_busy.append((r, owner_vms))
                else:
                    summary["errors"].append(f"{rname} ({rid}): {err_msg}")
            return newly_busy

        fresh_by_id = {fr.get("id"): fr for fr in fresh_runners if fr.get("id") is not None}
        fresh_by_name = {str(fr.get("name") or ""): fr for fr in fresh_runners if fr.get("name")}
        for r, owner_vms, err_msg in failures:
            rname = str(r.get("name") or "")
            rid = r.get("id")
            rkey = rid if rid is not None else ("name", rname)
            fr = fresh_by_id.get(rid) if rid is not None else fresh_by_name.get(rname)
            if fr is None:
                deleted_keys.add(rkey)
                continue
            if fr.get("status") == "online" and bool(fr.get("busy")):
                entry: dict[str, Any] = {
                    "id": fr.get("id"),
                    "name": str(fr.get("name") or rname),
                    "status": "online",
                    "busy": True,
                    "vm": owner_vms[0],
                }
                if len(owner_vms) > 1:
                    entry["candidate_vms"] = list(owner_vms)
                matched_by_key[rkey] = entry
                newly_busy.append((fr, owner_vms))
            else:
                summary["errors"].append(f"{rname} ({rid}): {err_msg}")
        return newly_busy

    def _merge_busy_pairs(
        existing: list[tuple[dict[str, Any], list[str]]],
        extra: list[tuple[dict[str, Any], list[str]]],
    ) -> list[tuple[dict[str, Any], list[str]]]:
        if not extra:
            return existing
        merged: list[tuple[dict[str, Any], list[str]]] = []
        seen_keys: set[Any] = set()
        for r, owner_vms in existing + extra:
            rname = str(r.get("name") or "")
            rid = r.get("id")
            rkey = rid if rid is not None else ("name", rname)
            if rkey not in seen_keys:
                seen_keys.add(rkey)
                merged.append((r, owner_vms))
        return merged

    runners, list_err = _list_github_org_runners(org, github_host=host_arg)
    if list_err:
        summary["errors"].append(list_err)
        return summary

    idle_pairs, busy_pairs, ambiguous_busy_pairs = _collect_matches(runners)
    if dry_run:
        summary["matched"] = list(matched_by_key.values())
        return summary

    busy_pairs = _merge_busy_pairs(busy_pairs, _delete_idle_pairs(idle_pairs))

    if (busy_pairs or ambiguous_busy_pairs) and drain_timeout_seconds > 0:
        deadline = time.monotonic() + max(0, int(drain_timeout_seconds))
        while busy_pairs or ambiguous_busy_pairs:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(float(poll_interval_seconds), max(0.05, remaining)))
            runners, list_err = _list_github_org_runners(org, github_host=host_arg)
            if list_err:
                summary["errors"].append(list_err)
                break
            idle_pairs, busy_pairs, ambiguous_busy_pairs = _collect_matches(runners)
            busy_pairs = _merge_busy_pairs(busy_pairs, _delete_idle_pairs(idle_pairs))

    skipped_busy_vms_set: set[str] = set()
    for r, owner_vms in busy_pairs:
        rname = str(r.get("name") or "")
        rid = r.get("id")
        if force_deregister_busy:
            outcome, err_msg = _delete_runner(r, deleted_keys)
            if outcome == "failed":
                summary["errors"].append(f"{rname} ({rid}): {err_msg}")
        else:
            if rname and rname not in summary["skipped_busy"]:
                summary["skipped_busy"].append(rname)
            skipped_busy_vms_set.update(owner_vms)
    for r, owner_vms in ambiguous_busy_pairs:
        rname = str(r.get("name") or "")
        if not force_deregister_busy:
            if rname and rname not in summary["skipped_busy"]:
                summary["skipped_busy"].append(rname)
            skipped_busy_vms_set.update(owner_vms)

    summary["matched"] = list(matched_by_key.values())
    summary["skipped_busy_vms"] = sorted(skipped_busy_vms_set)
    return summary


def _wait_for_rest_operation(
    proj: str,
    zone: str,
    op_name: str,
    *,
    timeout_seconds: int = 60,
    poll_interval_seconds: float = 2.0,
) -> tuple[str, str | None]:
    """Poll a GCE zone operation until DONE or timeout; returns ('done'|'failed'|'pending', error_or_none)."""
    if not op_name:
        return "done", None
    q_proj = urllib.parse.quote(proj, safe="")
    q_zone = urllib.parse.quote(zone, safe="")
    q_op = urllib.parse.quote(op_name, safe="")
    deadline = time.monotonic() + max(0, int(timeout_seconds))
    while True:
        try:
            op = _https_json_request(
                "compute.googleapis.com",
                f"/compute/v1/projects/{q_proj}/zones/{q_zone}/operations/{q_op}",
                method="GET",
                timeout=15,
            )
            if isinstance(op, dict) and op.get("status") == "DONE":
                if op.get("error"):
                    return "failed", f"zone operation {op_name} failed: {op['error']}"
                return "done", None
        except RuntimeError as exc:
            if "(404)" in str(exc):
                return "done", None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "pending", f"zone operation {op_name} wait error: {exc}"
        except Exception as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "pending", f"zone operation {op_name} wait error: {exc}"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "pending", f"zone operation {op_name} timed out after {timeout_seconds}s"
        time.sleep(min(float(poll_interval_seconds), max(0.05, remaining)))


def _merge_gh_cleanup(base: dict[str, Any], update: dict[str, Any], *, preserved_busy_vms: list[str]) -> None:
    """Merge a post-deletion GitHub runner sweep summary into the initial cleanup summary."""
    by_key: dict[Any, int] = {}
    for idx, item in enumerate(base["matched"]):
        key = item.get("id") if item.get("id") is not None else ("name", item.get("name"))
        by_key[key] = idx
    for item in update["matched"]:
        key = item.get("id") if item.get("id") is not None else ("name", item.get("name"))
        if key in by_key:
            base["matched"][by_key[key]] = item
        else:
            by_key[key] = len(base["matched"])
            base["matched"].append(item)
    for rname in update["deregistered"]:
        if rname not in base["deregistered"]:
            base["deregistered"].append(rname)
    dereg_set = set(base["deregistered"])
    base["skipped_busy"] = sorted((set(base["skipped_busy"]) | set(update["skipped_busy"])) - dereg_set)
    base["skipped_busy_vms"] = list(preserved_busy_vms)
    base["errors"].extend(update["errors"])


def _settle_ledger_instance(ledger: dict[str, Any], name: str) -> tuple[bool, float]:
    """Mark a running ledger entry terminated and accrue spend; returns (changed, settled_usd)."""
    entry = ledger.get("instances", {}).get(name)
    if not isinstance(entry, dict) or entry.get("status") == "terminated":
        return False, 0.0
    hourly = float(entry.get("hourly_usd", 0.0))
    launched_at = entry.get("launched_at")
    elapsed_hours = 1.0 / 60.0
    if launched_at:
        try:
            dt = datetime.strptime(launched_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            elapsed_hours = max(1.0 / 60.0, (_utc_now() - dt).total_seconds() / 3600.0)
        except ValueError:
            # Fall back to minimum 1-minute billing increment when launched_at is malformed.
            elapsed_hours = 1.0 / 60.0
    settled_usd = round(hourly * elapsed_hours, 5)
    ledger["accrued_spend_usd"] = round(float(ledger.get("accrued_spend_usd", 0.0)) + settled_usd, 5)
    entry["status"] = "terminated"
    entry["terminated_at"] = _utc_iso()
    entry["settled_usd"] = settled_usd
    return True, settled_usd


def terminate_gcp_spot_instances(
    *,
    names: list[str],
    zone: str | None = None,
    allow_prefixes: list[str] | None = None,
    allow_spot: bool = True,
    wait: bool = False,
    project: str | None = None,
    deregister_github_runners: bool = False,
    github_org: str | None = None,
    github_host: str | None = None,
    drain_timeout_seconds: int = 0,
    force_deregister_busy: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """Safely terminate plugin-managed, prefix-authorized, or Spot VMs in parallel (fast non-blocking REST delete by default)."""
    if not names:
        raise ValueError("At least one instance name is required")
    eff_gh_org = (github_org or "").strip()
    if deregister_github_runners and not eff_gh_org:
        raise ValueError("github_org is required when deregister_github_runners=True")
    eff_gh_host = (github_host or "").strip()
    if deregister_github_runners and eff_gh_host and not GITHUB_HOST_RE.match(eff_gh_host):
        raise ValueError(f"Invalid GitHub hostname: '{github_host}'")
    gh_host_arg = eff_gh_host or None

    proj = resolve_gcp_project(project)
    live = list_gcp_instances(project=proj, managed_only=False)
    by_name = {vm["name"]: vm for vm in live["instances"]}
    other_live_vms = set(by_name.keys()) - set(names)
    prefixes = [p.lower() for p in (allow_prefixes or []) if p]

    targets: list[dict[str, Any]] = []
    already_gone: list[str] = []
    for name in names:
        vm = by_name.get(name)
        if vm is None:
            if len(names) > 1 or deregister_github_runners:
                already_gone.append(name)
                continue
            raise ValueError(f"Instance '{name}' not found in project '{proj}'")
        prefix_ok = bool(prefixes and any(name.lower().startswith(p) for p in prefixes))
        spot_ok = bool(allow_spot and vm.get("provisioning_model") == "SPOT")
        if not vm["managed_by_plugin"] and not prefix_ok and not spot_ok:
            raise UnmanagedInstanceError(
                f"Refusing to terminate non-Spot VM '{name}': missing label {MANAGED_LABEL_KEY}={MANAGED_LABEL_VAL} "
                "and no matching allow_prefixes entry. Pre-existing Standard VMs are protected."
            )
        targets.append(
            {
                "name": name,
                "zone": zone or vm["zone"],
                "ip": str(vm.get("external_ip") or ""),
                "non_autodelete_disks": list(vm.get("non_autodelete_disks") or []),
            }
        )

    if not targets and not (deregister_github_runners and already_gone):
        raise ValueError(f"Instance(s) not found in project '{proj}': {', '.join(already_gone)}")

    if not confirm:
        dry_res: dict[str, Any] = {
            "status": "dry_run",
            "confirm": False,
            "project": proj,
            "targets": [{"name": t["name"], "zone": t["zone"], "ip": t["ip"]} for t in targets],
            "already_gone": already_gone,
            "message": "Pass confirm=True to delete these Spot instances and their attached disks.",
        }
        if deregister_github_runners:
            dry_res["github_runner_cleanup"] = _deregister_github_runners_for_vms(
                vm_names=[t["name"] for t in targets] + already_gone,
                github_org=eff_gh_org,
                github_host=gh_host_arg,
                drain_timeout_seconds=drain_timeout_seconds,
                force_deregister_busy=force_deregister_busy,
                dry_run=True,
                exclude_vm_names=other_live_vms,
            )
        return dry_res

    gh_cleanup: dict[str, Any] | None = None
    preserved_busy_vms: list[str] = []
    if deregister_github_runners and targets:
        gh_cleanup = _deregister_github_runners_for_vms(
            vm_names=[t["name"] for t in targets],
            github_org=eff_gh_org,
            github_host=gh_host_arg,
            drain_timeout_seconds=drain_timeout_seconds,
            force_deregister_busy=force_deregister_busy,
            dry_run=False,
            exclude_vm_names=other_live_vms,
        )
        preserved_busy_vms = list(gh_cleanup.get("skipped_busy_vms") or [])
    elif deregister_github_runners:
        gh_cleanup = {
            "org": eff_gh_org,
            "dry_run": False,
            "matched": [],
            "deregistered": [],
            "skipped_busy": [],
            "skipped_busy_vms": [],
            "errors": [],
        }
        if gh_host_arg:
            gh_cleanup["host"] = gh_host_arg

    preserved_set = set(preserved_busy_vms)
    delete_targets = [t for t in targets if t["name"] not in preserved_set]

    if not delete_targets:
        ledger = load_ledger()
        ledger_changed = False
        if already_gone:
            for nm in already_gone:
                changed, _ = _settle_ledger_instance(ledger, nm)
                if changed:
                    ledger_changed = True
            if ledger_changed:
                save_ledger(ledger)
            with _FLEET_VM_LOCK:
                _FLEET_VM_CACHE.clear()
            for nm in already_gone:
                update_host_registry_entry(nm, remove=True)
            _prune_ssh_config_aliases(already_gone)
            cleanup_ssh_known_hosts(
                hostnames=[h for nm in already_gone for h in (nm, f"spot-{nm}")],
                ips=[],
            )
            if deregister_github_runners and gh_cleanup is not None:
                post_cleanup = _deregister_github_runners_for_vms(
                    vm_names=already_gone,
                    github_org=eff_gh_org,
                    github_host=gh_host_arg,
                    drain_timeout_seconds=0,
                    force_deregister_busy=force_deregister_busy,
                    dry_run=False,
                    exclude_vm_names=other_live_vms | preserved_set,
                    allow_multi_target_delete=True,
                )
                _merge_gh_cleanup(gh_cleanup, post_cleanup, preserved_busy_vms=preserved_busy_vms)
        skipped_res: dict[str, Any] = {
            "status": "skipped_busy" if preserved_busy_vms else "terminated",
            "confirm": True,
            "async": False,
            "project": proj,
            "deleted": [],
            "already_gone": already_gone,
            "budget": summarize_budget(ledger),
        }
        if gh_cleanup is not None:
            skipped_res["skipped_busy_vms"] = preserved_busy_vms
            skipped_res["github_runner_cleanup"] = gh_cleanup
        return skipped_res

    use_rest = (not wait) and (live.get("source") == "rest")

    def _delete_one(t: dict[str, Any]) -> tuple[dict[str, Any], subprocess.CompletedProcess[str], str | None]:
        if use_rest:
            try:
                op = _delete_instance_via_rest(
                    proj,
                    t["zone"],
                    t["name"],
                    non_autodelete_disks=t.get("non_autodelete_disks"),
                )
                op_name = None
                if isinstance(op, dict) and op.get("name") and op.get("status") != "DONE":
                    op_name = str(op["name"])
                return t, subprocess.CompletedProcess(args=["rest_delete", t["name"]], returncode=0, stdout="", stderr=""), op_name
            except Exception:
                pass
        res = _run_cmd(
            [
                "gcloud",
                "compute",
                "instances",
                "delete",
                t["name"],
                f"--zone={t['zone']}",
                f"--project={proj}",
                "--delete-disks=all",
                "--quiet",
            ],
            timeout=120,
        )
        return t, res, None

    results: list[tuple[dict[str, Any], subprocess.CompletedProcess[str], str | None]] = []
    with ThreadPoolExecutor(max_workers=min(8, len(delete_targets))) as pool:
        results = list(pool.map(_delete_one, delete_targets))

    ledger = load_ledger()
    ledger_changed = False
    deleted: list[dict[str, Any]] = []
    pending_deletions: list[dict[str, Any]] = []
    errors: list[str] = []

    ops_to_wait: list[tuple[str, str, str]] = (
        [
            (t["name"], t["zone"], op_name)
            for t, res, op_name in results
            if res.returncode == 0 and op_name
        ]
        if deregister_github_runners and use_rest
        else []
    )
    op_outcomes: dict[str, tuple[str, str | None]] = {}
    if ops_to_wait:
        with ThreadPoolExecutor(max_workers=min(8, len(ops_to_wait))) as pool:
            op_outcomes = dict(
                pool.map(
                    lambda triple: (triple[0], _wait_for_rest_operation(proj, triple[1], triple[2])),
                    ops_to_wait,
                )
            )

    for t, res, _op_name in results:
        if res.returncode != 0:
            errors.append(f"{t['name']}: {res.stderr.strip() or res.stdout.strip()}")
            continue
        op_state, op_err = op_outcomes.get(t["name"], ("done", None))
        if op_state == "failed":
            errors.append(f"{t['name']}: {op_err}")
            continue
        if op_state == "pending":
            pending_deletions.append({"name": t["name"], "zone": t["zone"], "ip": t.get("ip", "")})
            if gh_cleanup is not None and op_err:
                gh_cleanup["errors"].append(op_err)
            continue
        changed, settled_usd = _settle_ledger_instance(ledger, t["name"])
        if changed:
            ledger_changed = True
        deleted.append({"name": t["name"], "zone": t["zone"], "ip": t.get("ip", ""), "settled_usd": settled_usd})

    for nm in already_gone:
        changed, _ = _settle_ledger_instance(ledger, nm)
        if changed:
            ledger_changed = True

    if deleted or ledger_changed:
        save_ledger(ledger)
    cleanup_names = [d["name"] for d in deleted] + already_gone
    if cleanup_names:
        with _FLEET_VM_LOCK:
            _FLEET_VM_CACHE.clear()
        for nm in cleanup_names:
            update_host_registry_entry(nm, remove=True)
        _prune_ssh_config_aliases(cleanup_names)
        del_hosts: list[str] = []
        del_ips: list[str] = []
        for d in deleted:
            del_hosts.extend([d["name"], f"spot-{d['name']}"])
            if d.get("ip"):
                del_ips.append(str(d["ip"]))
        for nm in already_gone:
            del_hosts.extend([nm, f"spot-{nm}"])
        cleanup_ssh_known_hosts(hostnames=del_hosts, ips=del_ips)
    if errors:
        raise RuntimeError(f"Failed to delete {len(errors)} instance(s): {'; '.join(errors)}")

    waited_for_ops = bool(op_outcomes) and not pending_deletions
    if deregister_github_runners and gh_cleanup is not None:
        sweep_names = cleanup_names + [p["name"] for p in pending_deletions]
        if sweep_names:
            post_cleanup = _deregister_github_runners_for_vms(
                vm_names=sweep_names,
                github_org=eff_gh_org,
                github_host=gh_host_arg,
                drain_timeout_seconds=15 if use_rest else 0,
                force_deregister_busy=force_deregister_busy,
                dry_run=False,
                exclude_vm_names=other_live_vms | preserved_set,
                allow_multi_target_delete=not pending_deletions,
            )
            _merge_gh_cleanup(gh_cleanup, post_cleanup, preserved_busy_vms=preserved_busy_vms)

    result: dict[str, Any] = {
        "status": "pending" if pending_deletions else "terminated",
        "confirm": True,
        "async": (use_rest and not waited_for_ops) or bool(pending_deletions),
        "project": proj,
        "deleted": deleted,
        "already_gone": already_gone,
        "budget": summarize_budget(ledger),
    }
    if pending_deletions:
        result["pending_deletions"] = pending_deletions
    if gh_cleanup is not None:
        result["skipped_busy_vms"] = preserved_busy_vms
        result["github_runner_cleanup"] = gh_cleanup
    return result


def evaluate_queue_scaling(
    *,
    queued_jobs: int = 0,
    active_tokens: int = 0,
    idle_minutes: int = 0,
    arch: str = "arm64",
    min_hosts: int = 0,
    max_hosts: int = 8,
    scale_up_threshold: int = 1,
    scale_down_idle_minutes: int = 30,
    machine_type: str | None = None,
    region: str = "us-central1",
    instance_requirements: dict[str, Any] | None = None,
    github_runner: dict[str, Any] | None = None,
    sccache_nvme: bool = False,
    sccache_dir: str = "/mnt/sccache",
    sccache_nvme_size_gb: int = 100,
    build_farm_config: dict[str, Any] | None = None,
    provision_script: str | None = None,
    provision_script_path: str | None = None,
    ssh_aliases: list[str] | None = None,
    floor: bool = False,
    registry_path: str | None = None,
    project: str | None = None,
    confirm: bool = False,
    demo_mode: bool = False,
) -> dict[str, Any]:
    """Evaluate queue demand and idle state to recommend or execute scale-up/scale-down without evicting pinned, floor, or busy hosts."""
    reg = read_host_registry(registry_path)
    hosts = [h for h in reg.get("hosts", []) if isinstance(h, dict)]
    if not hosts and not demo_mode and shutil.which("gcloud"):
        try:
            reg = sync_host_registry(project=project, registry_path=registry_path)
            hosts = list(reg.get("hosts", []))
        except Exception:
            pass

    eff_nvme = bool(sccache_nvme or (isinstance(build_farm_config, dict) and build_farm_config.get("sccache_nvme")))
    eff_arch = resolve_instance_requirements(instance_requirements)["arch"] if instance_requirements else arch
    matching = [h for h in hosts if eff_arch == "all" or h.get("arch") == eff_arch]
    current_count = len(matching)
    default_shape = ("c4a-standard-8-lssd" if eff_arch == "arm64" else "c4d-standard-8-lssd") if eff_nvme else ("n4a-standard-8" if eff_arch == "arm64" else "c4d-highcpu-8")
    chosen_shape = machine_type or (None if instance_requirements else default_shape)

    decision = "hold"
    target_delta = 0
    reason = "Capacity matches current queue demand."
    action_preview: dict[str, Any] | None = None

    if queued_jobs >= scale_up_threshold and current_count < max_hosts:
        decision = "scale_up"
        target_delta = 1
        reason = f"{queued_jobs} queued job(s) >= threshold {scale_up_threshold} and {current_count} < max_hosts {max_hosts}."
        stamp = datetime.now(timezone.utc).strftime("%H%M%S")
        new_name = f"spot-{eff_arch if eff_arch != 'all' else 'runner'}-{stamp}"
        action_preview = launch_gcp_spot_instance(
            name=new_name,
            machine_type=chosen_shape,
            region=region,
            max_runtime_minutes=0,
            idle_shutdown_minutes=0 if floor else scale_down_idle_minutes,
            floor=floor,
            pinned=floor,
            build_farm_config=build_farm_config,
            provision_script=provision_script,
            provision_script_path=provision_script_path,
            ssh_aliases=ssh_aliases,
            sccache_nvme=eff_nvme,
            sccache_dir=sccache_dir,
            sccache_nvme_size_gb=sccache_nvme_size_gb,
            instance_requirements=instance_requirements,
            github_runner=github_runner,
            project=project,
            confirm=(confirm and not demo_mode),
        )
    elif current_count < min_hosts:
        decision = "scale_up"
        target_delta = min_hosts - current_count
        reason = f"Current {arch} count ({current_count}) is below min_hosts ({min_hosts})."
    elif queued_jobs == 0 and active_tokens == 0 and idle_minutes >= scale_down_idle_minutes and current_count > min_hosts:
        candidates = [h for h in matching if not h.get("pinned") and not h.get("floor")]
        if candidates:
            victim = candidates[-1]
            decision = "scale_down"
            target_delta = -1
            reason = f"Queue empty, 0 active tokens, and idle {idle_minutes}m >= {scale_down_idle_minutes}m; targeting unpinned non-floor {victim['name']}."
            if confirm and not demo_mode:
                gh_org, gh_host = _extract_github_target_from_runner_cfg(github_runner)
                can_deregister_gh = bool(gh_org and shutil.which("gh"))
                action_preview = terminate_gcp_spot_instances(
                    names=[victim["name"]],
                    zone=victim.get("zone"),
                    allow_prefixes=["spot-"],
                    project=project,
                    deregister_github_runners=can_deregister_gh,
                    github_org=gh_org if can_deregister_gh else None,
                    github_host=gh_host if can_deregister_gh else None,
                    drain_timeout_seconds=min(300, max(0, int(scale_down_idle_minutes)) * 60) if can_deregister_gh else 0,
                    confirm=True,
                )
            else:
                action_preview = {"status": "dry_run", "target": victim["name"], "zone": victim.get("zone")}
        else:
            reason = "Idle threshold met, but all matching hosts are pinned or floor hosts."
    elif active_tokens > 0:
        reason = f"Holding capacity: {active_tokens} active scheduler token(s) held."

    return {
        "decision": decision,
        "reason": reason,
        "arch": arch,
        "current_hosts": current_count,
        "target_delta": target_delta,
        "queued_jobs": queued_jobs,
        "active_tokens": active_tokens,
        "idle_minutes": idle_minutes,
        "action_preview": action_preview,
    }


def launch_farm_pair(
    *,
    arm_config: dict[str, Any] | None = None,
    x86_config: dict[str, Any] | None = None,
    region: str = "us-central1",
    build_farm_config: dict[str, Any] | None = None,
    provision_script: str | None = None,
    provision_script_path: str | None = None,
    package_bundles: list[str] | None = None,
    package_preset: str | None = None,
    install_ops_agent: bool = True,
    sccache_nvme: bool = True,
    verify_ssh: bool = True,
    wait_until_ready: bool = True,
    ready_timeout_seconds: int = 420,
    max_runtime_minutes: int = 0,
    idle_shutdown_minutes: int = 30,
    floor: bool = False,
    project: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Launch (or preview) a matched ARM64 + x86_64 Spot build-farm pair concurrently."""
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    arm_in = dict(arm_config or {})
    x86_in = dict(x86_config or {})
    default_bundles = list(package_bundles) if package_bundles is not None else ([package_preset] if package_preset else ["rust-farm"])

    def _build_kwargs(cfg: dict[str, Any], default_name: str, default_shape: str) -> dict[str, Any]:
        bundles = cfg.get("package_bundles")
        if bundles is None and cfg.get("package_preset"):
            bundles = [str(cfg["package_preset"])]
        if bundles is None:
            bundles = default_bundles
        merged: dict[str, Any] = {
            "name": str(cfg.get("name") or default_name),
            "machine_type": cfg.get("machine_type") or default_shape,
            "region": str(cfg.get("region") or region),
            "zone": cfg.get("zone"),
            "os_preset": str(cfg.get("os_preset") or "ubuntu-2404-lts"),
            "disk_gb": int(cfg.get("disk_gb", 60)),
            "max_runtime_minutes": int(cfg.get("max_runtime_minutes", max_runtime_minutes)),
            "idle_shutdown_minutes": int(cfg.get("idle_shutdown_minutes", 0 if cfg.get("floor", floor) else idle_shutdown_minutes)),
            "floor": bool(cfg.get("floor", floor)),
            "pinned": bool(cfg.get("pinned", cfg.get("floor", floor))),
            "package_bundles": bundles,
            "install_ops_agent": bool(cfg.get("install_ops_agent", install_ops_agent)),
            "sccache_nvme": bool(cfg.get("sccache_nvme", sccache_nvme)),
            "build_farm_config": cfg.get("build_farm_config") or build_farm_config,
            "provision_script": cfg.get("provision_script", provision_script),
            "provision_script_path": cfg.get("provision_script_path", provision_script_path),
            "ssh_aliases": cfg.get("ssh_aliases"),
            "verify_ssh": bool(cfg.get("verify_ssh", verify_ssh)),
            "wait_until_ready": bool(cfg.get("wait_until_ready", wait_until_ready)),
            "ready_timeout_seconds": int(cfg.get("ready_timeout_seconds", ready_timeout_seconds)),
            "project": project,
            "confirm": confirm,
        }
        if cfg.get("disk_type") or cfg.get("boot_disk_type"):
            merged["disk_type"] = cfg.get("disk_type") or cfg.get("boot_disk_type")
        for passthrough in (
            "startup_script",
            "startup_script_path",
            "shutdown_script",
            "shutdown_script_path",
            "packages",
            "sshd_config",
            "github_runner",
            "instance_requirements",
            "service_account",
            "scopes",
            "extra_ssh_keys",
            "ssh_alias_prefix",
            "sccache_dir",
            "sccache_nvme_size_gb",
            "network_tier",
            "access_mode",
            "idle_guard_paths",
            "idle_guard_command",
            "extra_labels",
            "custom_metadata",
            "check_quota",
        ):
            if passthrough in cfg and cfg[passthrough] is not None:
                merged[passthrough] = cfg[passthrough]
        return merged

    arm_kwargs = _build_kwargs(arm_in, f"spot-arm-{stamp}", "c4a-standard-32-lssd" if sccache_nvme else "c4a-standard-32")
    x86_kwargs = _build_kwargs(x86_in, f"spot-x86-{stamp}", "c4d-standard-32-lssd" if sccache_nvme else "c4d-standard-32")

    def _run_one(label: str, kwargs: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str | None]:
        try:
            return label, launch_gcp_spot_instance(**kwargs), None
        except Exception as exc:
            return label, None, str(exc)

    results: dict[str, dict[str, Any] | None] = {"arm64": None, "x86_64": None}
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for label, payload, err in pool.map(lambda item: _run_one(item[0], item[1]), [("arm64", arm_kwargs), ("x86_64", x86_kwargs)]):
            results[label] = payload
            if err:
                errors[label] = err

    if errors and not any(results.values()):
        raise RuntimeError(f"Failed to launch farm pair: {errors}")

    est_hourly = sum(
        float(((r or {}).get("instance") or {}).get("hourly_usd") or 0.0)
        for r in results.values()
        if isinstance(r, dict)
    )
    return {
        "status": ("launched" if confirm else "preview") if not errors else "partial",
        "confirm": confirm,
        "region": region,
        "estimated_combined_hourly_usd": round(est_hourly, 4),
        "arm64": results["arm64"],
        "x86_64": results["x86_64"],
        "errors": errors or None,
    }


def sweep_orphan_disks(
    *,
    project: str | None = None,
    zone: str | None = None,
    name_prefix: str = "spot-",
    include_all_unattached: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """List (confirm=False) or delete (confirm=True) unattached GCE disks."""
    proj = resolve_gcp_project(project)
    cmd = ["gcloud", "compute", "disks", "list", f"--project={proj}", "--filter=-users:*", "--format=json"]
    if zone:
        cmd.append(f"--zones={zone}")
    res = _run_cmd(cmd, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"gcloud disks list failed: {res.stderr.strip()}")
    raw = json.loads(res.stdout or "[]")

    candidates: list[dict[str, Any]] = []
    for disk in raw:
        dname = str(disk.get("name") or "")
        dzone = str(disk.get("zone") or "").rsplit("/", 1)[-1]
        labels = disk.get("labels") or {}
        managed = labels.get(MANAGED_LABEL_KEY) == MANAGED_LABEL_VAL
        prefix_match = bool(name_prefix and dname.startswith(name_prefix))
        if include_all_unattached or managed or prefix_match:
            candidates.append(
                {
                    "name": dname,
                    "zone": dzone,
                    "size_gb": int(disk.get("sizeGb") or 0),
                    "type": str(disk.get("type") or "").rsplit("/", 1)[-1],
                    "managed_by_plugin": managed,
                }
            )

    if not confirm:
        return {
            "status": "dry_run",
            "confirm": False,
            "project": proj,
            "count": len(candidates),
            "orphan_disks": candidates,
        }

    deleted: list[dict[str, Any]] = []
    for d in candidates:
        del_res = _run_cmd(
            [
                "gcloud",
                "compute",
                "disks",
                "delete",
                d["name"],
                f"--zone={d['zone']}",
                f"--project={proj}",
                "--quiet",
            ],
            timeout=60,
        )
        if del_res.returncode != 0:
            raise RuntimeError(f"Failed to delete disk '{d['name']}': {del_res.stderr.strip()}")
        deleted.append(d)

    return {
        "status": "swept",
        "confirm": True,
        "project": proj,
        "count": len(deleted),
        "deleted_disks": deleted,
    }


def _parse_iso_ts(raw: str) -> float:
    if not raw:
        return 0.0
    try:
        cleaned = raw.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).timestamp()
    except ValueError:
        return 0.0


def _pt_num(pt: dict[str, Any]) -> float | None:
    val = pt.get("value") or {}
    if "doubleValue" in val:
        return float(val["doubleValue"])
    if "int64Value" in val:
        return float(val["int64Value"])
    return None


OPS_AGENT_METRICS = [
    "agent.googleapis.com/cpu/utilization",
    "agent.googleapis.com/cpu/load_1m",
    "agent.googleapis.com/memory/percent_used",
    "agent.googleapis.com/memory/bytes_used",
    "agent.googleapis.com/swap/percent_used",
    "agent.googleapis.com/swap/bytes_used",
    "agent.googleapis.com/disk/percent_used",
    "agent.googleapis.com/disk/bytes_used",
    "agent.googleapis.com/disk/read_bytes_count",
    "agent.googleapis.com/disk/write_bytes_count",
    "agent.googleapis.com/disk/operation_count",
    "agent.googleapis.com/interface/traffic",
]

HYPERVISOR_METRICS = [
    "compute.googleapis.com/instance/cpu/utilization",
    "compute.googleapis.com/instance/disk/read_bytes_count",
    "compute.googleapis.com/instance/disk/write_bytes_count",
    "compute.googleapis.com/instance/disk/read_ops_count",
    "compute.googleapis.com/instance/disk/write_ops_count",
    "compute.googleapis.com/instance/network/received_bytes_count",
    "compute.googleapis.com/instance/network/sent_bytes_count",
]

MONITORING_METRICS = OPS_AGENT_METRICS + HYPERVISOR_METRICS


def _filter_meaningful_filesystems(filesystems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop loop/tmpfs devices and tiny <1 GB EFI/boot partitions when >=1 GB filesystems exist."""
    large = [fs for fs in filesystems if float(fs.get("total_gb") or 0.0) >= 1.0]
    return large if large else filesystems


def _latest_pt_num(pts: list[dict[str, Any]]) -> float | None:
    """Return the numeric value of the point with the latest interval.endTime."""
    if not pts:
        return None
    latest = max(pts, key=lambda p: _parse_iso_ts(str((p.get("interval") or {}).get("endTime", ""))))
    return _pt_num(latest)


def _is_partition_with_parent(dev: str, present_devs: set[str]) -> bool:
    """Return True if dev is a disk partition (e.g. nvme0n1p1, sda1) whose parent whole disk is also present."""
    base = dev.rsplit("/", 1)[-1]
    if not base:
        return False
    m = re.match(r"^(nvme\d+n\d+|mmcblk\d+)p\d+$", base)
    if not m:
        m = re.match(r"^([a-z]+)\d+$", base)
    if not m:
        return False
    parent = m.group(1)
    return parent in present_devs or f"/dev/{parent}" in present_devs


_SNAPSHOT_ONLY_METRICS = {
    "agent.googleapis.com/memory/bytes_used",
    "agent.googleapis.com/swap/percent_used",
    "agent.googleapis.com/swap/bytes_used",
    "agent.googleapis.com/disk/percent_used",
    "agent.googleapis.com/disk/bytes_used",
}

_OPS_RATE_METRICS = {
    "agent.googleapis.com/disk/read_bytes_count",
    "agent.googleapis.com/disk/write_bytes_count",
    "agent.googleapis.com/disk/operation_count",
    "agent.googleapis.com/interface/traffic",
}

_OPS_GAUGE_METRICS = {
    "agent.googleapis.com/cpu/utilization",
    "agent.googleapis.com/cpu/load_1m",
    "agent.googleapis.com/memory/percent_used",
}

_HYPERVISOR_RATE_METRICS = {
    "compute.googleapis.com/instance/disk/read_bytes_count",
    "compute.googleapis.com/instance/disk/write_bytes_count",
    "compute.googleapis.com/instance/disk/read_ops_count",
    "compute.googleapis.com/instance/disk/write_ops_count",
    "compute.googleapis.com/instance/network/received_bytes_count",
    "compute.googleapis.com/instance/network/sent_bytes_count",
}


def _monitoring_query_options(
    metric_type: str,
    win: int,
    start_iso: str,
    snap_start_iso: str,
) -> dict[str, Any]:
    """Return optimized time window, server-side loop filter, and alignment options per metric."""
    opts: dict[str, Any] = {
        "start_iso": snap_start_iso if metric_type in _SNAPSHOT_ONLY_METRICS else start_iso,
        "extra_filter": None,
        "alignment_period": None,
        "per_series_aligner": None,
    }
    if metric_type in {"agent.googleapis.com/disk/percent_used", "agent.googleapis.com/disk/bytes_used"}:
        opts["extra_filter"] = 'NOT metric.labels.device = starts_with("/dev/loop")'
    elif metric_type in {
        "agent.googleapis.com/disk/read_bytes_count",
        "agent.googleapis.com/disk/write_bytes_count",
        "agent.googleapis.com/disk/operation_count",
    }:
        opts["extra_filter"] = 'NOT metric.labels.device = starts_with("loop")'

    if metric_type in _OPS_RATE_METRICS:
        opts["alignment_period"] = "120s"
        opts["per_series_aligner"] = "ALIGN_RATE"
    elif metric_type in _HYPERVISOR_RATE_METRICS:
        opts["alignment_period"] = "60s"
        opts["per_series_aligner"] = "ALIGN_RATE"
    elif metric_type in _OPS_GAUGE_METRICS and win > 60:
        opts["alignment_period"] = "120s"
        opts["per_series_aligner"] = "ALIGN_MEAN"
    return opts


def _fetch_monitoring_series(
    proj: str,
    token: str | None,
    metric_type: str,
    start_iso: str,
    end_iso: str,
    instance_id: str | None = None,
    *,
    extra_filter: str | None = None,
    alignment_period: str | None = None,
    per_series_aligner: str | None = None,
    page_size: int = 10000,
    max_pages: int = 50,
) -> list[dict[str, Any]]:
    flt = (
        f'metric.type="{metric_type}" AND resource.labels.instance_id="{instance_id}"'
        if instance_id
        else f'metric.type="{metric_type}" AND resource.type="gce_instance"'
    )
    if extra_filter:
        flt = f"{flt} AND {extra_filter}"

    all_series: list[dict[str, Any]] = []
    page_token: str | None = None
    for _ in range(max(1, int(max_pages))):
        q: dict[str, Any] = {
            "filter": flt,
            "interval.startTime": start_iso,
            "interval.endTime": end_iso,
            "pageSize": int(page_size),
        }
        if alignment_period:
            q["aggregation.alignmentPeriod"] = alignment_period
        if per_series_aligner:
            q["aggregation.perSeriesAligner"] = per_series_aligner
        if page_token:
            q["pageToken"] = page_token
        params = urllib.parse.urlencode(q)
        path = f"/v3/projects/{urllib.parse.quote(proj)}/timeSeries?{params}"
        body = _https_json_request("monitoring.googleapis.com", path, token=token, timeout=15)
        all_series.extend(body.get("timeSeries") or [])
        page_token = str(body.get("nextPageToken") or "").strip() or None
        if not page_token:
            break
    return all_series


def _build_instance_metrics(raw: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    # 1. CPU time series (prefer 10s Ops Agent cpu/utilization; fallback to 60s hypervisor)
    agent_cpu_series = raw.get("agent.googleapis.com/cpu/utilization", [])
    cpu_by_ts: dict[str, float] = {}
    cpu_states_by_ts: dict[str, dict[str, float]] = {}
    if agent_cpu_series:
        for ts in agent_cpu_series:
            cpu_state = str(ts.get("metric", {}).get("labels", {}).get("cpu_state", "")).lower()
            for pt in ts.get("points", []):
                v = _pt_num(pt)
                et = str(pt.get("interval", {}).get("endTime", ""))
                if v is not None and et:
                    # Ops Agent cpu/utilization is 0..100 percent
                    pct_val = v * 100.0 if 0.0 <= v <= 1.0 and cpu_state == "" else v
                    bucket = cpu_states_by_ts.setdefault(et, {})
                    bucket[cpu_state] = bucket.get(cpu_state, 0.0) + pct_val
        for et, smap in cpu_states_by_ts.items():
            if "idle" in smap:
                cpu_pct = max(0.0, min(100.0, 100.0 - smap["idle"]))
            else:
                non_idle = sum(val for st, val in smap.items() if st != "idle")
                cpu_pct = max(0.0, min(100.0, non_idle))
            cpu_by_ts[et] = round(cpu_pct, 2)
    else:
        for ts in raw.get("compute.googleapis.com/instance/cpu/utilization", []):
            for pt in ts.get("points", []):
                v = _pt_num(pt)
                et = str(pt.get("interval", {}).get("endTime", ""))
                if v is not None and et:
                    cpu_by_ts[et] = round(v * 100.0, 2)
    cpu_series = [{"end_time": k, "cpu_pct": cpu_by_ts[k]} for k in sorted(cpu_by_ts)]

    latest_cpu_states: dict[str, float] = {}
    if cpu_states_by_ts:
        recent_ts = sorted(cpu_states_by_ts)[-3:]
        complete_recent = [t for t in recent_ts if "idle" in cpu_states_by_ts[t]]
        candidates = complete_recent or recent_ts
        best_ts = max(candidates, key=lambda t: (len(cpu_states_by_ts[t]), _parse_iso_ts(t)))
        latest_cpu_states = cpu_states_by_ts[best_ts]
    cpu_breakdown = {
        "user_pct": round(float(latest_cpu_states.get("user", 0.0)), 2),
        "nice_pct": round(float(latest_cpu_states.get("nice", 0.0)), 2),
        "system_pct": round(float(latest_cpu_states.get("system", 0.0)), 2),
        "iowait_pct": round(float(latest_cpu_states.get("wait", latest_cpu_states.get("iowait", 0.0))), 2),
        "other_pct": round(sum(float(latest_cpu_states.get(k, 0.0)) for k in ("interrupt", "softirq", "steal")), 2),
        "idle_pct": round(float(latest_cpu_states.get("idle", max(0.0, 100.0 - (cpu_series[-1]["cpu_pct"] if cpu_series else 0.0)))), 2),
    }

    # 1b. Load Average (1m) from Ops Agent
    load_by_ts: dict[str, float] = {}
    for ts in raw.get("agent.googleapis.com/cpu/load_1m", []):
        for pt in ts.get("points", []):
            v = _pt_num(pt)
            et = str(pt.get("interval", {}).get("endTime", ""))
            if v is not None and et:
                load_by_ts[et] = round(v, 3)
    load_series = [{"end_time": k, "load_1m": load_by_ts[k]} for k in sorted(load_by_ts)]
    current_load_1m = load_series[-1]["load_1m"] if load_series else None

    # 2. Memory time series (state=used) + current breakdown
    mem_by_ts: dict[str, float] = {}
    mem_pct_latest: dict[str, float] = {}
    for ts in raw.get("agent.googleapis.com/memory/percent_used", []):
        state = str(ts.get("metric", {}).get("labels", {}).get("state", ""))
        pts = ts.get("points", [])
        v_latest = _latest_pt_num(pts)
        if v_latest is not None and state:
            mem_pct_latest[state] = v_latest
        if state == "used":
            for pt in pts:
                v = _pt_num(pt)
                et = str(pt.get("interval", {}).get("endTime", ""))
                if v is not None and et:
                    mem_by_ts[et] = round(v, 2)
    memory_series = [{"end_time": k, "used_pct": mem_by_ts[k]} for k in sorted(mem_by_ts)]

    mem_bytes_latest: dict[str, float] = {}
    for ts in raw.get("agent.googleapis.com/memory/bytes_used", []):
        state = str(ts.get("metric", {}).get("labels", {}).get("state", ""))
        pts = ts.get("points", [])
        if pts and state:
            v_latest = _latest_pt_num(pts)
            if v_latest is not None:
                mem_bytes_latest[state] = v_latest
    total_mem_bytes = sum(mem_bytes_latest.values())
    used_mem_bytes = mem_bytes_latest.get("used", 0.0)
    cached_mem_bytes = mem_bytes_latest.get("cached", 0.0) + mem_bytes_latest.get("buffered", 0.0)
    used_mem_pct = mem_pct_latest.get("used")
    if used_mem_pct is None and total_mem_bytes > 0:
        used_mem_pct = (used_mem_bytes / total_mem_bytes) * 100.0
    current_memory = {
        "used_pct": round(float(used_mem_pct or 0.0), 2),
        "used_gib": round(used_mem_bytes / (1024**3), 2),
        "cached_gib": round(cached_mem_bytes / (1024**3), 2),
        "total_gib": round(total_mem_bytes / (1024**3), 2),
    }

    # 3. Swap current breakdown (if any)
    swap_pct_latest: dict[str, float] = {}
    for ts in raw.get("agent.googleapis.com/swap/percent_used", []):
        state = str(ts.get("metric", {}).get("labels", {}).get("state", ""))
        pts = ts.get("points", [])
        if pts and state:
            v_latest = _latest_pt_num(pts)
            if v_latest is not None:
                swap_pct_latest[state] = v_latest
    swap_bytes_latest: dict[str, float] = {}
    for ts in raw.get("agent.googleapis.com/swap/bytes_used", []):
        state = str(ts.get("metric", {}).get("labels", {}).get("state", ""))
        pts = ts.get("points", [])
        if pts and state:
            v_latest = _latest_pt_num(pts)
            if v_latest is not None:
                swap_bytes_latest[state] = v_latest
    total_swap_bytes = sum(swap_bytes_latest.values())
    used_swap_bytes = swap_bytes_latest.get("used", 0.0)
    swap_enabled = total_swap_bytes > 0 or bool(swap_pct_latest)
    used_swap_pct = swap_pct_latest.get("used")
    if used_swap_pct is None and total_swap_bytes > 0:
        used_swap_pct = (used_swap_bytes / total_swap_bytes) * 100.0
    current_swap = {
        "enabled": swap_enabled,
        "used_pct": round(float(used_swap_pct or 0.0), 2),
        "used_gib": round(used_swap_bytes / (1024**3), 2),
        "total_gib": round(total_swap_bytes / (1024**3), 2),
    }

    # 4. Filesystem usage (skip loop*, tmpfs, devtmpfs, squashfs, overlay, tiny <1GB EFI partitions)
    fs_pct: dict[str, dict[str, float]] = {}
    for ts in raw.get("agent.googleapis.com/disk/percent_used", []):
        lbls = ts.get("metric", {}).get("labels", {})
        dev = str(lbls.get("device", ""))
        state = str(lbls.get("state", ""))
        if not dev or any(x in dev for x in ("loop", "tmpfs", "devtmpfs", "squashfs", "overlay")):
            continue
        pts = ts.get("points", [])
        if pts and state:
            v_latest = _latest_pt_num(pts)
            if v_latest is not None:
                fs_pct.setdefault(dev, {})[state] = v_latest
    fs_bytes: dict[str, dict[str, float]] = {}
    for ts in raw.get("agent.googleapis.com/disk/bytes_used", []):
        lbls = ts.get("metric", {}).get("labels", {})
        dev = str(lbls.get("device", ""))
        state = str(lbls.get("state", ""))
        if not dev or any(x in dev for x in ("loop", "tmpfs", "devtmpfs", "squashfs", "overlay")):
            continue
        pts = ts.get("points", [])
        if pts and state:
            v_latest = _latest_pt_num(pts)
            if v_latest is not None:
                fs_bytes.setdefault(dev, {})[state] = v_latest
    filesystems: list[dict[str, Any]] = []
    for dev in sorted(set(fs_pct) | set(fs_bytes)):
        bmap = fs_bytes.get(dev, {})
        pmap = fs_pct.get(dev, {})
        total_b = sum(bmap.values())
        used_b = bmap.get("used", 0.0)
        upct = pmap.get("used")
        if upct is None and total_b > 0:
            upct = (used_b / total_b) * 100.0
        filesystems.append(
            {
                "device": dev,
                "used_pct": round(float(upct or 0.0), 2),
                "used_gb": round(used_b / (1024**3), 2),
                "total_gb": round(total_b / (1024**3), 2),
            }
        )
    filesystems = _filter_meaningful_filesystems(filesystems)

    # 5. Disk I/O (MB/s), IOPS (ops/s), and Network I/O (MB/s) — prefer 10s Ops Agent metrics
    def _rate_by_ts(
        metric_key: str,
        scale: float,
        *,
        default_dt_s: float = 60.0,
        skip_loop: bool = False,
        skip_lo_iface: bool = False,
        dedupe_partitions: bool = False,
        direction_filter: str | set[str] | None = None,
    ) -> dict[str, float]:
        series_list = raw.get(metric_key, [])
        present_devs = {
            str((ts.get("metric") or {}).get("labels", {}).get("device", ""))
            for ts in series_list
        }
        allowed_dirs = (
            {direction_filter} if isinstance(direction_filter, str) else set(direction_filter)
        ) if direction_filter is not None else None

        agg: dict[str, float] = {}
        for ts in series_list:
            lbls = ts.get("metric", {}).get("labels", {})
            dev = str(lbls.get("device", ""))
            if skip_loop and "loop" in dev:
                continue
            if skip_lo_iface and dev == "lo":
                continue
            if dedupe_partitions and dev and _is_partition_with_parent(dev, present_devs):
                continue
            if allowed_dirs is not None:
                if str(lbls.get("direction", "")).lower() not in allowed_dirs:
                    continue

            metric_kind = str(ts.get("metricKind") or "").upper()
            pts = ts.get("points", [])
            if metric_kind == "GAUGE":
                for pt in pts:
                    v = _pt_num(pt)
                    et = str((pt.get("interval") or {}).get("endTime", ""))
                    if v is not None and et:
                        agg[et] = agg.get(et, 0.0) + max(0.0, v) / scale
            elif metric_kind == "CUMULATIVE":
                sorted_pts = sorted(
                    pts,
                    key=lambda p: _parse_iso_ts(str((p.get("interval") or {}).get("endTime", ""))),
                )
                prev_v: float | None = None
                prev_t: float = 0.0
                for pt in sorted_pts:
                    v = _pt_num(pt)
                    et = str((pt.get("interval") or {}).get("endTime", ""))
                    cur_t = _parse_iso_ts(et)
                    if v is None or not et or cur_t <= 0.0:
                        continue
                    if prev_v is not None and cur_t > prev_t:
                        dt_s = cur_t - prev_t
                        rate = ((v - prev_v) / dt_s) / scale if v >= prev_v else 0.0
                        agg[et] = agg.get(et, 0.0) + rate
                    prev_v = v
                    prev_t = cur_t
            else:
                for pt in pts:
                    v = _pt_num(pt)
                    iv = pt.get("interval") or {}
                    et = str(iv.get("endTime", ""))
                    st = str(iv.get("startTime", ""))
                    if v is None or not et:
                        continue
                    dt_s = max(1.0, _parse_iso_ts(et) - _parse_iso_ts(st)) if st else default_dt_s
                    agg[et] = agg.get(et, 0.0) + (v / dt_s) / scale
        return agg

    agent_rb = _rate_by_ts("agent.googleapis.com/disk/read_bytes_count", 1024.0 * 1024.0, default_dt_s=float(DEFAULT_OPS_AGENT_INTERVAL_SECONDS), skip_loop=True, dedupe_partitions=True)
    agent_wb = _rate_by_ts("agent.googleapis.com/disk/write_bytes_count", 1024.0 * 1024.0, default_dt_s=float(DEFAULT_OPS_AGENT_INTERVAL_SECONDS), skip_loop=True, dedupe_partitions=True)
    if agent_rb or agent_wb:
        rb_ts, wb_ts = agent_rb, agent_wb
    else:
        rb_ts = _rate_by_ts("compute.googleapis.com/instance/disk/read_bytes_count", 1024.0 * 1024.0)
        wb_ts = _rate_by_ts("compute.googleapis.com/instance/disk/write_bytes_count", 1024.0 * 1024.0)
    io_keys = sorted(set(rb_ts) | set(wb_ts))
    disk_io_series = [
        {
            "end_time": k,
            "read_mb_s": round(rb_ts.get(k, 0.0), 3),
            "write_mb_s": round(wb_ts.get(k, 0.0), 3),
            "total_mb_s": round(rb_ts.get(k, 0.0) + wb_ts.get(k, 0.0), 3),
        }
        for k in io_keys
    ]

    agent_ro = _rate_by_ts("agent.googleapis.com/disk/operation_count", 1.0, default_dt_s=float(DEFAULT_OPS_AGENT_INTERVAL_SECONDS), skip_loop=True, dedupe_partitions=True, direction_filter="read")
    agent_wo = _rate_by_ts("agent.googleapis.com/disk/operation_count", 1.0, default_dt_s=float(DEFAULT_OPS_AGENT_INTERVAL_SECONDS), skip_loop=True, dedupe_partitions=True, direction_filter="write")
    if agent_ro or agent_wo:
        ro_ts, wo_ts = agent_ro, agent_wo
    else:
        ro_ts = _rate_by_ts("compute.googleapis.com/instance/disk/read_ops_count", 1.0)
        wo_ts = _rate_by_ts("compute.googleapis.com/instance/disk/write_ops_count", 1.0)
    iops_keys = sorted(set(ro_ts) | set(wo_ts))
    disk_iops_series = [
        {
            "end_time": k,
            "read_iops": round(ro_ts.get(k, 0.0), 2),
            "write_iops": round(wo_ts.get(k, 0.0), 2),
            "total_iops": round(ro_ts.get(k, 0.0) + wo_ts.get(k, 0.0), 2),
        }
        for k in iops_keys
    ]

    agent_rx = _rate_by_ts("agent.googleapis.com/interface/traffic", 1024.0 * 1024.0, default_dt_s=float(DEFAULT_OPS_AGENT_INTERVAL_SECONDS), skip_lo_iface=True, direction_filter={"rx", "received"})
    agent_tx = _rate_by_ts("agent.googleapis.com/interface/traffic", 1024.0 * 1024.0, default_dt_s=float(DEFAULT_OPS_AGENT_INTERVAL_SECONDS), skip_lo_iface=True, direction_filter={"tx", "sent"})
    if agent_rx or agent_tx:
        rx_ts, tx_ts = agent_rx, agent_tx
    else:
        rx_ts = _rate_by_ts("compute.googleapis.com/instance/network/received_bytes_count", 1024.0 * 1024.0)
        tx_ts = _rate_by_ts("compute.googleapis.com/instance/network/sent_bytes_count", 1024.0 * 1024.0)
    net_keys = sorted(set(rx_ts) | set(tx_ts))
    network_series = [
        {
            "end_time": k,
            "rx_mb_s": round(rx_ts.get(k, 0.0), 3),
            "tx_mb_s": round(tx_ts.get(k, 0.0), 3),
            "total_mb_s": round(rx_ts.get(k, 0.0) + tx_ts.get(k, 0.0), 3),
        }
        for k in net_keys
    ]

    has_ops_agent = bool(
        raw.get("agent.googleapis.com/cpu/utilization")
        or raw.get("agent.googleapis.com/memory/percent_used")
        or raw.get("agent.googleapis.com/disk/percent_used")
    )

    cpu_vals = [p["cpu_pct"] for p in cpu_series]
    mem_vals = [p["used_pct"] for p in memory_series]
    io_vals = [p["total_mb_s"] for p in disk_io_series]
    iops_vals = [p["total_iops"] for p in disk_iops_series]
    net_vals = [p["total_mb_s"] for p in network_series]
    summary = {
        "cpu_cur": cpu_vals[-1] if cpu_vals else None,
        "cpu_avg": round(sum(cpu_vals) / len(cpu_vals), 2) if cpu_vals else None,
        "cpu_peak": max(cpu_vals) if cpu_vals else None,
        "mem_cur": mem_vals[-1] if mem_vals else (current_memory["used_pct"] if current_memory["total_gib"] > 0 else None),
        "mem_peak": max(mem_vals) if mem_vals else None,
        "disk_io_cur": io_vals[-1] if io_vals else None,
        "disk_io_peak": max(io_vals) if io_vals else None,
        "iops_cur": iops_vals[-1] if iops_vals else None,
        "net_rx_cur": network_series[-1]["rx_mb_s"] if network_series else None,
        "net_tx_cur": network_series[-1]["tx_mb_s"] if network_series else None,
        "net_cur_mb_s": net_vals[-1] if net_vals else None,
        "net_peak_mb_s": max(net_vals) if net_vals else None,
        "load_1m": current_load_1m,
    }

    res_series = cpu_series if len(cpu_series) >= 2 else memory_series
    detected_res: int | None = None
    if len(res_series) >= 2:
        diffs = [
            _parse_iso_ts(res_series[i]["end_time"]) - _parse_iso_ts(res_series[i - 1]["end_time"])
            for i in range(1, min(len(res_series), 10))
        ]
        pos_diffs = sorted(d for d in diffs if d >= 5.0)
        if pos_diffs:
            detected_res = max(10, min(300, int(round(pos_diffs[len(pos_diffs) // 2]))))

    return {
        "metrics_source": "ops_agent" if has_ops_agent else "hypervisor",
        "resolution_seconds": detected_res if detected_res is not None else (DEFAULT_OPS_AGENT_INTERVAL_SECONDS if has_ops_agent else 60),
        "cpu_series": cpu_series,
        "cpu_breakdown": cpu_breakdown,
        "load_series": load_series,
        "current_load_1m": current_load_1m,
        "memory_series": memory_series,
        "disk_io_series": disk_io_series,
        "disk_iops_series": disk_iops_series,
        "network_series": network_series,
        "current_memory": current_memory,
        "current_swap": current_swap,
        "filesystems": filesystems,
        "summary": summary,
    }


def _missing_hypervisor_metrics(vm_raw_list: list[dict[str, list[dict[str, Any]]]]) -> list[str]:
    """Determine which hypervisor fallback metrics are needed to fill missing Ops Agent series."""
    needed: list[str] = []
    if any(not vm.get("agent.googleapis.com/cpu/utilization") for vm in vm_raw_list):
        needed.append("compute.googleapis.com/instance/cpu/utilization")
    if any(
        not vm.get("agent.googleapis.com/disk/read_bytes_count")
        and not vm.get("agent.googleapis.com/disk/write_bytes_count")
        for vm in vm_raw_list
    ):
        needed.extend([
            "compute.googleapis.com/instance/disk/read_bytes_count",
            "compute.googleapis.com/instance/disk/write_bytes_count",
        ])
    if any(not vm.get("agent.googleapis.com/disk/operation_count") for vm in vm_raw_list):
        needed.extend([
            "compute.googleapis.com/instance/disk/read_ops_count",
            "compute.googleapis.com/instance/disk/write_ops_count",
        ])
    if any(not vm.get("agent.googleapis.com/interface/traffic") for vm in vm_raw_list):
        needed.extend([
            "compute.googleapis.com/instance/network/received_bytes_count",
            "compute.googleapis.com/instance/network/sent_bytes_count",
        ])
    return needed


def _query_monitoring_metrics(proj: str, token: str, instance_id: str, window_minutes: int = 30) -> dict[str, Any]:
    win = max(5, min(360, int(window_minutes)))
    end_dt = _utc_now()
    start_iso = datetime.fromtimestamp(end_dt.timestamp() - win * 60, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    snap_start_iso = datetime.fromtimestamp(end_dt.timestamp() - min(win, 5) * 60, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    raw: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {}
        for m in OPS_AGENT_METRICS:
            opts = _monitoring_query_options(m, win, start_iso, snap_start_iso)
            futs[m] = pool.submit(
                _fetch_monitoring_series,
                proj,
                token,
                m,
                opts["start_iso"],
                end_iso,
                instance_id,
                extra_filter=opts["extra_filter"],
                alignment_period=opts["alignment_period"],
                per_series_aligner=opts["per_series_aligner"],
            )
        for m, fut in futs.items():
            try:
                raw[m] = fut.result()
            except Exception as exc:
                raw[m] = []
                msg = f"{m}: {exc}"
                if msg not in errors:
                    errors.append(msg)

        needed_hyp = _missing_hypervisor_metrics([raw])
        if needed_hyp:
            hfuts = {}
            for m in needed_hyp:
                opts = _monitoring_query_options(m, win, start_iso, snap_start_iso)
                hfuts[m] = pool.submit(
                    _fetch_monitoring_series,
                    proj,
                    token,
                    m,
                    opts["start_iso"],
                    end_iso,
                    instance_id,
                    extra_filter=opts["extra_filter"],
                    alignment_period=opts["alignment_period"],
                    per_series_aligner=opts["per_series_aligner"],
                )
            for m, fut in hfuts.items():
                try:
                    raw[m] = fut.result()
                except Exception as exc:
                    raw[m] = []
                    msg = f"{m}: {exc}"
                    if msg not in errors:
                        errors.append(msg)

    built = _build_instance_metrics(raw)
    if errors:
        built["errors"] = errors
    return built


def query_fleet_ops_telemetry(*, project: str | None = None, window_minutes: int = 30) -> dict[str, Any]:
    """Fetch 10s Ops Agent CPU, Load, Memory, Swap, Disk Filesystem, Disk I/O, IOPS, and Network metrics for all running VMs in parallel."""
    win = max(5, min(360, int(window_minutes)))
    proj = resolve_gcp_project(project)
    live = _list_gcp_instances_cached(project=proj, managed_only=False)
    running = [vm for vm in live["instances"] if vm.get("status") == "RUNNING"]

    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {
        str(vm.get("id") or ""): {} for vm in running if vm.get("id")
    }
    errors: list[str] = []
    if running:
        try:
            token = get_access_token()
        except Exception as exc:
            token = ""
            errors.append(f"OAuth token error: {exc}")
        if token:
            end_dt = _utc_now()
            start_iso = datetime.fromtimestamp(end_dt.timestamp() - win * 60, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            snap_start_iso = datetime.fromtimestamp(end_dt.timestamp() - min(win, 5) * 60, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            with ThreadPoolExecutor(max_workers=12) as pool:
                futs = {}
                for m in OPS_AGENT_METRICS:
                    opts = _monitoring_query_options(m, win, start_iso, snap_start_iso)
                    futs[m] = pool.submit(
                        _fetch_monitoring_series,
                        proj,
                        token,
                        m,
                        opts["start_iso"],
                        end_iso,
                        None,
                        extra_filter=opts["extra_filter"],
                        alignment_period=opts["alignment_period"],
                        per_series_aligner=opts["per_series_aligner"],
                    )
                for m, fut in futs.items():
                    try:
                        series_list = fut.result()
                    except Exception as exc:
                        msg = f"{m}: {exc}"
                        if msg not in errors:
                            errors.append(msg)
                        continue
                    for ts in series_list:
                        inst_id = str(ts.get("resource", {}).get("labels", {}).get("instance_id", ""))
                        if inst_id in grouped:
                            grouped[inst_id].setdefault(m, []).append(ts)

                needed_hyp = _missing_hypervisor_metrics(list(grouped.values()))
                if needed_hyp:
                    hfuts = {}
                    for m in needed_hyp:
                        opts = _monitoring_query_options(m, win, start_iso, snap_start_iso)
                        hfuts[m] = pool.submit(
                            _fetch_monitoring_series,
                            proj,
                            token,
                            m,
                            opts["start_iso"],
                            end_iso,
                            None,
                            extra_filter=opts["extra_filter"],
                            alignment_period=opts["alignment_period"],
                            per_series_aligner=opts["per_series_aligner"],
                        )
                    for m, fut in hfuts.items():
                        try:
                            series_list = fut.result()
                        except Exception as exc:
                            msg = f"{m}: {exc}"
                            if msg not in errors:
                                errors.append(msg)
                            continue
                        for ts in series_list:
                            inst_id = str(ts.get("resource", {}).get("labels", {}).get("instance_id", ""))
                            if inst_id in grouped:
                                grouped[inst_id].setdefault(m, []).append(ts)

    instances_metrics: list[dict[str, Any]] = []
    for vm in sorted(running, key=lambda v: str(v.get("name", ""))):
        inst_id = str(vm.get("id") or "")
        built = _build_instance_metrics(grouped.get(inst_id, {}))
        instances_metrics.append(
            {
                "id": inst_id,
                "name": vm["name"],
                "zone": vm["zone"],
                "machine_type": vm["machine_type"],
                "arch": vm["arch"],
                "vcpu": vm.get("vcpu"),
                "ram_gb": vm.get("ram_gb"),
                "hourly_usd": vm.get("hourly_usd"),
                "external_ip": vm.get("external_ip"),
                "provisioning_model": vm.get("provisioning_model"),
                "managed_by_plugin": vm.get("managed_by_plugin"),
                "creation_timestamp": vm.get("creation_timestamp"),
                "uptime_seconds": vm.get("uptime_seconds"),
                "window_minutes": win,
                **built,
            }
        )

    out: dict[str, Any] = {
        "mode": "fleet",
        "project": proj,
        "window_minutes": win,
        "updated_at": _utc_iso(),
        "instance_count": len(instances_metrics),
        "instances_metrics": instances_metrics,
        "errors": errors,
    }
    if errors and not any(
        vm_m.get("cpu_series") or vm_m.get("memory_series") or vm_m.get("load_series")
        for vm_m in instances_metrics
    ):
        out["error"] = errors[0]
    return out


def query_gcp_ops_telemetry(
    *,
    instance_name: str,
    zone: str | None = None,
    limit: int = 20,
    window_minutes: int = 30,
    project: str | None = None,
) -> dict[str, Any]:
    """Fetch Cloud Logging entries, Monitoring CPU/Load/Memory/Swap/Disk/IOPS/Network metrics, and serial bootstrap tail in parallel."""
    win = max(5, min(360, int(window_minutes)))
    proj = resolve_gcp_project(project)
    resolved_zone = zone
    instance_id = ""
    live = _list_gcp_instances_cached(project=proj, managed_only=False)
    for vm in live["instances"]:
        if vm["name"] == instance_name:
            resolved_zone = resolved_zone or vm["zone"]
            instance_id = str(vm.get("id") or "")
            break
    if not instance_id and resolved_zone:
        id_res = _run_cmd(
            [
                "gcloud",
                "compute",
                "instances",
                "describe",
                instance_name,
                f"--zone={resolved_zone}",
                f"--project={proj}",
                "--format=value(id)",
            ],
            timeout=15,
        )
        if id_res.returncode == 0:
            instance_id = id_res.stdout.strip()

    def _fetch_logs() -> list[dict[str, Any]]:
        log_filter = (
            f'resource.type="gce_instance" AND '
            f'(labels."compute.googleapis.com/resource_name"="{instance_name}" OR '
            f'jsonPayload.instance.name="{instance_name}" OR '
            f'protoPayload.resourceName:"{instance_name}")'
        )
        log_res = _run_cmd(
            [
                "gcloud",
                "logging",
                "read",
                log_filter,
                f"--project={proj}",
                f"--limit={max(1, min(limit, 50))}",
                "--format=json",
            ],
            timeout=30,
        )
        entries: list[dict[str, Any]] = []
        if log_res.returncode == 0 and log_res.stdout.strip():
            try:
                for item in json.loads(log_res.stdout):
                    entries.append(
                        {
                            "timestamp": item.get("timestamp", ""),
                            "severity": item.get("severity", "INFO"),
                            "log_name": str(item.get("logName", "")).rsplit("/", 1)[-1],
                            "summary": (
                                item.get("textPayload")
                                or item.get("protoPayload", {}).get("methodName")
                                or item.get("jsonPayload", {}).get("message")
                                or "event"
                            ),
                        }
                    )
            except json.JSONDecodeError:
                pass
        return entries

    def _fetch_serial() -> list[str]:
        if not resolved_zone:
            return []
        ser_res = _run_cmd(
            [
                "gcloud",
                "compute",
                "instances",
                "get-serial-port-output",
                instance_name,
                f"--zone={resolved_zone}",
                f"--project={proj}",
                "--port=1",
            ],
            timeout=25,
        )
        if ser_res.returncode == 0:
            lines = [
                ln
                for ln in ser_res.stdout.splitlines()
                if "spot-bootstrap" in ln or "SPOT_BOOTSTRAP" in ln or "SPOT_OPS_AGENT" in ln or "SPOT_SSHD" in ln
            ]
            return lines[-15:] if lines else ser_res.stdout.splitlines()[-15:]
        return []

    def _default_metrics(err_msg: str) -> dict[str, Any]:
        return {
            "metrics_source": "hypervisor",
            "resolution_seconds": 60,
            "cpu_series": [],
            "cpu_breakdown": {"user_pct": 0.0, "nice_pct": 0.0, "system_pct": 0.0, "iowait_pct": 0.0, "other_pct": 0.0, "idle_pct": 100.0},
            "load_series": [],
            "current_load_1m": None,
            "memory_series": [],
            "disk_io_series": [],
            "disk_iops_series": [],
            "network_series": [],
            "current_memory": {"used_pct": 0.0, "used_gib": 0.0, "cached_gib": 0.0, "total_gib": 0.0},
            "current_swap": {"enabled": False, "used_pct": 0.0, "used_gib": 0.0, "total_gib": 0.0},
            "filesystems": [],
            "summary": {},
            "errors": [err_msg],
        }

    def _fetch_metrics() -> dict[str, Any]:
        if not instance_id:
            return _default_metrics(f"Instance ID not resolved for '{instance_name}'")
        try:
            token = get_access_token()
        except Exception as exc:
            return _default_metrics(f"OAuth token error: {exc}")
        return _query_monitoring_metrics(proj, token, instance_id, window_minutes=win)

    partial_errors: list[str] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_logs = pool.submit(_fetch_logs)
        fut_serial = pool.submit(_fetch_serial)
        fut_metrics = pool.submit(_fetch_metrics)
        try:
            log_entries = fut_logs.result()
        except Exception as exc:
            log_entries = []
            partial_errors.append(f"Cloud Logging error: {exc}")
        try:
            serial_tail = fut_serial.result()
        except Exception as exc:
            serial_tail = []
            partial_errors.append(f"Serial console error: {exc}")
        try:
            metrics = fut_metrics.result()
        except Exception as exc:
            metrics = _default_metrics(f"Monitoring query error: {exc}")

    cpu_points = [
        {"end_time": pt["end_time"], "cpu_utilization_pct": pt["cpu_pct"]}
        for pt in reversed(metrics["cpu_series"][-10:])
    ]
    metric_errors = list(metrics.get("errors") or []) + partial_errors
    out: dict[str, Any] = {
        "project": proj,
        "instance_name": instance_name,
        "instance_id": instance_id,
        "zone": resolved_zone,
        "window_minutes": win,
        "updated_at": _utc_iso(),
        "cloud_logging_entries": log_entries,
        "serial_bootstrap_tail": serial_tail,
        "monitoring_cpu_points": cpu_points,
        "metrics": metrics,
        "errors": metric_errors,
    }
    if metric_errors and not metrics.get("cpu_series") and not metrics.get("memory_series"):
        out["error"] = metric_errors[0]
    return out


def _parse_proc_stat_cpu(line: str) -> list[int] | None:
    parts = line.strip().split()
    if len(parts) < 5 or parts[0] != "cpu":
        return None
    try:
        return [int(x) for x in parts[1:9]]
    except ValueError:
        return None


def _parse_live_probe_output(stdout: str) -> dict[str, Any]:
    """Parse structured sections emitted by the live SSH probe command."""
    sections: dict[str, list[str]] = {}
    cur = ""
    for line in stdout.splitlines():
        if line.startswith("===SPOT_PROBE:") and line.endswith("==="):
            cur = line[len("===SPOT_PROBE:") : -3]
            sections[cur] = []
        elif cur:
            sections[cur].append(line)

    cpu_pct: float | None = None
    cpu_breakdown: dict[str, float] | None = None
    c1 = _parse_proc_stat_cpu(sections.get("CPU1", [""])[0] if sections.get("CPU1") else "")
    c2 = _parse_proc_stat_cpu(sections.get("CPU2", [""])[0] if sections.get("CPU2") else "")
    if c1 and c2 and len(c1) >= 4 and len(c2) >= 4:
        diffs = [max(0, (c2[i] if i < len(c2) else 0) - (c1[i] if i < len(c1) else 0)) for i in range(max(len(c1), len(c2)))]
        tot = sum(diffs)
        if tot > 0:
            d_user = diffs[0] if len(diffs) > 0 else 0
            d_nice = diffs[1] if len(diffs) > 1 else 0
            d_sys = diffs[2] if len(diffs) > 2 else 0
            d_idle = diffs[3] if len(diffs) > 3 else 0
            d_iowait = diffs[4] if len(diffs) > 4 else 0
            d_other = sum(diffs[5:]) if len(diffs) > 5 else 0
            cpu_pct = round(((tot - d_idle) / tot) * 100.0, 1)
            cpu_breakdown = {
                "user_pct": round((d_user / tot) * 100.0, 1),
                "nice_pct": round((d_nice / tot) * 100.0, 1),
                "system_pct": round((d_sys / tot) * 100.0, 1),
                "iowait_pct": round((d_iowait / tot) * 100.0, 1),
                "other_pct": round((d_other / tot) * 100.0, 1),
                "idle_pct": round((d_idle / tot) * 100.0, 1),
            }

    uptime_str = " ".join(sections.get("UPTIME", [])).strip()
    load_raw = " ".join(sections.get("LOAD", [])).strip().split()
    load_1m = float(load_raw[0]) if len(load_raw) >= 1 else None
    load_5m = float(load_raw[1]) if len(load_raw) >= 2 else None
    load_15m = float(load_raw[2]) if len(load_raw) >= 3 else None
    nproc = int((sections.get("NPROC", ["0"])[0] or "0").strip() or 0)

    mem_used_gib = 0.0
    mem_total_gib = 0.0
    mem_used_pct = 0.0
    for ln in sections.get("FREE", []):
        if ln.startswith("Mem:"):
            parts = ln.split()
            if len(parts) >= 3:
                tot = float(parts[1])
                used = float(parts[2])
                mem_total_gib = round(tot / (1024**3), 2)
                mem_used_gib = round(used / (1024**3), 2)
                mem_used_pct = round((used / tot) * 100.0, 1) if tot > 0 else 0.0

    disks: list[dict[str, Any]] = []
    for ln in sections.get("DF", [])[1:]:
        parts = ln.split()
        if len(parts) >= 6:
            fs_name, size_b, used_b, avail_b, pct_s, mount = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]
            if any(x in fs_name for x in ("tmpfs", "devtmpfs", "squashfs", "overlay")):
                continue
            try:
                tot_gb = round(float(size_b) / (1024**3), 2)
                used_gb = round(float(used_b) / (1024**3), 2)
                if tot_gb < 1.0:
                    continue
                disks.append(
                    {
                        "filesystem": fs_name,
                        "mount": mount,
                        "used_gb": used_gb,
                        "total_gb": tot_gb,
                        "avail_gb": round(float(avail_b) / (1024**3), 2),
                        "used_pct": float(pct_s.rstrip("%") or 0.0),
                    }
                )
            except ValueError:
                continue

    top_processes: list[dict[str, Any]] = []
    for ln in sections.get("PS", [])[1:]:
        parts = ln.split(None, 4)
        if len(parts) >= 5:
            if parts[1] == "ps":
                continue
            try:
                top_processes.append(
                    {
                        "pid": int(parts[0]),
                        "command": parts[1],
                        "cpu_pct": float(parts[2]),
                        "mem_pct": float(parts[3]),
                        "elapsed": parts[4],
                    }
                )
            except ValueError:
                continue

    return {
        "cpu_pct": cpu_pct,
        "cpu_breakdown": cpu_breakdown,
        "uptime_str": uptime_str,
        "load_1m": load_1m,
        "load_5m": load_5m,
        "load_15m": load_15m,
        "nproc": nproc,
        "mem_used_gib": mem_used_gib,
        "mem_total_gib": mem_total_gib,
        "mem_used_pct": mem_used_pct,
        "disks": disks,
        "top_processes": top_processes,
    }


def probe_instances_live(
    *,
    targets: str | list[str] = "all",
    zone: str | None = None,
    ssh_user: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Run a read-only SSH live probe (CPU, uptime, load, free, df, top processes) across running VMs."""
    proj = resolve_gcp_project(project)
    live = _list_gcp_instances_cached(project=proj, managed_only=False)
    all_vms = live["instances"]
    by_name = {vm["name"]: vm for vm in all_vms}

    selected: list[dict[str, Any]] = []
    if targets == "all" or (isinstance(targets, list) and len(targets) == 1 and str(targets[0]).strip().lower() == "all"):
        selected = [vm for vm in all_vms if vm.get("status") == "RUNNING" and (not zone or vm.get("zone") == zone)]
        selected.sort(key=lambda v: str(v.get("name", "")))
    else:
        name_list = [targets] if isinstance(targets, str) else [str(t).strip() for t in targets if str(t).strip()]
        for nm in name_list:
            vm = by_name.get(nm)
            if vm is None:
                raise ValueError(f"Instance '{nm}' not found in project '{proj}'")
            if vm.get("status") != "RUNNING":
                raise ValueError(f"Instance '{nm}' is not RUNNING (status={vm.get('status')})")
            selected.append(vm)

    probe_cmd = (
        "echo '===SPOT_PROBE:CPU1==='; head -n 1 /proc/stat 2>/dev/null || true; "
        "echo '===SPOT_PROBE:UPTIME==='; uptime -p 2>/dev/null || uptime; "
        "echo '===SPOT_PROBE:LOAD==='; cat /proc/loadavg 2>/dev/null || true; "
        "echo '===SPOT_PROBE:NPROC==='; nproc 2>/dev/null || echo 0; "
        "echo '===SPOT_PROBE:FREE==='; free -b 2>/dev/null || true; "
        "echo '===SPOT_PROBE:DF==='; df -B1 -P 2>/dev/null || true; "
        "echo '===SPOT_PROBE:PS==='; ps -eo pid,comm,%cpu,%mem,etime --sort=-%cpu 2>/dev/null | awk 'NR==1 || $2!=\"ps\"' | head -n 9 || true; "
        "sleep 0.2; "
        "echo '===SPOT_PROBE:CPU2==='; head -n 1 /proc/stat 2>/dev/null || true"
    )

    def _probe_one(vm: dict[str, Any]) -> dict[str, Any]:
        vm_zone = zone or vm.get("zone") or ""
        res = _run_remote_ssh_command(
            vm_name=vm["name"],
            vm_zone=vm_zone,
            project=proj,
            command=probe_cmd,
            external_ip=vm.get("external_ip"),
            ssh_user=ssh_user,
            timeout_seconds=25,
        )
        if not res["ok"]:
            return {
                "name": vm["name"],
                "zone": vm_zone,
                "ok": False,
                "auth_method": res.get("auth_method"),
                "error": (res.get("stderr") or res.get("stdout") or "SSH probe failed").strip()[-300:],
            }
        parsed = _parse_live_probe_output(res.get("stdout") or "")
        return {
            "name": vm["name"],
            "zone": vm_zone,
            "ok": True,
            "auth_method": res.get("auth_method"),
            "probed_at": _utc_iso(),
            **parsed,
        }

    probes: list[dict[str, Any]] = []
    if selected:
        with ThreadPoolExecutor(max_workers=min(8, len(selected))) as pool:
            probes = list(pool.map(_probe_one, selected))

    return {
        "mode": "live_probe",
        "project": proj,
        "updated_at": _utc_iso(),
        "probed_count": len(probes),
        "ok_count": sum(1 for p in probes if p.get("ok")),
        "probes": probes,
    }


def _check_project_iam_for_ops_agent(proj: str) -> tuple[bool, dict[str, set[str]]]:
    """Query project IAM policy and return (iam_checked, {serviceAccountEmail: set_of_roles})."""
    try:
        token = get_access_token()
        policy = _https_json_request(
            "cloudresourcemanager.googleapis.com",
            f"/v1/projects/{urllib.parse.quote(proj)}:getIamPolicy",
            method="POST",
            token=token,
            body={},
            timeout=15,
        )
    except Exception:
        return False, {}

    sa_roles: dict[str, set[str]] = {}
    for binding in policy.get("bindings") or []:
        role = str(binding.get("role") or "")
        for member in binding.get("members") or []:
            m_str = str(member)
            if m_str.startswith("serviceAccount:"):
                sa = m_str.split(":", 1)[1]
                sa_roles.setdefault(sa, set()).add(role)
    return True, sa_roles


def install_ops_agent_on_instances(
    *,
    targets: str | list[str] = "all",
    zone: str | None = None,
    project: str | None = None,
    collection_interval_seconds: int = DEFAULT_OPS_AGENT_INTERVAL_SECONDS,
    ssh_user: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Preview (confirm=False) or install/configure google-cloud-ops-agent in parallel on running Spot VMs."""
    interval = int(collection_interval_seconds)
    if interval < 10 or interval > 300:
        raise ValueError("collection_interval_seconds must be between 10 and 300")

    proj = resolve_gcp_project(project)
    live = list_gcp_instances(project=proj, managed_only=False)
    all_vms = live["instances"]
    by_name = {vm["name"]: vm for vm in all_vms}

    selected_vms: list[dict[str, Any]] = []
    if targets == "all" or (isinstance(targets, list) and len(targets) == 1 and str(targets[0]).strip().lower() == "all"):
        spot_running = [
            vm for vm in all_vms
            if vm.get("status") == "RUNNING" and (vm.get("provisioning_model") in (None, "", "SPOT"))
        ]
        if not spot_running:
            spot_running = [vm for vm in all_vms if vm.get("status") == "RUNNING"]
        if zone:
            spot_running = [vm for vm in spot_running if vm.get("zone") == zone]
        selected_vms = sorted(spot_running, key=lambda v: str(v.get("name", "")))
    else:
        name_list = [targets] if isinstance(targets, str) else [str(t).strip() for t in targets if str(t).strip()]
        if not name_list:
            raise ValueError("targets must be 'all' or a non-empty list of instance names")
        for nm in name_list:
            vm = by_name.get(nm)
            if vm is None:
                raise ValueError(f"Instance '{nm}' not found in project '{proj}'")
            if vm.get("status") != "RUNNING":
                raise ValueError(f"Instance '{nm}' is not RUNNING (status={vm.get('status')})")
            selected_vms.append(vm)

    iam_checked, sa_roles_map = _check_project_iam_for_ops_agent(proj)

    assessed: list[dict[str, Any]] = []
    for vm in selected_vms:
        vm_zone = zone or vm.get("zone") or ""
        sa = str(vm.get("service_account") or "")
        scopes = [str(s) for s in (vm.get("scopes") or [])]
        licenses = [str(lic).lower() for lic in (vm.get("licenses") or [])]
        is_cos = any("cos-cloud" in lic or "cos-stable" in lic for lic in licenses)

        missing_scopes: list[str] = []
        missing_iam_roles: list[str] = []
        remediation: list[str] = []
        skipped_reason = ""

        if is_cos:
            readiness = "unsupported_os"
            skipped_reason = "Container-Optimized OS (cos-stable) is read-only and does not support google-cloud-ops-agent."
        else:
            if not sa:
                missing_scopes = ["monitoring.write", "logging.write"]
                missing_iam_roles = ["roles/monitoring.metricWriter", "roles/logging.logWriter"]
                remediation.append("Attach a service account with monitoring.write + logging.write scopes before expecting telemetry.")
            else:
                scope_lower = {s.lower() for s in scopes}
                has_full_cp = "https://www.googleapis.com/auth/cloud-platform" in scope_lower or "cloud-platform" in scope_lower
                if not has_full_cp:
                    if not any("monitoring.write" in s or s == "monitoring" or s.endswith("/monitoring") for s in scope_lower):
                        missing_scopes.append("https://www.googleapis.com/auth/monitoring.write")
                    if not any("logging.write" in s for s in scope_lower):
                        missing_scopes.append("https://www.googleapis.com/auth/logging.write")
                if iam_checked:
                    roles = sa_roles_map.get(sa, set())
                    if not ({"roles/owner", "roles/editor"} & roles):
                        if "roles/monitoring.metricWriter" not in roles and "roles/monitoring.admin" not in roles:
                            missing_iam_roles.append("roles/monitoring.metricWriter")
                        if "roles/logging.logWriter" not in roles and "roles/logging.admin" not in roles:
                            missing_iam_roles.append("roles/logging.logWriter")
                for role in missing_iam_roles:
                    remediation.append(
                        f"gcloud projects add-iam-policy-binding {proj} --member=serviceAccount:{sa} --role={role} --condition=None"
                    )
            readiness = "warning" if (missing_scopes or missing_iam_roles) else "ready"

        assessed.append(
            {
                "name": vm["name"],
                "zone": vm_zone,
                "arch": vm.get("arch", "unknown"),
                "external_ip": vm.get("external_ip"),
                "service_account": sa or None,
                "scopes": scopes,
                "readiness": readiness,
                "missing_scopes": missing_scopes,
                "missing_iam_roles": missing_iam_roles,
                "remediation": remediation,
                "skipped_reason": skipped_reason or None,
            }
        )

    ready_count = sum(1 for a in assessed if a["readiness"] == "ready")
    warning_count = sum(1 for a in assessed if a["readiness"] == "warning")
    skipped_count = sum(1 for a in assessed if a["readiness"] == "unsupported_os")

    if not confirm:
        return {
            "status": "dry_run",
            "confirm": False,
            "project": proj,
            "collection_interval_seconds": interval,
            "iam_checked": iam_checked,
            "target_count": len(assessed),
            "ready_count": ready_count,
            "warning_count": warning_count,
            "skipped_count": skipped_count,
            "targets": assessed,
            "message": "Pass confirm=True to install and configure google-cloud-ops-agent in parallel on ready/warning targets.",
        }

    cfg_yaml = _ops_agent_config_yaml(interval).rstrip("\n")
    remote_script = (
        "set -euo pipefail\n"
        "if command -v apt-get >/dev/null 2>&1; then\n"
        "  while sudo fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock >/dev/null 2>&1; do sleep 2; done\n"
        "fi\n"
        "if ! systemctl list-unit-files google-cloud-ops-agent.service >/dev/null 2>&1; then\n"
        "  curl -sSO https://dl.google.com/cloudagents/add-google-cloud-ops-agent-repo.sh\n"
        "  sudo bash add-google-cloud-ops-agent-repo.sh --also-install >/tmp/spot-ops-agent-install.log 2>&1\n"
        "  rm -f add-google-cloud-ops-agent-repo.sh\n"
        "fi\n"
        "sudo mkdir -p /etc/google-cloud-ops-agent\n"
        "sudo tee /etc/google-cloud-ops-agent/config.yaml >/dev/null <<'SPOT_OPS_CFG'\n"
        f"{cfg_yaml}\n"
        "SPOT_OPS_CFG\n"
        "sudo systemctl enable --now google-cloud-ops-agent\n"
        "sudo systemctl restart google-cloud-ops-agent\n"
        "systemctl is-active google-cloud-ops-agent\n"
    )

    user = ssh_user or resolve_ssh_user()
    priv_key, _ = resolve_ssh_keypair(create_if_missing=True)

    def _install_one(item: dict[str, Any]) -> dict[str, Any]:
        if item["readiness"] == "unsupported_os":
            return {**item, "status": "skipped", "active": False, "detail": item["skipped_reason"]}

        vm_name = item["name"]
        vm_zone = item["zone"]
        ext_ip = item.get("external_ip")

        res: subprocess.CompletedProcess[str] | None = None
        if ext_ip:
            res = _run_cmd(
                [
                    "ssh",
                    "-i",
                    str(priv_key),
                    "-o",
                    "IdentitiesOnly=yes",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=accept-new",
                    "-o",
                    "ConnectTimeout=12",
                    f"{user}@{ext_ip}",
                    remote_script,
                ],
                timeout=180,
            )

        if res is None or res.returncode == 255:
            res = _run_cmd(
                [
                    "gcloud",
                    "compute",
                    "ssh",
                    vm_name,
                    f"--zone={vm_zone}",
                    f"--project={proj}",
                    "--quiet",
                    f"--command={remote_script}",
                ],
                timeout=240,
            )

        active = res.returncode == 0 and "active" in (res.stdout or "").lower()
        return {
            **item,
            "status": "installed" if active else "failed",
            "active": active,
            "returncode": res.returncode,
            "detail": (res.stdout.strip() or res.stderr.strip())[-300:],
        }

    results: list[dict[str, Any]] = []
    if assessed:
        with ThreadPoolExecutor(max_workers=min(8, len(assessed))) as pool:
            results = list(pool.map(_install_one, assessed))

    installed_count = sum(1 for r in results if r["status"] == "installed")
    failed_count = sum(1 for r in results if r["status"] == "failed")
    return {
        "status": "completed" if failed_count == 0 else "partial_failure",
        "confirm": True,
        "project": proj,
        "collection_interval_seconds": interval,
        "iam_checked": iam_checked,
        "installed_count": installed_count,
        "skipped_count": sum(1 for r in results if r["status"] == "skipped"),
        "failed_count": failed_count,
        "results": results,
    }
