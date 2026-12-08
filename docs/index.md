# Spot instance coordinator

Multi-cloud Spot VM coordinator and provisioner plugin for Antigravity, Claude Code, and Codex (with active GCP Compute Engine support and an extensible `SpotProvider` interface for AWS, Azure, OCI, and Hetzner).

Read the [full documentation and UI tour](https://spot.ai.swacktech.com/) for setup walkthroughs, interactive dashboard views, and tool specifications.

## Key features

- **AMD64 and ARM64 deal finder**: rank Spot VM deals across `arm64` and `amd64` (`x86_64`) across 32 GCP regions by hourly rate, disk cost, ISA features, and live quotas.
- **Quick launch and parallel delete**: provision Spot VMs with custom OS presets, package bundles, idle watchdog or TTL auto-delete, and bulk parallel Spot VM deletion.
- **Native OpenSSH and `sshd` automation**: sync `~/.ssh/config.d/spot-instance.conf` and apply `sshd -t`-validated `/etc/ssh/sshd_config.d/99-spot-native.conf` drop-ins.
- **120-second observability and safety hooks**: install `google-cloud-ops-agent`, inspect GCP Monitoring metrics and logs, and protect pre-existing non-Spot VMs.
