#!/usr/bin/env python3
"""Scan the repository for workstation paths, hostnames, project leaks, or secrets."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {".git", "node_modules", ".vale", "dist", "__pycache__"}
SKIP_FILES = {"package-lock.json", "check_hygiene.py"}

FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("workstation_user_path", re.compile(r"/Users/[A-Za-z0-9._-]+")),
    ("workstation_home_path", re.compile(r"/home/[A-Za-z0-9._-]+")),
    ("file_uri_user_path", re.compile(r"file:///Users/|file:///home/")),
    ("local_hostname", re.compile(r"\b(?:m4air|m5air)\b", re.IGNORECASE)),
    ("internal_project_name", re.compile(r"\boxidex\b", re.IGNORECASE)),
    ("github_token", re.compile(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{15,}")),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----")),
    ("gcp_project_id", re.compile(r"\bhomelab-\d+\b", re.IGNORECASE)),
    ("personal_identifier", re.compile(r"\ballen\.swackhamer\b", re.IGNORECASE)),
    ("personal_gmail", re.compile(r"[A-Za-z0-9._%+-]+@gmail\.com", re.IGNORECASE)),
    ("existing_vm_name", re.compile(r"\brustyget\b", re.IGNORECASE)),
]


def scan_text(text: str, rel_path: str) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for label, pattern in FORBIDDEN_PATTERNS:
            if pattern.search(line):
                findings.append(f"{rel_path}:{lineno}: forbidden {label}")
    return findings


def scan_repository(root: Path = ROOT) -> list[str]:
    findings: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.name in SKIP_FILES:
            continue
        if path.suffix in {".png", ".zip", ".gz", ".plugin", ".mcpb", ".wasm"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        findings.extend(scan_text(text, rel.as_posix()))
    return findings


def main() -> int:
    findings = scan_repository(ROOT)
    if findings:
        print("\n".join(findings), file=sys.stderr)
        return 1
    print("OK: repository hygiene check passed (0 environment or secret leaks).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
