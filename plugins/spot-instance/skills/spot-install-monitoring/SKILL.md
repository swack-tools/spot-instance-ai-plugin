---
name: spot-install-monitoring
description: Install and configure google-cloud-ops-agent (120-second hostmetrics) across running Spot VMs after checking service account scopes and IAM roles.
---

# Spot install monitoring

Use this skill when the user invokes `/spot-install-monitoring` or asks to install, repair, or standardize `google-cloud-ops-agent` on running Spot VMs.

## Workflow

1. Call `spot_install_ops_agent` with `confirm=false` and `targets="all"` (or explicit `names`, plus optional `collection_interval_seconds=120`, `zone`, and `project`) to preview target VMs, service account OAuth 2.0 scopes, project IAM roles, and OS readiness (`cos-stable` VMs are skipped cleanly).
2. If any VM reports missing `monitoring.write` or `logging.write` scopes or missing `roles/monitoring.metricWriter` / `roles/logging.logWriter` IAM bindings, surface the exact remediation commands before or alongside installation.
3. Call `spot_install_ops_agent` with `confirm=true` to install `google-cloud-ops-agent` in parallel over SSH, write `/etc/google-cloud-ops-agent/config.yaml` with `collection_interval: 120s`, enable the service, and verify `systemctl is-active google-cloud-ops-agent`.
