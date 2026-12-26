# Spot instance coordinator plugin

Interactive MCP App, safety hooks, slash commands, and skills for managing GCP Spot VMs, native OpenSSH and `sshd` configuration, and live GCP Monitoring observability.

## Capabilities

- **AMD64 and ARM64 deal ranking**: compare `arm64` and `amd64` (`x86_64`) Spot VM shapes across 32 GCP regions and five geo-areas.
- **Quick provisioning and cleanup**: launch Spot VMs with custom OS presets, package bundles, disk types, native `sshd` configuration, and parallel Spot VM deletion.
- **SSH and dynamic `sshd` automation**: copy SSH commands, sync `~/.ssh/config.d/spot-instance.conf`, and apply `sshd -t`-validated `/etc/ssh/sshd_config.d/99-spot-native.conf` drop-ins.
- **Observability dashboard**: install `google-cloud-ops-agent` and inspect 120-second CPU, memory, network, disk I/O, IOPS, and load charts, logs, and SSH live probes.
- **Safety guardrails**: protect non-Spot unmanaged VMs and validate `gcloud compute instances create` and `delete` commands via hooks.

## Startup checks for build farms

Place a trusted Bash script at `~/.config/spot-codex/boot/<project>/<instance>.sh`.
List required instance names, one per line, in `required.txt` beside the scripts.
A private installation can also include these files under
`scripts/boot/<project>/` outside the source tree. The launcher prefers the
current user configuration. Keep private files out of release packages.

Check `has_pre_ready_script` in the launch preview. The VM runs the embedded
script as root after storage setup and before it writes the ready marker.
A missing required script blocks launch. A failed script blocks readiness.
Use an idempotent script and keep secrets out of it. The launch preview and
VM startup metadata contain the script.
