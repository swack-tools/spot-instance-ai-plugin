---
name: spot-launch
description: Preview and launch GCP Spot VMs with custom OS, packages, disk, networking, native sshd setup, optional TTL or idle watchdog, custom service account, and extra SSH keys.
---

# Spot instance launcher

Use this skill when the user wants to provision a Spot VM with specific OS, packages, disk size, networking, service account, native `sshd` configuration, startup/shutdown scripts, or watchdog lifecycle.

## Workflow

1. Always preview first by calling `spot_launch_instance` or `spot_launch_farm_pair` with `confirm: false`. Both pick a real zone offering `-lssd` machine shapes when `sccache_nvme=true` before falling back to scratch disks.
2. Omit `machine_type` and pass `instance_requirements` (for example `arch`, `required_isa`, `min_vcpu`, `min_ram_gb`, `min_vcpu_per_runner`, `min_ram_gb_per_runner`, `runner_count`) to auto-select and validate a compatible Spot shape, or use `spot_launch_farm_pair` to launch matched ARM64 and `x86_64` hosts concurrently.
3. Keep `install_ops_agent=true` and `configure_native_sshd=true` (the defaults) unless the user specifically opts out. Every Linux Spot VM configures `/etc/ssh/sshd_config.d/99-spot-native.conf` (hardened `AllowAgentForwarding no`, `GatewayPorts no`, key-only auth, high-concurrency `MaxStartups 200:30:400`, `MaxSessions 200`, keepalives) and `/etc/security/limits.d/90-spot-build-user.conf` (`nofile 65536`, `nproc 65536`), validating with `sshd -t`.
4. Pass `build_farm_config` (`rust_toolchain`, `extra_toolchains`, `rust_components`, `nightly_components`, `rust_targets`, `cargo_tools`, `use_mold`, `tmpfs_build_dir`, `tmpfs_size_gb`, `install_rar`, `docker_images`) and `provision_script` or `provision_script_path` to provision build tools as the build user before the bootstrap smoke test writes `~/.farm-ready` and `/var/run/spot-farm-ready`. Check `has_pre_ready_script` in the launch preview to confirm whether a trusted project-scoped boot hook from `~/.config/spot-codex/boot/<project>/<instance>.sh` runs as `root` before `~/.farm-ready`. Pass `sccache_nvme=true` (default `false`) to attach Local NVMe SSD (or auto-deleted scratch fallback) at `sccache_dir` (`/mnt/sccache`) with `SCCACHE_DIR` and guarded `RUSTC_WRAPPER`.
5. Spot launches default to no hard TTL (`max_runtime_minutes=0`) and a 30-minute idle watchdog (`idle_shutdown_minutes=30`), or `floor=true` for always-on hosts exempt from TTL, idle watchdog, and queue-scale culls. Pass `verify_ssh=true` and `wait_until_ready=true` to sync both `spot-<name>` and `<name>` SSH aliases (or custom `ssh_aliases`), clean stale `known_hosts`, and wait for `~/.farm-ready`.
6. Never delete pre-existing standard (non-Spot) VMs; remove unused Spot VMs with `spot_terminate` and clean up leftover disks with `spot_sweep_disks`.
