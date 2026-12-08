---
description: Inspect passive Spot spend telemetry and GCP BigQuery billing statements, daily/weekly/monthly breakdowns, and credit drain.
argument-hint: "[status|billing_report|reset_accrued]"
---

Call `spot_budget` (and `spot_instances` when checking active VMs) to report passive hourly burn, accrued spend, or BigQuery statement and credit balances (`action="billing_report"`). Budget caps are turned off.
