---
description: Generate OpenSSH config (`Host spot-<name>`) and optionally verify SSH connectivity.
argument-hint: "<instance-name> [--mode auto|direct|iap] [--verify]"
---

Call `spot_ssh_config` for the requested Spot instance. Return the `Host spot-<name>` configuration block, Ed25519 identity path, and connection command. Pass `verify_ssh: true` when the user wants a live SSH probe.
