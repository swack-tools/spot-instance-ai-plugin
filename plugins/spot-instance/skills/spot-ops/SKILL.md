---
name: spot-ops
description: Inspect GCP Monitoring observability metrics (CPU, load, memory, network, disk), GCP Logging, serial bootstrap logs, and SSH live probes for Spot VMs.
---

# Spot operations telemetry

Use this skill when the user wants fleet observability, bootstrap diagnostics, GCP Logging events, GCP Monitoring metrics, or a live SSH system probe.

## Workflow

1. Call `spot_ops_telemetry` with `instance_name` (`all` or a specific VM), optional `window_minutes` (`15`, `30`, `60`, `360`), `zone`, and `limit`.
2. Pass `live_probe: true` for an immediate SSH snapshot (`uptime`, load, memory, disks, and top processes) on newly booted or running VMs.
3. Call `spot_terminate` when Spot instances are no longer needed.
