"""Multi-cloud Spot provider abstraction, GCP pricing catalog, ISA/RAM metadata, OS presets, and deal ranker."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

GCE_REGION_RE = re.compile(r"^[a-z]+-[a-z]+\d+$")
DYNAMIC_SHAPE_RE = re.compile(r"^([a-z0-9]+)-(standard|highcpu|highmem)-(\d+)(?:-lssd)?$")
CUSTOM_SHAPE_RE = re.compile(r"^([a-z0-9]+)-custom-(\d+)-(\d+)$")

PROVIDERS: dict[str, dict[str, Any]] = {
    "gcp": {
        "id": "gcp",
        "name": "Google Cloud (GCE Spot)",
        "status": "active",
        "regions_supported": 32,
        "architectures": ["x86_64", "arm64"],
        "features": [
            "Spot provisioning model + dynamic machine shapes up to 64+ vCPU",
            "ISA (AVX-512 / no-AVX512 / SVE2) & DDR4/DDR5 filtering",
            "Optional --max-run-duration or idle watchdog lifecycle",
            "Hyperdisk Balanced & Persistent Disk + orphan disk sweep",
            "Live regional quota checks, SSH keys, Cloud Logging & Monitoring",
        ],
    },
    "aws": {
        "id": "aws",
        "name": "Amazon Web Services (EC2 Spot)",
        "status": "planned",
        "architectures": ["x86_64", "arm64"],
        "notes": "Planned SpotProvider adapter for EC2 Spot Fleet and Graviton.",
    },
    "azure": {
        "id": "azure",
        "name": "Microsoft Azure (Spot VMs)",
        "status": "planned",
        "architectures": ["x86_64", "arm64"],
        "notes": "Planned SpotProvider adapter for Azure Spot Virtual Machines.",
    },
    "oci": {
        "id": "oci",
        "name": "Oracle Cloud (Preemptible)",
        "status": "planned",
        "architectures": ["x86_64", "arm64"],
        "notes": "Planned SpotProvider adapter for OCI Ampere A1/A2 preemptible capacity.",
    },
    "hetzner": {
        "id": "hetzner",
        "name": "Hetzner Cloud",
        "status": "planned",
        "architectures": ["x86_64", "arm64"],
        "notes": "Planned SpotProvider adapter for hourly fixed-rate EU/US instances.",
    },
    "macos_aws": {
        "id": "macos_aws",
        "name": "Amazon EC2 Mac (Dedicated Host)",
        "status": "available_preview",
        "architectures": ["arm64"],
        "notes": "Apple Silicon M2 / M2 Pro bare-metal macOS hosts (24h AWS dedicated host minimum allocation).",
    },
    "macos_cloud": {
        "id": "macos_cloud",
        "name": "Hosted Apple Silicon macOS Runners",
        "status": "available_preview",
        "architectures": ["arm64"],
        "notes": "Ephemeral per-minute Apple Silicon macOS VMs (Tart / Orka / Cirrus / GitHub-hosted M2) for macOS CI gates.",
    },
}


GEO_AREAS: dict[str, dict[str, Any]] = {
    "north_america": {
        "label": "North America",
        "regions": {
            "us-central1": {"location": "Iowa, USA", "lat": 41.26, "lon": -95.86, "zones": ["us-central1-a", "us-central1-b", "us-central1-c", "us-central1-f"], "price_factor": 1.00},
            "us-east1": {"location": "South Carolina, USA", "lat": 33.19, "lon": -80.01, "zones": ["us-east1-b", "us-east1-c", "us-east1-d"], "price_factor": 1.00},
            "us-east4": {"location": "Northern Virginia, USA", "lat": 39.04, "lon": -77.49, "zones": ["us-east4-a", "us-east4-b", "us-east4-c"], "price_factor": 1.08},
            "us-east5": {"location": "Columbus, Ohio, USA", "lat": 39.96, "lon": -82.99, "zones": ["us-east5-a", "us-east5-b", "us-east5-c"], "price_factor": 1.02},
            "us-south1": {"location": "Dallas, Texas, USA", "lat": 32.78, "lon": -96.80, "zones": ["us-south1-a", "us-south1-b", "us-south1-c"], "price_factor": 1.02},
            "us-west1": {"location": "Oregon, USA", "lat": 45.60, "lon": -121.18, "zones": ["us-west1-a", "us-west1-b", "us-west1-c"], "price_factor": 1.00},
            "us-west2": {"location": "Los Angeles, USA", "lat": 34.05, "lon": -118.24, "zones": ["us-west2-a", "us-west2-b", "us-west2-c"], "price_factor": 1.12},
            "us-west3": {"location": "Salt Lake City, USA", "lat": 40.76, "lon": -111.89, "zones": ["us-west3-a", "us-west3-b", "us-west3-c"], "price_factor": 1.10},
            "us-west4": {"location": "Las Vegas, USA", "lat": 36.17, "lon": -115.14, "zones": ["us-west4-a", "us-west4-b", "us-west4-c"], "price_factor": 1.06},
            "northamerica-northeast1": {"location": "Montreal, Canada", "lat": 45.50, "lon": -73.57, "zones": ["northamerica-northeast1-a", "northamerica-northeast1-b", "northamerica-northeast1-c"], "price_factor": 1.10},
            "northamerica-northeast2": {"location": "Toronto, Canada", "lat": 43.65, "lon": -79.38, "zones": ["northamerica-northeast2-a", "northamerica-northeast2-b", "northamerica-northeast2-c"], "price_factor": 1.12},
        },
    },
    "europe": {
        "label": "Europe",
        "regions": {
            "europe-west1": {"location": "Belgium", "lat": 50.45, "lon": 3.82, "zones": ["europe-west1-b", "europe-west1-c", "europe-west1-d"], "price_factor": 1.05},
            "europe-west2": {"location": "London, UK", "lat": 51.51, "lon": -0.13, "zones": ["europe-west2-a", "europe-west2-b", "europe-west2-c"], "price_factor": 1.14},
            "europe-west3": {"location": "Frankfurt, Germany", "lat": 50.11, "lon": 8.68, "zones": ["europe-west3-a", "europe-west3-b", "europe-west3-c"], "price_factor": 1.15},
            "europe-west4": {"location": "Netherlands", "lat": 53.44, "lon": 6.84, "zones": ["europe-west4-a", "europe-west4-b", "europe-west4-c"], "price_factor": 1.05},
            "europe-west6": {"location": "Zurich, Switzerland", "lat": 47.37, "lon": 8.54, "zones": ["europe-west6-a", "europe-west6-b", "europe-west6-c"], "price_factor": 1.22},
            "europe-west8": {"location": "Milan, Italy", "lat": 45.46, "lon": 9.19, "zones": ["europe-west8-a", "europe-west8-b", "europe-west8-c"], "price_factor": 1.10},
            "europe-west9": {"location": "Paris, France", "lat": 48.86, "lon": 2.35, "zones": ["europe-west9-a", "europe-west9-b", "europe-west9-c"], "price_factor": 1.10},
            "europe-north1": {"location": "Finland", "lat": 60.57, "lon": 27.19, "zones": ["europe-north1-a", "europe-north1-b", "europe-north1-c"], "price_factor": 1.02},
            "europe-central2": {"location": "Warsaw, Poland", "lat": 52.23, "lon": 21.01, "zones": ["europe-central2-a", "europe-central2-b", "europe-central2-c"], "price_factor": 1.08},
            "europe-southwest1": {"location": "Madrid, Spain", "lat": 40.42, "lon": -3.70, "zones": ["europe-southwest1-a", "europe-southwest1-b", "europe-southwest1-c"], "price_factor": 1.08},
        },
    },
    "asia_pacific": {
        "label": "Asia Pacific",
        "regions": {
            "asia-east1": {"location": "Taiwan", "lat": 24.05, "lon": 120.52, "zones": ["asia-east1-a", "asia-east1-b", "asia-east1-c"], "price_factor": 1.06},
            "asia-northeast1": {"location": "Tokyo, Japan", "lat": 35.68, "lon": 139.77, "zones": ["asia-northeast1-a", "asia-northeast1-b", "asia-northeast1-c"], "price_factor": 1.15},
            "asia-northeast2": {"location": "Osaka, Japan", "lat": 34.69, "lon": 135.50, "zones": ["asia-northeast2-a", "asia-northeast2-b", "asia-northeast2-c"], "price_factor": 1.15},
            "asia-northeast3": {"location": "Seoul, South Korea", "lat": 37.57, "lon": 126.98, "zones": ["asia-northeast3-a", "asia-northeast3-b", "asia-northeast3-c"], "price_factor": 1.14},
            "asia-south1": {"location": "Mumbai, India", "lat": 19.08, "lon": 72.88, "zones": ["asia-south1-a", "asia-south1-b", "asia-south1-c"], "price_factor": 1.08},
            "asia-southeast1": {"location": "Singapore", "lat": 1.35, "lon": 103.82, "zones": ["asia-southeast1-a", "asia-southeast1-b", "asia-southeast1-c"], "price_factor": 1.08},
            "asia-southeast2": {"location": "Jakarta, Indonesia", "lat": -6.21, "lon": 106.85, "zones": ["asia-southeast2-a", "asia-southeast2-b", "asia-southeast2-c"], "price_factor": 1.10},
            "australia-southeast1": {"location": "Sydney, Australia", "lat": -33.87, "lon": 151.21, "zones": ["australia-southeast1-a", "australia-southeast1-b", "australia-southeast1-c"], "price_factor": 1.18},
        },
    },
    "south_america": {
        "label": "South America",
        "regions": {
            "southamerica-east1": {"location": "Sao Paulo, Brazil", "lat": -23.55, "lon": -46.63, "zones": ["southamerica-east1-a", "southamerica-east1-b", "southamerica-east1-c"], "price_factor": 1.25},
            "southamerica-west1": {"location": "Santiago, Chile", "lat": -33.45, "lon": -70.67, "zones": ["southamerica-west1-a", "southamerica-west1-b", "southamerica-west1-c"], "price_factor": 1.20},
        },
    },
    "middle_east": {
        "label": "Middle East",
        "regions": {
            "me-west1": {"location": "Tel Aviv, Israel", "lat": 32.09, "lon": 34.78, "zones": ["me-west1-a", "me-west1-b", "me-west1-c"], "price_factor": 1.18},
        },
    },
}


DISK_RATES_PER_GIB_MONTH: dict[str, float] = {
    "hyperdisk-balanced": 0.08,
    "pd-balanced": 0.10,
    "pd-ssd": 0.17,
    "pd-standard": 0.04,
}


def _ladder(prefix: str, counts: list[int], std_mult: float = 4.0, hc_mult: float = 2.0, hm_mult: float = 8.0) -> dict[str, tuple[int, float]]:
    out: dict[str, tuple[int, float]] = {}
    for c in counts:
        out[f"{prefix}-standard-{c}"] = (c, round(c * std_mult, 2))
        out[f"{prefix}-highcpu-{c}"] = (c, round(c * hc_mult, 2))
        out[f"{prefix}-highmem-{c}"] = (c, round(c * hm_mult, 2))
    return out


SERIES_CATALOG: dict[str, dict[str, Any]] = {
    "e2": {
        "arch": "x86_64",
        "cpu_family": "Intel/AMD Shared-Core & Standard",
        "ram_type": "ddr4",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma"],
        "quota_metric": "CPUS",
        "vcpu_rate": 0.0086,
        "ram_rate": 0.0012,
        "perf_per_vcpu": 0.72,
        "gen4": False,
        "local_ssd_mode": "none",
        "disk_types": ["pd-balanced", "pd-ssd", "pd-standard"],
        "shapes": {
            "e2-micro": (2, 1.0),
            "e2-small": (2, 2.0),
            "e2-medium": (2, 4.0),
            **_ladder("e2", [2, 4, 8, 16, 32]),
        },
    },
    "t2d": {
        "arch": "x86_64",
        "cpu_family": "AMD EPYC Milan",
        "ram_type": "ddr4",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "no_avx512"],
        "quota_metric": "T2D_CPUS",
        "vcpu_rate": 0.0110,
        "ram_rate": 0.0015,
        "perf_per_vcpu": 0.92,
        "gen4": False,
        "local_ssd_mode": "none",
        "disk_types": ["pd-balanced", "pd-ssd", "pd-standard"],
        "shapes": {f"t2d-standard-{c}": (c, float(c * 4)) for c in [1, 2, 4, 8, 16, 32, 48, 60]},
    },
    "c2d": {
        "arch": "x86_64",
        "cpu_family": "AMD EPYC Milan (Compute)",
        "ram_type": "ddr4",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "no_avx512"],
        "quota_metric": "C2D_CPUS",
        "vcpu_rate": 0.0112,
        "ram_rate": 0.0015,
        "perf_per_vcpu": 1.02,
        "gen4": False,
        "local_ssd_mode": "flag",
        "disk_types": ["pd-balanced", "pd-ssd", "pd-standard"],
        "shapes": _ladder("c2d", [2, 4, 8, 16, 32, 56]),
    },
    "n2d": {
        "arch": "x86_64",
        "cpu_family": "AMD EPYC Milan/Rome",
        "ram_type": "ddr4",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "no_avx512"],
        "quota_metric": "N2D_CPUS",
        "vcpu_rate": 0.0096,
        "ram_rate": 0.0013,
        "perf_per_vcpu": 0.94,
        "gen4": False,
        "local_ssd_mode": "flag",
        "disk_types": ["pd-balanced", "pd-ssd", "pd-standard"],
        "shapes": _ladder("n2d", [2, 4, 8, 16, 32, 48, 64]),
    },
    "c3": {
        "arch": "x86_64",
        "cpu_family": "Intel Sapphire Rapids",
        "ram_type": "ddr5",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "gfni", "avx512", "avx512f", "avx512bw", "avx512vl", "avx512dq", "avx512_vnni", "avx512_bf16", "avx512_fp16", "amx"],
        "quota_metric": "C3_CPUS",
        "vcpu_rate": 0.0135,
        "ram_rate": 0.0018,
        "perf_per_vcpu": 1.16,
        "gen4": False,
        "local_ssd_mode": "lssd_suffix",
        "lssd_kinds": ("standard",),
        "lssd_vcpus": (4, 8, 22, 44, 88, 176),
        "disk_types": ["pd-balanced", "pd-ssd", "hyperdisk-balanced"],
        "shapes": _ladder("c3", [4, 8, 22, 44]),
    },
    "c3d": {
        "arch": "x86_64",
        "cpu_family": "AMD EPYC Genoa",
        "ram_type": "ddr5",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "gfni", "avx512", "avx512f", "avx512bw", "avx512vl", "avx512dq", "avx512_vnni", "avx512_bf16"],
        "quota_metric": "C3D_CPUS",
        "vcpu_rate": 0.0130,
        "ram_rate": 0.0017,
        "perf_per_vcpu": 1.18,
        "gen4": False,
        "local_ssd_mode": "lssd_suffix",
        "lssd_kinds": ("standard", "highmem"),
        "lssd_vcpus": (8, 16, 30, 60, 90, 180, 360),
        "disk_types": ["pd-balanced", "pd-ssd", "hyperdisk-balanced"],
        "shapes": _ladder("c3d", [4, 8, 16, 30, 60]),
    },
    "n4": {
        "arch": "x86_64",
        "cpu_family": "Intel Emerald Rapids",
        "ram_type": "ddr5",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "gfni", "avx512", "avx512f", "avx512bw", "avx512vl", "avx512dq", "avx512_vnni", "avx512_bf16", "avx512_fp16", "amx"],
        "quota_metric": "N4_CPUS",
        "vcpu_rate": 0.0128,
        "ram_rate": 0.0017,
        "perf_per_vcpu": 1.15,
        "gen4": True,
        "local_ssd_mode": "none",
        "disk_types": ["hyperdisk-balanced"],
        "shapes": _ladder("n4", [2, 4, 8, 16, 32, 48, 64]),
    },
    "c4": {
        "arch": "x86_64",
        "cpu_family": "Intel Granite/Emerald Rapids",
        "ram_type": "ddr5",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "gfni", "avx512", "avx512f", "avx512bw", "avx512vl", "avx512dq", "avx512_vnni", "avx512_bf16", "avx512_fp16", "amx"],
        "quota_metric": "C4_CPUS",
        "vcpu_rate": 0.0145,
        "ram_rate": 0.0019,
        "perf_per_vcpu": 1.24,
        "gen4": True,
        "local_ssd_mode": "lssd_suffix",
        "lssd_kinds": ("standard", "highmem"),
        "lssd_vcpus": (4, 8, 16, 24, 32, 48, 96, 144, 192, 288),
        "disk_types": ["hyperdisk-balanced"],
        "shapes": _ladder("c4", [2, 4, 8, 16, 32, 48], std_mult=3.75, hc_mult=2.0, hm_mult=7.5),
    },
    "c4d": {
        "arch": "x86_64",
        "cpu_family": "AMD EPYC Turin",
        "ram_type": "ddr5",
        "isa_features": ["sse4_2", "avx", "avx2", "bmi2", "fma", "gfni", "avx512", "avx512f", "avx512bw", "avx512vl", "avx512dq", "avx512_vnni", "avx512_bf16"],
        "quota_metric": "C4D_CPUS",
        "vcpu_rate": 0.0140,
        "ram_rate": 0.0018,
        "perf_per_vcpu": 1.22,
        "gen4": True,
        "local_ssd_mode": "lssd_suffix",
        "lssd_kinds": ("standard", "highmem"),
        "lssd_vcpus": (8, 16, 32, 48, 64, 96, 192, 384),
        "disk_types": ["hyperdisk-balanced"],
        "shapes": _ladder("c4d", [2, 4, 8, 16, 32, 48, 64]),
    },
    "t2a": {
        "arch": "arm64",
        "cpu_family": "Ampere Altra Arm64",
        "ram_type": "ddr4",
        "isa_features": ["neon", "asimd", "crc32", "lse"],
        "quota_metric": "T2A_CPUS",
        "vcpu_rate": 0.0102,
        "ram_rate": 0.0014,
        "perf_per_vcpu": 0.95,
        "gen4": False,
        "local_ssd_mode": "none",
        "disk_types": ["pd-balanced", "pd-ssd", "pd-standard"],
        "shapes": {f"t2a-standard-{c}": (c, float(c * 4)) for c in [1, 2, 4, 8, 16, 32, 48]},
    },
    "n4a": {
        "arch": "arm64",
        "cpu_family": "Google Axion N4A",
        "ram_type": "ddr5",
        "isa_features": ["neon", "asimd", "sve", "sve2", "bf16", "i8mm"],
        "quota_metric": "N4A_CPUS",
        "vcpu_rate": 0.0098,
        "ram_rate": 0.0013,
        "perf_per_vcpu": 1.08,
        "gen4": True,
        "local_ssd_mode": "none",
        "disk_types": ["hyperdisk-balanced"],
        "shapes": _ladder("n4a", [2, 4, 8, 16, 32, 48, 64]),
    },
    "c4a": {
        "arch": "arm64",
        "cpu_family": "Google Axion C4A",
        "ram_type": "ddr5",
        "isa_features": ["neon", "asimd", "sve", "sve2", "bf16", "i8mm"],
        "quota_metric": "C4A_CPUS",
        "vcpu_rate": 0.0124,
        "ram_rate": 0.0016,
        "perf_per_vcpu": 1.18,
        "gen4": True,
        "local_ssd_mode": "lssd_suffix",
        "lssd_kinds": ("standard", "highmem"),
        "lssd_vcpus": (4, 8, 16, 32, 48, 64, 72),
        "disk_types": ["hyperdisk-balanced"],
        "shapes": _ladder("c4a", [1, 2, 4, 8, 16, 32, 48, 64]),
    },
}


OS_PRESETS: dict[str, dict[str, Any]] = {
    "ubuntu-2404-lts": {
        "id": "ubuntu-2404-lts",
        "label": "Ubuntu 24.04 LTS",
        "pkg_mgr": "apt",
        "min_disk_gb": 10,
        "images": {
            "x86_64": {"project": "ubuntu-os-cloud", "family": "ubuntu-2404-lts-amd64"},
            "arm64": {"project": "ubuntu-os-cloud", "family": "ubuntu-2404-lts-arm64"},
        },
    },
    "ubuntu-2204-lts": {
        "id": "ubuntu-2204-lts",
        "label": "Ubuntu 22.04 LTS",
        "pkg_mgr": "apt",
        "min_disk_gb": 10,
        "images": {
            "x86_64": {"project": "ubuntu-os-cloud", "family": "ubuntu-2204-lts"},
            "arm64": {"project": "ubuntu-os-cloud", "family": "ubuntu-2204-lts-arm64"},
        },
    },
    "debian-12": {
        "id": "debian-12",
        "label": "Debian 12 (Bookworm)",
        "pkg_mgr": "apt",
        "min_disk_gb": 10,
        "images": {
            "x86_64": {"project": "debian-cloud", "family": "debian-12"},
            "arm64": {"project": "debian-cloud", "family": "debian-12-arm64"},
        },
    },
    "rocky-9": {
        "id": "rocky-9",
        "label": "Rocky Linux 9",
        "pkg_mgr": "dnf",
        "min_disk_gb": 20,
        "images": {
            "x86_64": {"project": "rocky-linux-cloud", "family": "rocky-linux-9"},
            "arm64": {"project": "rocky-linux-cloud", "family": "rocky-linux-9-arm64"},
        },
    },
    "cos-stable": {
        "id": "cos-stable",
        "label": "Container-Optimized OS",
        "pkg_mgr": "none",
        "min_disk_gb": 10,
        "images": {
            "x86_64": {"project": "cos-cloud", "family": "cos-stable"},
            "arm64": {"project": "cos-cloud", "family": "cos-arm64-stable"},
        },
    },
}


PACKAGE_PRESETS: dict[str, dict[str, Any]] = {
    "base": {
        "label": "Base utilities",
        "packages": ["git", "curl", "jq", "htop", "tmux", "unzip", "ca-certificates"],
    },
    "rust-dev": {
        "label": "Rust toolchain dependencies",
        "packages": ["build-essential", "pkg-config", "libssl-dev", "clang", "lld", "cmake", "curl", "git"],
    },
    "rust-farm": {
        "label": "Rust build-farm daemon (mold, clang, lld, llvm, debuggers, archives, docker)",
        "packages": [
            "build-essential",
            "clang",
            "lld",
            "llvm",
            "mold",
            "cmake",
            "ninja-build",
            "pkg-config",
            "libssl-dev",
            "zlib1g-dev",
            "libbz2-dev",
            "liblzma-dev",
            "libzstd-dev",
            "libxml2-dev",
            "python3",
            "python3-venv",
            "python3-pip",
            "python3-cryptography",
            "python3-yaml",
            "git",
            "git-lfs",
            "curl",
            "wget",
            "ca-certificates",
            "rsync",
            "zstd",
            "xz-utils",
            "pigz",
            "jq",
            "file",
            "par2",
            "7zip",
            "zip",
            "unzip",
            "sysstat",
            "htop",
            "iotop",
            "strace",
            "gdb",
            "valgrind",
            "docker.io",
            "docker-buildx",
            "docker-compose-v2",
            "qemu-user-static",
            "binfmt-support",
        ],
    },
    "python-ml": {
        "label": "Python & data environment",
        "packages": ["python3", "python3-pip", "python3-venv", "git", "curl", "jq"],
    },
    "docker-host": {
        "label": "Docker engine & compose",
        "packages": ["docker.io", "docker-compose-v2", "jq", "curl", "git"],
    },
    "node-web": {
        "label": "Node.js & web tooling",
        "packages": ["nodejs", "npm", "git", "curl", "jq"],
    },
}


MACOS_RUNNERS_CATALOG: list[dict[str, Any]] = [
    {
        "provider": "macos_cloud",
        "machine_type": "tart-m2-6core",
        "series": "apple-m2",
        "arch": "arm64",
        "cpu_family": "Apple M2 (Ephemeral VM)",
        "ram_type": "lpddr5",
        "isa_features": ["neon", "asimd", "crc32", "apple_amx"],
        "vcpu": 6,
        "ram_gb": 16.0,
        "geo_area": "north_america",
        "region": "us-west-or",
        "zone": "us-west-or-1",
        "location": "Oregon / Ephemeral Cloud",
        "disk_type": "nvme-ephemeral",
        "disk_gb": 80,
        "total_hourly_usd": 0.96,
        "billing_minimum": "per-minute",
        "perf_score": 820.0,
    },
    {
        "provider": "macos_cloud",
        "machine_type": "orka-m3-8core",
        "series": "apple-m3",
        "arch": "arm64",
        "cpu_family": "Apple M3 (Orka Ephemeral VM)",
        "ram_type": "lpddr5",
        "isa_features": ["neon", "asimd", "crc32", "apple_amx"],
        "vcpu": 8,
        "ram_gb": 24.0,
        "geo_area": "north_america",
        "region": "us-east-va",
        "zone": "us-east-va-1",
        "location": "Virginia / MacStadium Orka",
        "disk_type": "nvme-ephemeral",
        "disk_gb": 100,
        "total_hourly_usd": 1.32,
        "billing_minimum": "per-minute",
        "perf_score": 1080.0,
    },
    {
        "provider": "macos_aws",
        "machine_type": "mac2-m2.metal",
        "series": "mac2",
        "arch": "arm64",
        "cpu_family": "Apple M2 (EC2 Dedicated Host)",
        "ram_type": "lpddr5",
        "isa_features": ["neon", "asimd", "crc32", "apple_amx"],
        "vcpu": 8,
        "ram_gb": 24.0,
        "geo_area": "north_america",
        "region": "us-west-2",
        "zone": "us-west-2a",
        "location": "Oregon, USA (AWS EC2 Mac)",
        "disk_type": "gp3-ebs",
        "disk_gb": 100,
        "total_hourly_usd": 1.132,
        "billing_minimum": "24h-dedicated-host",
        "perf_score": 980.0,
    },
    {
        "provider": "macos_aws",
        "machine_type": "mac2-m2pro.metal",
        "series": "mac2",
        "arch": "arm64",
        "cpu_family": "Apple M2 Pro (EC2 Dedicated Host)",
        "ram_type": "lpddr5",
        "isa_features": ["neon", "asimd", "crc32", "apple_amx"],
        "vcpu": 12,
        "ram_gb": 32.0,
        "geo_area": "north_america",
        "region": "us-east-1",
        "zone": "us-east-1a",
        "location": "Northern Virginia, USA (AWS EC2 Mac)",
        "disk_type": "gp3-ebs",
        "disk_gb": 100,
        "total_hourly_usd": 1.698,
        "billing_minimum": "24h-dedicated-host",
        "perf_score": 1440.0,
    },
]


@dataclass(frozen=True)
class SpotShapeSpec:
    """Resolved Spot VM shape pricing and hardware metadata."""

    provider: str
    machine_type: str
    series: str
    arch: str
    cpu_family: str
    ram_type: str
    isa_features: tuple[str, ...]
    quota_metric: str
    vcpu: int
    ram_gb: float
    region: str
    zone: str
    geo_area: str
    disk_type: str
    disk_gb: int
    vm_hourly_usd: float
    disk_hourly_usd: float
    total_hourly_usd: float
    estimated_run_usd: float
    perf_score: float
    value_per_dollar: float


class SpotProvider:
    """Base interface for cloud Spot instance providers."""

    provider_id: str = "base"

    def list_regions(self, geo_area: str | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    def find_deals(self, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError


def iter_regions(geo_area: str | None = None) -> list[dict[str, Any]]:
    """Return flattened region records, optionally filtered by geo_area."""
    out: list[dict[str, Any]] = []
    for area_id, area in GEO_AREAS.items():
        if geo_area and geo_area != "all" and area_id != geo_area:
            continue
        for region_id, info in area["regions"].items():
            out.append(
                {
                    "geo_area": area_id,
                    "geo_label": area["label"],
                    "region": region_id,
                    "location": info["location"],
                    "lat": info["lat"],
                    "lon": info["lon"],
                    "zones": list(info["zones"]),
                    "price_factor": float(info["price_factor"]),
                }
            )
    return out


def resolve_region_meta(region: str, zone: str | None = None) -> dict[str, Any]:
    """Return region metadata from GEO_AREAS or synthesize a valid GCE region entry."""
    for candidate in iter_regions():
        if candidate["region"] == region:
            return candidate
    if not GCE_REGION_RE.match(region):
        raise ValueError(f"Unsupported GCP region '{region}'")
    return {
        "geo_area": "custom",
        "geo_label": "Custom GCE Region",
        "region": region,
        "location": region,
        "lat": 0.0,
        "lon": 0.0,
        "zones": [zone or f"{region}-a", f"{region}-b", f"{region}-c"],
        "price_factor": 1.05,
    }


def series_for_machine_type(machine_type: str) -> str:
    """Extract the GCP machine series prefix (for example 'c4d' from 'c4d-highcpu-32')."""
    return machine_type.split("-", 1)[0].lower()


def resolve_disk_type(series: str, requested_disk_type: str | None) -> str:
    """Resolve a compatible GCE disk type for the given series."""
    meta = SERIES_CATALOG.get(series.lower())
    if not meta:
        return requested_disk_type or "pd-balanced"
    allowed = meta["disk_types"]
    if requested_disk_type and requested_disk_type in allowed:
        return requested_disk_type
    return allowed[0]


def _resolve_vcpu_ram(machine_type: str, series_meta: dict[str, Any]) -> tuple[int, float]:
    shapes = series_meta["shapes"]
    if machine_type in shapes:
        return shapes[machine_type]
    m_dyn = DYNAMIC_SHAPE_RE.match(machine_type)
    if m_dyn:
        kind = m_dyn.group(2)
        vcpu = int(m_dyn.group(3))
        if vcpu >= 1:
            mult = {"standard": 4.0, "highcpu": 2.0, "highmem": 8.0}[kind]
            if m_dyn.group(1) == "c4":
                mult = {"standard": 3.75, "highcpu": 2.0, "highmem": 7.5}[kind]
            return vcpu, round(vcpu * mult, 2)
    m_cust = CUSTOM_SHAPE_RE.match(machine_type)
    if m_cust:
        vcpu = int(m_cust.group(2))
        mem_mb = int(m_cust.group(3))
        if vcpu >= 1 and mem_mb >= 256:
            return vcpu, round(mem_mb / 1024.0, 2)
    raise ValueError(
        f"Unsupported machine_type '{machine_type}' for series '{series_for_machine_type(machine_type)}'. "
        f"Known shapes: {', '.join(sorted(shapes)[:12])}..."
    )


def resolve_shape_spec(
    machine_type: str,
    region: str = "us-central1",
    zone: str | None = None,
    disk_gb: int = 30,
    disk_type: str | None = None,
    runtime_minutes: int | None = 60,
) -> SpotShapeSpec:
    """Compute hourly and runtime cost for a concrete GCP Spot shape."""
    series = series_for_machine_type(machine_type)
    if series not in SERIES_CATALOG:
        raise ValueError(f"Unsupported GCP Spot machine series: {series}")
    series_meta = SERIES_CATALOG[series]
    vcpu, ram_gb = _resolve_vcpu_ram(machine_type, series_meta)

    region_meta = resolve_region_meta(region, zone=zone)
    resolved_zone = zone or region_meta["zones"][0]
    resolved_disk_type = resolve_disk_type(series, disk_type)
    factor = region_meta["price_factor"]

    vm_hourly = round(
        (vcpu * series_meta["vcpu_rate"] + ram_gb * series_meta["ram_rate"]) * factor,
        5,
    )
    disk_monthly_rate = DISK_RATES_PER_GIB_MONTH.get(resolved_disk_type, 0.10) * factor
    lssd_hourly = round(0.055 * factor, 5) if machine_type.endswith("-lssd") else 0.0
    disk_hourly = round((disk_gb * disk_monthly_rate) / 730.0 + lssd_hourly, 5)
    total_hourly = round(vm_hourly + disk_hourly, 5)
    ref_minutes = 60 if (runtime_minutes is None or runtime_minutes <= 0) else runtime_minutes
    estimated_run = round(total_hourly * (ref_minutes / 60.0), 5)

    burst_factor = 0.35 if machine_type == "e2-micro" else (0.55 if machine_type == "e2-small" else 1.0)
    perf_score = round(vcpu * series_meta["perf_per_vcpu"] * burst_factor * 100.0, 1)
    value_per_dollar = round(perf_score / max(total_hourly, 0.0001), 1)

    return SpotShapeSpec(
        provider="gcp",
        machine_type=machine_type,
        series=series,
        arch=series_meta["arch"],
        cpu_family=series_meta["cpu_family"],
        ram_type=series_meta["ram_type"],
        isa_features=tuple(series_meta["isa_features"]),
        quota_metric=series_meta["quota_metric"],
        vcpu=vcpu,
        ram_gb=ram_gb,
        region=region,
        zone=resolved_zone,
        geo_area=region_meta["geo_area"],
        disk_type=resolved_disk_type,
        disk_gb=disk_gb,
        vm_hourly_usd=vm_hourly,
        disk_hourly_usd=disk_hourly,
        total_hourly_usd=total_hourly,
        estimated_run_usd=estimated_run,
        perf_score=perf_score,
        value_per_dollar=value_per_dollar,
    )


def resolve_os_image(os_preset: str, arch: str) -> dict[str, str]:
    """Return GCP image project, family, and package manager for an OS preset + arch."""
    preset = OS_PRESETS.get(os_preset)
    if not preset:
        raise ValueError(f"Unknown OS preset '{os_preset}'. Available: {', '.join(sorted(OS_PRESETS))}")
    if arch not in preset["images"]:
        raise ValueError(f"OS preset '{os_preset}' does not support architecture '{arch}'")
    img = preset["images"][arch]
    return {
        "os_preset": os_preset,
        "label": preset["label"],
        "pkg_mgr": preset["pkg_mgr"],
        "image_project": img["project"],
        "image_family": img["family"],
        "min_disk_gb": str(preset["min_disk_gb"]),
    }


def normalize_arch(arch: str | None) -> str:
    """Normalize architecture aliases (x86/amd64/x64 -> x86_64, arm/aarch64 -> arm64)."""
    val = str(arch or "").strip().lower()
    if not val or val == "all":
        return "all"
    if val in {"x86", "amd64", "x64", "x86_64"}:
        return "x86_64"
    if val in {"arm", "aarch64", "arm64"}:
        return "arm64"
    return val


def normalize_isa_name(name: str) -> str:
    """Normalize ISA feature aliases such as 'avx-512' or 'AVX_512' -> 'avx512'."""
    val = re.sub(r"[\s-]+", "_", str(name or "").strip().lower())
    if val == "avx_512":
        return "avx512"
    if val == "no_avx_512":
        return "no_avx512"
    return val


def resolve_instance_requirements(requirements: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve declarative host and per-runner capacity requirements into effective filters."""
    req = dict(requirements or {})
    arch = normalize_arch(req.get("arch"))
    required_isa = [normalize_isa_name(x) for x in (req.get("required_isa") or []) if str(x).strip()]
    excluded_isa = [normalize_isa_name(x) for x in (req.get("excluded_isa") or []) if str(x).strip()]

    per_vcpu = int(req.get("min_vcpu_per_runner") or 0)
    per_ram = float(req.get("min_ram_gb_per_runner") or 0.0)
    raw_rc = req.get("runner_count")
    explicit_rc = int(raw_rc) if (raw_rc is not None and str(raw_rc).lower() != "auto" and int(raw_rc) > 0) else None

    min_vcpu = max(1, int(req.get("min_vcpu") or 1))
    min_ram_gb = max(1.0, float(req.get("min_ram_gb") or 1.0))

    if explicit_rc is not None:
        if per_vcpu > 0:
            min_vcpu = max(min_vcpu, explicit_rc * per_vcpu)
        if per_ram > 0:
            min_ram_gb = max(min_ram_gb, explicit_rc * per_ram)
    else:
        if per_vcpu > 0:
            min_vcpu = max(min_vcpu, per_vcpu)
        if per_ram > 0:
            if per_vcpu > 0:
                implied_runners = max(1, min_vcpu // per_vcpu)
                min_ram_gb = max(min_ram_gb, implied_runners * per_ram)
            else:
                min_ram_gb = max(min_ram_gb, per_ram)

    max_vcpu = int(req["max_vcpu"]) if req.get("max_vcpu") is not None else None
    min_disk_gb = int(req["min_disk_gb"]) if req.get("min_disk_gb") is not None else None

    return {
        "arch": arch,
        "required_isa": required_isa,
        "excluded_isa": excluded_isa,
        "min_vcpu": min_vcpu,
        "max_vcpu": max_vcpu,
        "min_ram_gb": min_ram_gb,
        "ram_type": str(req.get("ram_type")).lower() if req.get("ram_type") else None,
        "series_filter": [str(s).lower() for s in (req.get("series_filter") or []) if str(s).strip()] or None,
        "disk_type": str(req["disk_type"]) if req.get("disk_type") else None,
        "min_disk_gb": min_disk_gb,
        "geo_area": str(req.get("geo_area") or "all"),
        "region": str(req["region"]) if req.get("region") else None,
        "max_hourly_usd": float(req["max_hourly_usd"]) if req.get("max_hourly_usd") is not None else None,
        "sort_by": str(req.get("sort_by") or "value"),
        "runner_count": explicit_rc if explicit_rc is not None else ("auto" if str(raw_rc).lower() == "auto" else None),
        "min_vcpu_per_runner": per_vcpu if per_vcpu > 0 else None,
        "min_ram_gb_per_runner": per_ram if per_ram > 0 else None,
    }


def compute_runner_capacity(vcpu: int, ram_gb: float, requirements: dict[str, Any] | None) -> int:
    """Compute how many GitHub runners fit on a host given per-runner vCPU and RAM minimums."""
    resolved = resolve_instance_requirements(requirements)
    rc = resolved.get("runner_count")
    if isinstance(rc, int) and rc > 0:
        return rc
    per_vcpu = resolved.get("min_vcpu_per_runner") or 0
    per_ram = resolved.get("min_ram_gb_per_runner") or 0.0
    caps: list[int] = []
    if per_vcpu > 0:
        caps.append(int(vcpu) // int(per_vcpu))
    if per_ram > 0:
        caps.append(int(float(ram_gb) // float(per_ram)))
    return max(1, min(caps)) if caps else 1


def validate_shape_against_requirements(spec: SpotShapeSpec, requirements: dict[str, Any]) -> None:
    """Validate a concrete SpotShapeSpec against declarative instance_requirements."""
    res = resolve_instance_requirements(requirements)
    errors: list[str] = []
    if res["arch"] != "all" and spec.arch != res["arch"]:
        errors.append(f"arch={spec.arch} does not match required arch={res['arch']}")
    if spec.vcpu < res["min_vcpu"]:
        errors.append(f"vcpu={spec.vcpu} < required min_vcpu={res['min_vcpu']}")
    if res["max_vcpu"] is not None and spec.vcpu > res["max_vcpu"]:
        errors.append(f"vcpu={spec.vcpu} > max_vcpu={res['max_vcpu']}")
    if spec.ram_gb < res["min_ram_gb"]:
        errors.append(f"ram_gb={spec.ram_gb} < required min_ram_gb={res['min_ram_gb']}")
    if res["ram_type"] and res["ram_type"] != "all" and spec.ram_type != res["ram_type"]:
        errors.append(f"ram_type={spec.ram_type} != {res['ram_type']}")
    isa_set = {normalize_isa_name(f) for f in spec.isa_features}
    missing_isa = [f for f in res["required_isa"] if f not in isa_set]
    if missing_isa:
        errors.append(f"missing required_isa={missing_isa} (shape has {sorted(isa_set)})")
    forbidden_isa = [f for f in res["excluded_isa"] if f in isa_set]
    if forbidden_isa:
        errors.append(f"has excluded_isa={forbidden_isa}")
    if res["series_filter"] and spec.series.lower() not in res["series_filter"]:
        errors.append(f"series={spec.series} not in {res['series_filter']}")
    if res["disk_type"] and spec.disk_type != res["disk_type"]:
        errors.append(f"disk_type={spec.disk_type} != {res['disk_type']}")
    if res["min_disk_gb"] is not None and spec.disk_gb < res["min_disk_gb"]:
        errors.append(f"disk_gb={spec.disk_gb} < min_disk_gb={res['min_disk_gb']}")
    if errors:
        raise ValueError(
            f"Shape '{spec.machine_type}' does not satisfy instance_requirements: {'; '.join(errors)}"
        )


def resolve_local_ssd_plan(
    machine_type: str,
    *,
    scratch_disk_gb: int = 100,
    force_scratch_fallback: bool = False,
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    """Resolve GCE Local NVMe SSD attachment mode (-lssd shape, --local-ssd flag, or auto-deleted scratch disk)."""
    series = series_for_machine_type(machine_type)
    series_meta = SERIES_CATALOG.get(series, {})
    allowed_disks = series_meta.get("disk_types") or []
    scratch_type = "hyperdisk-balanced" if allowed_disks == ["hyperdisk-balanced"] else "pd-ssd"
    scratch_gb = max(10, min(4096, int(scratch_disk_gb)))

    if force_scratch_fallback:
        base_mt = machine_type[:-5] if machine_type.endswith("-lssd") else machine_type
        return {
            "mode": "scratch_disk",
            "original_machine_type": machine_type,
            "resolved_machine_type": base_mt,
            "disk_type": scratch_type,
            "disk_gb": scratch_gb,
            "device_hint": "/dev/disk/by-id/google-sccache-scratch",
            "auto_delete": True,
            "fallback_reason": fallback_reason or "Local SSD unavailable in target zone/shape",
        }

    if machine_type.endswith("-lssd"):
        return {
            "mode": "lssd_shape",
            "original_machine_type": machine_type,
            "resolved_machine_type": machine_type,
            "disk_type": "local-ssd",
            "disk_gb": 375,
            "device_hint": "/dev/disk/by-id/google-local-nvme-ssd-0",
            "auto_delete": True,
            "fallback_reason": None,
        }

    local_ssd_mode = str(series_meta.get("local_ssd_mode") or "none")
    if local_ssd_mode == "lssd_suffix":
        m = DYNAMIC_SHAPE_RE.match(machine_type)
        lssd_kinds = tuple(series_meta.get("lssd_kinds") or ())
        lssd_vcpus = tuple(series_meta.get("lssd_vcpus") or ())
        if m and m.group(2) in lssd_kinds and int(m.group(3)) in lssd_vcpus:
            return {
                "mode": "lssd_shape",
                "original_machine_type": machine_type,
                "resolved_machine_type": f"{machine_type}-lssd",
                "disk_type": "local-ssd",
                "disk_gb": 375,
                "device_hint": "/dev/disk/by-id/google-local-nvme-ssd-0",
                "auto_delete": True,
                "fallback_reason": None,
            }
        return {
            "mode": "scratch_disk",
            "original_machine_type": machine_type,
            "resolved_machine_type": machine_type,
            "disk_type": scratch_type,
            "disk_gb": scratch_gb,
            "device_hint": "/dev/disk/by-id/google-sccache-scratch",
            "auto_delete": True,
            "fallback_reason": f"Shape '{machine_type}' has no GCE -lssd variant; using auto-deleted {scratch_type} scratch disk",
        }

    if local_ssd_mode == "flag":
        return {
            "mode": "local_ssd_flag",
            "original_machine_type": machine_type,
            "resolved_machine_type": machine_type,
            "disk_type": "local-ssd",
            "disk_gb": 375,
            "device_hint": "/dev/disk/by-id/google-local-nvme-ssd-0",
            "auto_delete": True,
            "fallback_reason": None,
        }

    return {
        "mode": "scratch_disk",
        "original_machine_type": machine_type,
        "resolved_machine_type": machine_type,
        "disk_type": scratch_type,
        "disk_gb": scratch_gb,
        "device_hint": "/dev/disk/by-id/google-sccache-scratch",
        "auto_delete": True,
        "fallback_reason": f"Series '{series}' does not support GCE Local SSD; using auto-deleted {scratch_type} scratch disk",
    }


def select_deal_for_requirements(
    requirements: dict[str, Any],
    *,
    disk_gb: int = 20,
    runtime_minutes: int | None = 60,
    remaining_budget_usd: float | None = None,
    prefer_local_ssd: bool = False,
) -> dict[str, Any]:
    """Select the best-ranked GCP Spot deal satisfying declarative instance_requirements."""
    res = resolve_instance_requirements(requirements)
    eff_disk_gb = max(int(disk_gb), int(res["min_disk_gb"] or 0))
    ranked = rank_spot_deals(
        provider="gcp",
        disk_gb=eff_disk_gb,
        runtime_minutes=runtime_minutes,
        remaining_budget_usd=remaining_budget_usd,
        instance_requirements=requirements,
        limit=50 if prefer_local_ssd else 1,
    )
    deals = ranked.get("deals") or []
    if not deals:
        raise ValueError(f"No GCP Spot shape matches instance_requirements: {res}")
    if prefer_local_ssd:
        for deal in deals:
            if resolve_local_ssd_plan(str(deal["machine_type"]))["mode"] in {"lssd_shape", "local_ssd_flag"}:
                return deal
    return deals[0]


def rank_spot_deals(
    *,
    provider: str = "gcp",
    arch: str = "all",
    geo_area: str = "all",
    region: str | None = None,
    min_vcpu: int = 1,
    max_vcpu: int | None = None,
    min_ram_gb: float = 1.0,
    disk_gb: int = 30,
    disk_type: str | None = None,
    series_filter: list[str] | None = None,
    required_isa: list[str] | None = None,
    excluded_isa: list[str] | None = None,
    ram_type: str | None = None,
    max_hourly_usd: float | None = None,
    runtime_minutes: int | None = 60,
    remaining_budget_usd: float | None = None,
    sort_by: str = "value",
    limit: int = 20,
    instance_requirements: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Find and rank GCP Spot VM deals matching workload, ISA, RAM, per-runner capacity, and budget constraints."""
    eff_req = resolve_instance_requirements(instance_requirements) if instance_requirements else None
    if eff_req:
        arch = eff_req["arch"]
        if eff_req["geo_area"] != "all":
            geo_area = eff_req["geo_area"]
        if eff_req["region"]:
            region = eff_req["region"]
        min_vcpu = max(min_vcpu, eff_req["min_vcpu"])
        if eff_req["max_vcpu"] is not None:
            max_vcpu = eff_req["max_vcpu"]
        min_ram_gb = max(min_ram_gb, eff_req["min_ram_gb"])
        if eff_req["disk_type"]:
            disk_type = eff_req["disk_type"]
        if eff_req["min_disk_gb"] is not None:
            disk_gb = max(disk_gb, eff_req["min_disk_gb"])
        if eff_req["series_filter"]:
            series_filter = eff_req["series_filter"]
        if eff_req["required_isa"]:
            required_isa = eff_req["required_isa"]
        if eff_req["excluded_isa"]:
            excluded_isa = eff_req["excluded_isa"]
        if eff_req["ram_type"]:
            ram_type = eff_req["ram_type"]
        if eff_req["max_hourly_usd"] is not None:
            max_hourly_usd = eff_req["max_hourly_usd"]
        if instance_requirements.get("sort_by"):
            sort_by = eff_req["sort_by"]
    else:
        arch = normalize_arch(arch)
        required_isa = [normalize_isa_name(x) for x in (required_isa or []) if str(x).strip()] or None
        excluded_isa = [normalize_isa_name(x) for x in (excluded_isa or []) if str(x).strip()] or None
    if provider in {"macos_aws", "macos_cloud"}:
        ref_minutes = 60 if (runtime_minutes is None or runtime_minutes <= 0) else int(runtime_minutes)
        mac_deals: list[dict[str, Any]] = []
        for item in MACOS_RUNNERS_CATALOG:
            if item["provider"] != provider:
                continue
            if item["vcpu"] < min_vcpu or item["ram_gb"] < min_ram_gb:
                continue
            if max_vcpu is not None and item["vcpu"] > max_vcpu:
                continue
            hourly = float(item["total_hourly_usd"])
            if max_hourly_usd is not None and hourly > max_hourly_usd:
                continue
            est = round(hourly * (ref_minutes / 60.0), 4)
            mac_deals.append(
                {
                    **item,
                    "vm_hourly_usd": hourly,
                    "disk_hourly_usd": 0.0,
                    "estimated_run_usd": est,
                    "runtime_minutes": ref_minutes,
                    "lifecycle": "ephemeral" if provider == "macos_cloud" else "24h_host",
                    "value_per_dollar": round(float(item["perf_score"]) / max(hourly, 0.0001), 1),
                }
            )
        mac_deals.sort(key=lambda d: (-d["value_per_dollar"], d["total_hourly_usd"]))
        return {
            "provider": provider,
            "status": "available_preview",
            "total_matches": len(mac_deals),
            "deals": mac_deals[: max(1, min(limit, 50))],
            "notes": PROVIDERS[provider]["notes"],
        }

    if provider != "gcp":
        meta = PROVIDERS.get(provider)
        if not meta:
            raise ValueError(f"Unknown provider '{provider}'")
        return {
            "provider": provider,
            "status": meta["status"],
            "deals": [],
            "message": f"Provider '{provider}' is on the roadmap ({meta.get('notes', '')}). Use 'gcp', 'macos_cloud', or 'macos_aws'.",
        }

    if region:
        regions = [resolve_region_meta(region)]
    else:
        regions = iter_regions(geo_area=geo_area)

    allowed_series = {s.lower() for s in series_filter} if series_filter else None
    req_isa = {f.lower() for f in required_isa} if required_isa else set()
    exc_isa = {f.lower() for f in excluded_isa} if excluded_isa else set()
    lifecycle = "watchdog" if (runtime_minutes is None or runtime_minutes <= 0) else "ttl"
    ref_minutes = 60 if lifecycle == "watchdog" else int(runtime_minutes)

    candidates: list[dict[str, Any]] = []
    for reg in regions:
        for series, series_meta in SERIES_CATALOG.items():
            if arch != "all" and series_meta["arch"] != arch:
                continue
            if allowed_series and series not in allowed_series:
                continue
            if ram_type and ram_type != "all" and series_meta["ram_type"] != ram_type:
                continue
            isa_set = {f.lower() for f in series_meta["isa_features"]}
            if req_isa and not req_isa.issubset(isa_set):
                continue
            if exc_isa and exc_isa.intersection(isa_set):
                continue

            for machine_type, (vcpu, ram_gb) in series_meta["shapes"].items():
                if vcpu < min_vcpu or ram_gb < min_ram_gb:
                    continue
                if max_vcpu is not None and vcpu > max_vcpu:
                    continue
                spec = resolve_shape_spec(
                    machine_type=machine_type,
                    region=reg["region"],
                    zone=reg["zones"][0],
                    disk_gb=disk_gb,
                    disk_type=disk_type,
                    runtime_minutes=ref_minutes,
                )
                if max_hourly_usd is not None and spec.total_hourly_usd > max_hourly_usd:
                    continue
                if remaining_budget_usd is not None and spec.estimated_run_usd > remaining_budget_usd:
                    continue
                if eff_req and (eff_req.get("min_vcpu_per_runner") or eff_req.get("min_ram_gb_per_runner")):
                    rcap = compute_runner_capacity(spec.vcpu, spec.ram_gb, eff_req)
                    if eff_req.get("min_vcpu_per_runner") and spec.vcpu < rcap * eff_req["min_vcpu_per_runner"]:
                        continue
                    if eff_req.get("min_ram_gb_per_runner") and spec.ram_gb < rcap * eff_req["min_ram_gb_per_runner"]:
                        continue
                else:
                    rcap = None
                deal_row: dict[str, Any] = {
                    "provider": spec.provider,
                    "machine_type": spec.machine_type,
                    "series": spec.series,
                    "arch": spec.arch,
                    "cpu_family": spec.cpu_family,
                    "ram_type": spec.ram_type,
                    "isa_features": list(spec.isa_features),
                    "quota_metric": spec.quota_metric,
                    "vcpu": spec.vcpu,
                    "ram_gb": spec.ram_gb,
                    "geo_area": spec.geo_area,
                    "region": spec.region,
                    "zone": spec.zone,
                    "location": reg["location"],
                    "disk_type": spec.disk_type,
                    "disk_gb": spec.disk_gb,
                    "vm_hourly_usd": spec.vm_hourly_usd,
                    "disk_hourly_usd": spec.disk_hourly_usd,
                    "total_hourly_usd": spec.total_hourly_usd,
                    "estimated_run_usd": spec.estimated_run_usd,
                    "runtime_minutes": ref_minutes,
                    "lifecycle": lifecycle,
                    "perf_score": spec.perf_score,
                    "value_per_dollar": spec.value_per_dollar,
                }
                if rcap is not None:
                    deal_row["runner_capacity"] = rcap
                candidates.append(deal_row)

    if sort_by == "cheapest":
        candidates.sort(key=lambda d: (d["total_hourly_usd"], -d["perf_score"], d["region"], d["machine_type"]))
    elif sort_by == "performance":
        candidates.sort(key=lambda d: (-d["perf_score"], d["total_hourly_usd"], d["region"]))
    else:
        candidates.sort(key=lambda d: (-d["value_per_dollar"], d["total_hourly_usd"], d["region"]))

    return {
        "provider": "gcp",
        "status": "active",
        "filters": {
            "arch": arch,
            "geo_area": geo_area,
            "region": region,
            "min_vcpu": min_vcpu,
            "max_vcpu": max_vcpu,
            "min_ram_gb": min_ram_gb,
            "disk_gb": disk_gb,
            "disk_type": disk_type or "auto",
            "series_filter": series_filter,
            "required_isa": required_isa,
            "excluded_isa": excluded_isa,
            "ram_type": ram_type,
            "max_hourly_usd": max_hourly_usd,
            "runtime_minutes": runtime_minutes,
            "remaining_budget_usd": remaining_budget_usd,
            "sort_by": sort_by,
        },
        "total_matches": len(candidates),
        "deals": candidates[: max(1, min(limit, 100))],
    }


class GcpSpotProvider(SpotProvider):
    """Active GCP Spot provider implementation."""

    provider_id = "gcp"

    def list_regions(self, geo_area: str | None = None) -> list[dict[str, Any]]:
        return iter_regions(geo_area=geo_area)

    def find_deals(self, **kwargs: Any) -> dict[str, Any]:
        return rank_spot_deals(provider="gcp", **kwargs)
