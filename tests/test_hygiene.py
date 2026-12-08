"""Tests for repository hygiene scanner."""

from __future__ import annotations

import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_hygiene  # noqa: E402


class HygieneTests(unittest.TestCase):
    def test_repository_is_clean(self) -> None:
        findings = check_hygiene.scan_repository(ROOT)
        self.assertEqual(findings, [], f"Hygiene findings: {findings}")

    def test_scanner_catches_leaks(self) -> None:
        bad = (
            "path=/" + "Users/example/work\n"
            + "host=" + "m4" + "air\n"
            + "proj=" + "oxi" + "dex\n"
            + "gcp=" + "home" + "lab-999999\n"
            + "user=" + "allen." + "swackhamer\n"
            + "email=test@" + "gm" + "ail.com\n"
            + "vm=" + "rusty" + "get-arm-a\n"
        )
        findings = check_hygiene.scan_text(bad, "sample.txt")
        self.assertEqual(len(findings), 7)


if __name__ == "__main__":
    unittest.main()
