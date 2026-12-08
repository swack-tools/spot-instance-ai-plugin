"""Tests for building, validating, and serving the static documentation site locally."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_hygiene  # noqa: E402


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        return


class SiteTests(unittest.TestCase):
    def test_static_site_builds_validates_and_serves_locally(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            build_res = subprocess.run(
                [sys.executable, "-B", str(ROOT / "site" / "build.py"), str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)

            check_res = subprocess.run(
                [sys.executable, "-B", str(ROOT / "site" / "check.py"), str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(check_res.returncode, 0, check_res.stderr or check_res.stdout)

            findings = check_hygiene.scan_repository(out)
            self.assertEqual(findings, [], f"Built site hygiene findings: {findings}")

            handler = partial(QuietHandler, directory=str(out))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                paths = [
                    "/index.html",
                    "/ui-tour.html",
                    "/install.html",
                    "/workflows.html",
                    "/reference.html",
                    "/assets/style.css",
                    "/assets/site.js",
                    "/assets/favicon.svg",
                    "/assets/screenshots/01-regional-fleet-topology.png",
                    "/assets/screenshots/02-runner-pools-and-leases.png",
                    "/assets/screenshots/03-dedicated-builders-modal.png",
                    "/assets/screenshots/04-spot-shape-qualifier.png",
                    "/assets/screenshots/05-oom-and-scaling-guard.png",
                    "/assets/screenshots/06-spend-and-settings.png",
                ]
                for rel in paths:
                    with urllib.request.urlopen(base + rel, timeout=5) as resp:
                        self.assertEqual(resp.status, 200, rel)
                        data = resp.read()
                        self.assertGreater(len(data), 100, rel)
            finally:
                server.shutdown()
                server.server_close()

    def test_site_js_syntax(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        res = subprocess.run(
            [node, "--check", str(ROOT / "site" / "assets" / "site.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)


if __name__ == "__main__":
    unittest.main()
