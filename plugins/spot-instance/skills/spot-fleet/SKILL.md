---
name: spot-fleet
description: Open the Spot Instance Coordinator interactive UI and manage active Spot VMs, native SSH and sshd configs, observability metrics, and AMD64 and ARM64 deals.
---

# Spot instance fleet

Use this skill when the user wants to open the Spot Instance Coordinator dashboard or manage active Spot instances, SSH access, observability, and deals.

## Workflow

1. Call `spot_dashboard` to render the interactive 4-tab MCP App (`Fleet & SSH`, `Observability`, `Spot Finder`, `Billing`).
2. Summarize active Spot VMs, passive hourly burn, and native SSH aliases.
3. Recommend `/deals`, `/launch`, `/ssh`, `/ops`, or `/spot-install-monitoring` for follow-up actions.
4. When retiring Spot CI VMs via `spot_terminate`, set `deregister_github_runners: true` and `github_org` (optionally with `drain_timeout_seconds`) to cleanly drain and remove stale runner registrations.
