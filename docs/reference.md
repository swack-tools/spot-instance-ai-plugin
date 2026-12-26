# Reference

## MCP tools

| Tool | Purpose | Mutates state |
| --- | --- | --- |
| `spot_dashboard` | Open the 4-tab MCP App (`Fleet & SSH`, `Observability`, `Spot Finder`, `Billing`) | No |
| `spot_find_deals` | Rank Spot VM deals (1–64+ vCPU, AMD64/ARM64, ISA, DDR4/DDR5, quotas) | No |
| `spot_os_catalog` | List OS presets, package bundles, series, and providers | No |
| `spot_launch_instance` | Preview or launch a GCP Spot VM (requirements auto-pick, `build_farm_config` toolchains, pre-readiness boot hooks via `has_pre_ready_script`, `provision_script`, `floor` pinning, native `sshd` + `limits.d`, `sccache_nvme`, SSH verification) | With `confirm: true` |
| `spot_launch_farm_pair` | Preview or launch a matched ARM64 + `x86_64` Spot build-farm pair concurrently | With `confirm: true` |
| `spot_instances` | List active VMs, Spot status, specs, ISA flags, uptime, and passive hourly rates | No |
| `spot_ssh_config` | Generate `Host <prefix><name> <name>` OpenSSH config, sync all active hosts, clean stale `known_hosts`, and test SSH | Optional config write |
| `spot_configure_sshd` | Preview or dynamically apply `/etc/ssh/sshd_config.d/99-spot-native.conf` and pubkeys with `sshd -t` | With `confirm: true` |
| `spot_ssh_exec` | Preview or execute commands across running Spot VMs over SSH or `gcloud compute ssh` | With `confirm: true` |
| `spot_terminate` | Preview or delete managed, prefix-authorized, or Spot VMs in parallel with optional GitHub runner drain and deregistration | With `confirm: true` |
| `spot_sweep_disks` | Preview or delete unattached orphan GCE disks | With `confirm: true` |
| `spot_ops_telemetry` | Query 120-second Ops Agent metrics (CPU, Load, Memory, Swap, Disk, IOPS, Network), Logging, serial logs, or SSH live probe | No |
| `spot_install_ops_agent` | Preview or install `google-cloud-ops-agent` (120-second `hostmetrics`) in parallel over SSH | With `confirm: true` |
| `spot_budget` | Inspect passive Spot spend telemetry and BigQuery billing statements/credits | Local ledger |
| `spot_configure` | Save Live/Demo mode, hook policy, prefixes, and region | Local config |
| `spot_host_registry` | Read, sync (with readiness/ISA/`rustc` SSH probe and terminated-host pruning), mark ready, pin, or floor `~/.spot-fleet/hosts.json` | Local registry |
| `spot_scale_queue` | Queue-aware and idle-guarded Spot autoscaling (30-minute default idle window, protecting `floor` and pinned hosts) | With `confirm: true` |

## UI resource

- Resource URI: `ui://spot-instance/dashboard.html`
- MIME type: `text/html;profile=mcp-app`
- Antigravity entrypoint: `aux_pane` (`Spot Instance Coordinator`)

## Generated client packages

`scripts/package_release.py` builds deterministic archives for six client
targets:

- `spot-instance-agy-cli.zip` (Antigravity command-line tool)
- `spot-instance-agy-desktop.plugin` (Antigravity Desktop)
- `spot-instance-claude-cli.zip` (Claude command-line tool)
- `spot-instance-claude-desktop.zip` and `spot-instance-claude-desktop.mcpb` (Claude Desktop)
- `spot-instance-codex-cli.zip` (Codex command-line tool)
- `spot-instance-codex-desktop.zip` (Codex Desktop)
