---
description: Preview or provision a GCP Spot VM with custom OS, packages, disk, networking, native sshd, and TTL or watchdog.
argument-hint: "<name> [--machine c4d-highcpu-8] [--os ubuntu-2404-lts] [--minutes 30]"
---

First call `spot_launch_instance` with `confirm: false` to preview the exact `gcloud compute instances create` command, startup script, native `sshd` configuration, and hourly rate. Only pass `confirm: true` after explicit user confirmation and `spot_configure(demo_mode=false)`.
