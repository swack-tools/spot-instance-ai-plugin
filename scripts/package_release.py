#!/usr/bin/env python3
"""Build deterministic multi-client release archives for Antigravity, Claude, and Codex (CLI & Desktop)."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import shutil
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugins" / "spot-instance"
FIXED_ZIP_DT = (2026, 1, 1, 0, 0, 0)
FORBIDDEN_PARTS = {"__pycache__", ".DS_Store", ".data", ".env", "node_modules"}

CLIENT_EXCLUDES = {
    "antigravity": {".antigravity-plugin", ".claude-plugin", ".codex-plugin", ".mcp.json", "hooks", "commands"},
    "claude": {".antigravity-plugin", ".codex-plugin", "mcp_config.json", "hooks.json", "agents", "rules"},
    "codex": {".antigravity-plugin", ".claude-plugin", "mcp_config.json", "hooks.json", "agents", "rules", "commands"},
}


def _iter_files(client: str) -> list[tuple[Path, str]]:
    excludes = CLIENT_EXCLUDES[client]
    items: list[tuple[Path, str]] = []
    for p in sorted(PLUGIN_DIR.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(PLUGIN_DIR)
        if any(part in FORBIDDEN_PARTS or part.endswith(".pyc") for part in rel.parts):
            continue
        if rel.parts[0] in excludes:
            continue
        items.append((p, rel.as_posix()))
    if client == "antigravity":
        items.append((PLUGIN_DIR / ".antigravity-plugin" / "plugin.json", "plugin.json"))
    items.sort(key=lambda it: it[1])
    return items


def _file_mode(arcname: str) -> int:
    if arcname.endswith(".py") and ("scripts/" in arcname):
        return 0o755
    return 0o644


def _write_zip_bytes(dest: Path, entries: list[tuple[str, bytes]]) -> None:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, data in sorted(entries, key=lambda it: it[0]):
            zi = zipfile.ZipInfo(arcname, date_time=FIXED_ZIP_DT)
            zi.create_system = 3
            zi.external_attr = (0o100000 | _file_mode(arcname)) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def _write_zip(dest: Path, items: list[tuple[Path, str]], prefix: str = "") -> None:
    entries = [(f"{prefix}{arcname}", src.read_bytes()) for src, arcname in items]
    _write_zip_bytes(dest, entries)


def _mcpb_manifest(version: str, description: str) -> bytes:
    manifest = {
        "manifest_version": "0.3",
        "name": "spot-instance",
        "display_name": "Spot Instance Coordinator",
        "version": version,
        "description": description,
        "author": {
            "name": "swackhamer",
            "url": "https://github.com/swack-tools",
        },
        "repository": {
            "type": "git",
            "url": "https://github.com/swack-tools/spot-instance-ai-plugin",
        },
        "homepage": "https://spot.ai.swacktech.com/",
        "license": "Apache-2.0",
        "icon": "assets/icon.png",
        "server": {
            "type": "python",
            "entry_point": "scripts/spot_mcp_server.py",
            "mcp_config": {
                "command": "python3",
                "args": ["-B", "${__dirname}/scripts/spot_mcp_server.py"],
                "env": {
                    "SPOT_GCP_PROJECT": "${user_config.gcp_project}",
                    "SPOT_DEMO_MODE": "${user_config.demo_mode}"
                },
            },
        },
        "tools": [
            {"name": "spot_dashboard", "description": "Open the interactive Spot Instance Coordinator UI."},
            {"name": "spot_find_deals", "description": "Rank Spot VM deals across AMD64 and ARM64, regions, and disks."},
            {"name": "spot_os_catalog", "description": "List OS images, package bundles, series, and geo-areas."},
            {"name": "spot_launch_instance", "description": "Preview or provision a GCP Spot VM with native sshd setup."},
            {"name": "spot_instances", "description": "List active Spot instances and managed status."},
            {"name": "spot_ssh_config", "description": "Generate and sync OpenSSH configs and optionally verify SSH."},
            {"name": "spot_configure_sshd", "description": "Dynamically apply /etc/ssh/sshd_config.d/99-spot-native.conf with sshd -t validation."},
            {"name": "spot_terminate", "description": "Safely delete plugin-managed, prefix-authorized, or Spot VMs in parallel."},
            {"name": "spot_sweep_disks", "description": "List or delete unattached orphan GCE disks."},
            {"name": "spot_ops_telemetry", "description": "Query GCP Cloud Logging, Monitoring, serial logs, or SSH live probe."},
            {"name": "spot_budget", "description": "Inspect passive Spot spend telemetry."},
            {"name": "spot_configure", "description": "Configure Live GCP vs Demo Mode, hook_mode, and prefixes."},
            {"name": "spot_host_registry", "description": "Read or sync ~/.spot-fleet/hosts.json for external schedulers."},
            {"name": "spot_scale_queue", "description": "Queue-aware and idle-guarded Spot fleet autoscaling."},
            {"name": "spot_install_ops_agent", "description": "Install and configure google-cloud-ops-agent (120s hostmetrics) over SSH."},
            {"name": "spot_ssh_exec", "description": "Preview or run commands on running Spot VMs over SSH or gcloud compute ssh."},
            {"name": "spot_launch_farm_pair", "description": "Preview or launch a matched ARM64 + x86_64 Spot build-farm pair concurrently."},
        ],
        "user_config": {
            "gcp_project": {
                "type": "string",
                "title": "GCP Project ID",
                "description": "Optional GCP project ID (defaults to active gcloud config project).",
                "required": False,
                "default": "",
            },
            "demo_mode": {
                "type": "string",
                "title": "Demo Mode",
                "description": "Set to true for offline Demo Mode (defaults to false / Live GCP when gcloud is configured).",
                "required": False,
                "default": "false",
            }
        },
    }
    return (json.dumps(manifest, indent=2) + "\n").encode("utf-8")


def build_release(out_dir: Path, version_override: str = "") -> dict[str, str]:
    manifest = json.loads((PLUGIN_DIR / ".antigravity-plugin" / "plugin.json").read_text(encoding="utf-8"))
    name = str(manifest["name"])
    version = version_override or str(manifest["version"])
    description = str(manifest["description"])
    out_dir.mkdir(parents=True, exist_ok=True)

    agy_cli_zip = out_dir / f"{name}-agy-cli.zip"
    agy_desktop_plugin = out_dir / f"{name}-agy-desktop.plugin"
    agy_tgz = out_dir / f"{name}-{version}.tar.gz"
    claude_cli_zip = out_dir / f"{name}-claude-cli.zip"
    claude_desktop_zip = out_dir / f"{name}-claude-desktop.zip"
    claude_desktop_mcpb = out_dir / f"{name}-claude-desktop.mcpb"
    codex_cli_zip = out_dir / f"{name}-codex-cli.zip"
    codex_desktop_zip = out_dir / f"{name}-codex-desktop.zip"
    sums_path = out_dir / "SHA256SUMS"

    agy_items = _iter_files("antigravity")
    _write_zip(agy_cli_zip, agy_items)
    shutil.copyfile(agy_cli_zip, agy_desktop_plugin)

    claude_items = _iter_files("claude")
    _write_zip(claude_cli_zip, claude_items)
    shutil.copyfile(claude_cli_zip, claude_desktop_zip)

    mcpb_entries = [
        ("manifest.json", _mcpb_manifest(version, description)),
        ("README.md", (PLUGIN_DIR / "README.md").read_bytes()),
        ("LICENSE", (PLUGIN_DIR / "LICENSE").read_bytes()),
        ("assets/icon.png", (PLUGIN_DIR / "assets" / "icon.png").read_bytes()),
        ("assets/dashboard.html", (PLUGIN_DIR / "assets" / "dashboard.html").read_bytes()),
        ("scripts/spot_mcp_server.py", (PLUGIN_DIR / "scripts" / "spot_mcp_server.py").read_bytes()),
        ("scripts/spot_providers.py", (PLUGIN_DIR / "scripts" / "spot_providers.py").read_bytes()),
        ("scripts/spot_gcp.py", (PLUGIN_DIR / "scripts" / "spot_gcp.py").read_bytes()),
    ]
    _write_zip_bytes(claude_desktop_mcpb, mcpb_entries)

    codex_items = _iter_files("codex")
    _write_zip(codex_cli_zip, codex_items)
    shutil.copyfile(codex_cli_zip, codex_desktop_zip)

    with open(agy_tgz, "wb") as raw_f:
        with gzip.GzipFile(fileobj=raw_f, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tf:
                for src, arcname in agy_items:
                    data = src.read_bytes()
                    ti = tarfile.TarInfo(f"{name}/{arcname}")
                    ti.size = len(data)
                    ti.mode = _file_mode(arcname)
                    ti.mtime = 0
                    ti.uid = 0
                    ti.gid = 0
                    ti.uname = ""
                    ti.gname = ""
                    tf.addfile(ti, io.BytesIO(data))

    artifacts = (
        agy_cli_zip,
        agy_desktop_plugin,
        agy_tgz,
        claude_cli_zip,
        claude_desktop_zip,
        claude_desktop_mcpb,
        codex_cli_zip,
        codex_desktop_zip,
    )
    checksums: dict[str, str] = {}
    lines: list[str] = []
    for artifact in sorted(artifacts, key=lambda a: a.name):
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        checksums[artifact.name] = digest
        lines.append(f"{digest}  {artifact.name}\n")
    sums_path.write_text("".join(lines), encoding="utf-8")
    return checksums


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out_dir", nargs="?", default=str(ROOT / "dist"))
    parser.add_argument("--version", default="")
    args = parser.parse_args()
    checksums = build_release(Path(args.out_dir), version_override=args.version)
    print(json.dumps({"out_dir": args.out_dir, "artifacts": checksums}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
