"""Tests for deterministic 6-client release packaging."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import package_release  # noqa: E402


class PackagingTests(unittest.TestCase):
    def test_deterministic_builds_for_all_clients(self) -> None:
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            c1 = package_release.build_release(Path(d1))
            c2 = package_release.build_release(Path(d2))
            self.assertEqual(c1, c2)
            expected = {
                "spot-instance-agy-cli.zip",
                "spot-instance-agy-desktop.plugin",
                "spot-instance-1.0.0.tar.gz",
                "spot-instance-claude-cli.zip",
                "spot-instance-claude-desktop.zip",
                "spot-instance-claude-desktop.mcpb",
                "spot-instance-codex-cli.zip",
                "spot-instance-codex-desktop.zip",
            }
            self.assertEqual(set(c1.keys()), expected)

            with zipfile.ZipFile(Path(d1) / "spot-instance-agy-cli.zip") as zf:
                names = set(zf.namelist())
                self.assertIn("plugin.json", names)
                self.assertIn("mcp_config.json", names)
                self.assertIn("hooks.json", names)
                self.assertNotIn(".mcp.json", names)

            with zipfile.ZipFile(Path(d1) / "spot-instance-claude-desktop.mcpb") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("scripts/spot_mcp_server.py", names)
                self.assertIn("assets/dashboard.html", names)

            with zipfile.ZipFile(Path(d1) / "spot-instance-codex-desktop.zip") as zf:
                names = set(zf.namelist())
                self.assertIn(".codex-plugin/plugin.json", names)
                self.assertIn(".mcp.json", names)
                self.assertNotIn(".agents/plugins/marketplace.json", names)

    def test_prerelease_version_override(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            checksums = package_release.build_release(Path(d), version_override="1.0.0-nightly.1")
            self.assertIn("spot-instance-1.0.0-nightly.1.tar.gz", checksums)
            self.assertNotIn("spot-instance-1.0.0.tar.gz", checksums)

            with zipfile.ZipFile(Path(d) / "spot-instance-claude-desktop.mcpb") as zf:
                mcpb_manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertEqual(mcpb_manifest["version"], "1.0.0-nightly.1")


if __name__ == "__main__":
    unittest.main()
