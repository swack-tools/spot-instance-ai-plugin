# Spot instance coordinator

Multi-cloud Spot VM coordinator and provisioner plugin for Antigravity, Claude, and Codex (with active GCP Compute Engine support and an extensible `SpotProvider` interface for AWS, Azure, OCI, and Hetzner). See the [documentation site](https://spot.ai.swacktech.com/) for install guides, UI tour, and tool reference.

## Features

- **AMD64 and ARM64 Spot finder**: rank Spot VM deals across `arm64` (Google Axion `n4a`/`c4a`, Ampere Altra `t2a`) and `amd64` (`x86_64`: `e2`, `t2d`, `n2d`, `c2d`, `c3`, `c3d`, `n4`, `c4`, `c4d`) by hourly rate, disk cost, ISA features, RAM type, and live regional quotas.
- **Quick Spot launch and parallel deletion**: provision Spot VMs from a compact launch modal with OS presets, package bundles, disk types, TTL or idle watchdog, and two-tap or bulk parallel Spot VM deletion.
- **Native SSH and dynamic sshd configuration**: copy one-click SSH commands, sync `~/.ssh/config.d/spot-instance.conf` (with `Include` in `~/.ssh/config`), and dynamically apply `sshd -t`-validated `/etc/ssh/sshd_config.d/99-spot-native.conf` drop-ins and local public keys.
- **Observability dashboard**: inspect 120-second Ops Agent charts (CPU, memory, network RX/TX, disk I/O, IOPS, and load average) with configurable time windows, hover tooltips, GCP Logging, serial output, and on-demand SSH live probes.
- **Interactive 4-tab MCP App**: manage `Fleet & SSH`, `Observability`, `Spot Finder`, and `Billing` inline or in the side pane.

## Slash commands and skills

| Command | Skill | Purpose |
| --- | --- | --- |
| `/deals` | `spot-deals` | Rank Spot VM deals by architecture, geo-area, ISA, RAM, and quotas |
| `/launch` | `spot-launch` | Preview or launch an auto-expiring GCP Spot VM with native `sshd` |
| `/ssh` | `spot-ssh` | Sync `~/.ssh/config`, configure remote `sshd`, and verify SSH |
| `/ops` | `spot-ops` | Query GCP Monitoring, Logging, serial logs, and SSH live probes |
| `/budget` | `spot-budget` | Inspect passive hourly burn and accrued Spot spend telemetry |
| `/install-monitoring` | `spot-install-monitoring` | Install `google-cloud-ops-agent` across running Spot VMs |

## Local verification

```bash
python3 -B scripts/check_hygiene.py
python3 -B scripts/check_plugin.py
python3 -B -m unittest discover -s tests -v
vale README.md plugins/spot-instance/README.md plugins/spot-instance/skills/*/SKILL.md
```
