---
name: spot-ssh
description: Generate and sync OpenSSH config blocks, dynamically configure remote sshd_config.d, and verify SSH connectivity.
---

# Spot SSH configurator

Use this skill when the user needs native SSH access, `~/.ssh/config` syncing, or remote `sshd` configuration for Spot VMs.

## Workflow

1. Call `spot_ssh_config` with the instance `name` and preferred `mode` (`auto`, `direct`, or `iap`), or pass `sync_all: true` to sync all running VMs to `~/.ssh/config.d/spot-instance.conf` and ensure `Include config.d/*.conf` in `~/.ssh/config`.
2. Pass `write_config: true` when updating `~/.ssh/config.d/spot-instance.conf` for a single VM, and `verify_ssh: true` to test connectivity (`uname -a && uptime`).
3. Call `spot_configure_sshd` (`confirm: false` preview, `confirm: true` apply) to install `/etc/ssh/sshd_config.d/99-spot-native.conf` and local public keys with automatic `sshd -t` validation before reload.
4. Use `spot_ssh_exec` (`confirm: false` preview, `confirm: true` run) to execute commands across running Spot VMs.
