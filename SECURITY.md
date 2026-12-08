# Security policy

## Credential and key handling

- Authenticate to GCP using `gcloud` app credentials rather than
  hardcoding project IDs or service account keys in repository files.
- Store non-secret preferences (`demo_mode`, `gcp_project`, `default_geo_area`,
  `default_region`, `hook_mode`, `allowed_name_prefixes`) in
  `${SPOT_DATA_DIR}/config.json` with mode `0600`.
- Keep SSH private keys (such as `~/.ssh/spot_instance_ed25519`) outside the
  repository and never print private keys or secret tokens in logs or tool
  output.

## Operational safety

- Provision Spot VMs with `--provisioning-model=SPOT`,
  `--instance-termination-action=DELETE`, and `--boot-disk-auto-delete`.
- Require `confirm: true` before creating or deleting VMs, sweeping disks,
  modifying `/etc/ssh/sshd_config.d/99-spot-native.conf`, or running remote
  commands.
- Validate `sshd` drop-in changes with `sshd -t` before reloading `sshd`.
- Protect pre-existing unmanaged VMs unless explicitly authorized via
  `allowed_name_prefixes`.

## Reporting issues

Report security issues through GitHub Security Advisories on
`swack-tools/spot-instance-ai-plugin`.
