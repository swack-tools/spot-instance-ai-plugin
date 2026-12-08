---
name: spot-deals
description: Find and rank the best Spot VM deals across architectures, 1-64+ vCPU shapes, ISA features, DDR4/DDR5 RAM, geo-areas, and live regional quotas.
---

# Spot deal finder

Use this skill when the user wants to compare Spot VM prices, architectures (`arm64` vs `x86_64`), ISA features (`avx512`, `no_avx512`, `sve2`), RAM types (`ddr4`, `ddr5`), regions, or live regional quotas.

## Workflow

1. Call `spot_os_catalog` if you need available OS images, package bundles, series metadata, or geo-areas.
2. Call `spot_find_deals` with `arch`, `geo_area`, `min_vcpu`, `max_vcpu`, `required_isa`, `excluded_isa`, `ram_type`, `check_quotas`, and `sort_by`.
3. Present the top ranked options with hourly price, disk type, ISA/RAM specs, and quota headroom.
