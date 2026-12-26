"""Exercise private, project-scoped installers without creating instances."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/spot-instance/scripts"))
import spot_gcp


class StartupHooks(unittest.TestCase):
    def test_private_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "boot/sample-project"
            folder.mkdir(parents=True)
            (folder / "required.txt").write_text("worker-a\nworker-b\n")
            with patch.object(spot_gcp, "__file__", str(root / "spot_gcp.py")), patch.object(
                Path, "home", return_value=root / "empty"
            ):
                for name in ("worker-a", "worker-b"):
                    with self.assertRaisesRegex(ValueError, "missing"):
                        spot_gcp._boot_hook("sample-project", name)
                    hook = folder / (name + ".sh")
                    hook.write_text("false\n")
                    hook.chmod(0o600)
                    self.assertEqual(spot_gcp._boot_hook("sample-project", name), "false\n")
                    self.assertEqual(spot_gcp._boot_hook("another-project", name), "")
                    hook.write_text("")
                    with self.assertRaisesRegex(ValueError, "invalid"):
                        spot_gcp._boot_hook("sample-project", name)
                self.assertEqual(spot_gcp._boot_hook("sample-project", "other"), "")

    def test_gate(self):
        for code, expected in [("false", 1), ("true", 0), ("read -r unused || :\nfalse", 1), ("cat <<'END'\nSPOT_PRE_READY_EOF\nEND", 0)]:
            script = spot_gcp.build_startup_script(
                build_farm_config={"tmpfs_build_dir": "/mnt/build"}, pre_ready_script=code
            )
            begin = script.index("bash -e /dev/fd/3 </dev/null 3<<'SPOT_PRE_READY_EOF")
            self.assertLess(script.index("mount -t tmpfs"), begin)
            self.assertLess(begin, script.index('> "$BUILD_HOME/.farm-ready"'))
            end = script.index("\nSPOT_PRE_READY_EOF", begin + len(script[begin:].splitlines()[0]) + len(code))
            block = script[begin:script.index("\n", end + 1)]
            result = subprocess.run(["bash"], input="logger(){ :; }\n" + block + "\nexit 0\n",
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, expected, result.stderr)

    def test_rustup_toolchain_install_omits_quiet_flag(self):
        script = spot_gcp.build_startup_script(
            build_farm_config={"rust_toolchain": "1.100.0", "extra_toolchains": ["stable", "nightly"]}
        )
        self.assertIn('rustup toolchain install --profile minimal "$tc"', script)
        self.assertNotIn("rustup toolchain install -q", script)
