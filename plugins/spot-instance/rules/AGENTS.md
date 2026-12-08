# Spot coordinator guardrails

- Default to Live GCP Mode when `gcloud` has an active project (`SPOT_DEMO_MODE=1` forces Demo Mode).
- Always preview Spot launches with `spot_launch_instance` (`confirm: false`) before passing `confirm: true`, unless the user clicks Launch Now in the interactive UI.
- Provision every GCP Spot VM with `--provisioning-model=SPOT`, `--instance-termination-action=DELETE`, `--boot-disk-auto-delete`, and the default 30-minute idle watchdog (`max_runtime_minutes=0` default) or optional `--max-run-duration`, unless the user opts in to a `floor` always-on host (`floor=true`) exempt from TTL, idle watchdog, and queue-scale culls.
- Keep hardened `sshd` defaults (`AllowAgentForwarding no`, `GatewayPorts no`, `PermitRootLogin no`, key-only authentication) alongside high-concurrency `MaxSessions 200` and `MaxStartups 200:30:400`, validating remote `/etc/ssh/sshd_config.d/99-spot-native.conf` changes with `sshd -t` before reloading `sshd` (via `spot_configure_sshd`).
- Never delete or modify pre-existing standard (non-Spot) VMs unless explicitly authorized via `allowed_name_prefixes`; use `spot_terminate` and `spot_sweep_disks` for cleanup.
- Respect user-configured `hook_mode` (`enforce`, `warn`, `off`) and `allowed_name_prefixes` in `config.json`.
- Never print or persist private keys or secret tokens in files, tool outputs, or chat responses.
