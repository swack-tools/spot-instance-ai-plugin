#!/usr/bin/env python3
"""Verify workflow-generated packages across Antigravity, Claude, and Codex (CLI & Desktop)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _check_sha256sums(dist_dir: Path) -> None:
    sums_file = dist_dir / "SHA256SUMS"
    assert sums_file.is_file(), f"Missing {sums_file}"
    for line in sums_file.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, name = line.split(None, 1)
        actual = hashlib.sha256((dist_dir / name).read_bytes()).hexdigest()
        assert actual == expected, f"Checksum mismatch for {name}: {actual} != {expected}"
    print("[PASS] SHA256SUMS verified")


def _run(cmd: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None, timeout: int = 90) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
    return res


def _verify_antigravity(dist_dir: Path) -> None:
    _run(["agy", "plugin", "validate", "--strict", str(dist_dir / "spot-instance-agy-cli.zip")])
    print("[PASS] Antigravity strict .zip validation passed for spot-instance-agy-cli.zip")
    for pkg in ("spot-instance-agy-cli.zip", "spot-instance-agy-desktop.plugin"):
        path = dist_dir / pkg
        assert path.is_file(), f"Missing {path}"
        with tempfile.TemporaryDirectory(prefix="agy-val-") as tmp:
            extract_dir = Path(tmp) / "spot-instance"
            with zipfile.ZipFile(path) as zf:
                zf.extractall(extract_dir)
            _run(["agy", "plugin", "validate", "--strict", str(extract_dir)])
        print(f"[PASS] Antigravity strict directory validation passed for {pkg}")


def _verify_mcp_app_js_runtime(dist_dir: Path) -> None:
    plugin_pkg = dist_dir / "spot-instance-agy-desktop.plugin"
    with zipfile.ZipFile(plugin_pkg) as zf:
        html = zf.read("assets/dashboard.html").decode("utf-8")
    assert "<script>" in html and "</script>" in html, "dashboard.html missing <script> block"
    bundle_js = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]

    harness = """import fs from 'node:fs';
import vm from 'node:vm';

const code = fs.readFileSync(process.argv[2], 'utf8');
const sent = [];
let onMsg = null;
const appEl = { innerHTML: '' };
const docEl = { style: { setProperty() {}, height: '' }, setAttribute() {}, getBoundingClientRect: () => ({ height: 420 }) };
const sandbox = {
  console, setTimeout, clearTimeout,
  ResizeObserver: class { observe() {} disconnect() {} },
  requestAnimationFrame: (fn) => setTimeout(fn, 1),
  URL, URLSearchParams, TextEncoder, TextDecoder, structuredClone,
  location: new URL('https://spot.ai.swacktech.com/app.html'),
  window: null,
  document: { documentElement: docEl, body: {}, getElementById: (id) => (id === 'app' ? appEl : null), addEventListener: () => {} },
};
sandbox.window = {
  innerWidth: 420,
  location: new URL('https://spot.ai.swacktech.com/app.html'),
  addEventListener: (ev, fn) => { if (ev === 'message') onMsg = fn; },
  removeEventListener: () => {},
  parent: {
    postMessage: (msg) => {
      sent.push(msg);
      if (msg.method === 'ui/initialize') {
        setTimeout(() => {
          onMsg?.({
            source: sandbox.window.parent,
            data: {
              jsonrpc: '2.0', id: msg.id,
              result: {
                protocolVersion: '2026-01-26',
                hostInfo: { name: 'TestHost', version: '1.0' },
                hostCapabilities: { serverTools: {}, message: {}, updateModelContext: {}, openLinks: {} },
                hostContext: { theme: 'dark', styles: { variables: { '--color-background-primary': '#0f172a' } } },
              },
            },
          });
          setTimeout(() => {
            onMsg?.({
              source: sandbox.window.parent,
              data: {
                jsonrpc: '2.0',
                method: 'ui/notifications/tool-result',
                params: {
                  structuredContent: {
                    connection_mode: 'live',
                    fleet: { running_vms: 4, busy_runners: 3, registered_runners: 8, queued_jobs: 1, dedicated_builders: 1 },
                    budget: { hourly_usd: 1.25, monthly_usd: 360, max_hourly_usd: 6.0, include_disk_and_tax: true },
                    health: { status: 'ok', reconciler_ticks: 77, snapshot_age_seconds: 9 },
                  },
                },
              },
            });
          }, 10);
        }, 5);
      }
    },
  },
};
sandbox.globalThis = sandbox;
sandbox.self = sandbox.window;
vm.runInNewContext(code, sandbox);
await new Promise((r) => setTimeout(r, 90));
const methods = sent.map((m) => m.method);
if (!methods.includes('ui/initialize') || !methods.includes('ui/notifications/initialized')) {
  throw new Error('Missing MCP App handshake: ' + JSON.stringify(methods));
}
if (!appEl.innerHTML.includes('$1.25/hr') || !appEl.innerHTML.includes('Live GCP') || !appEl.innerHTML.includes('Active VMs: 4')) {
  throw new Error('Rendered DOM missing KPI output');
}
console.log('[PASS] MCP App JS runtime handshake + DOM rendering verified:', JSON.stringify(methods));
process.exit(0);
"""
    with tempfile.TemporaryDirectory(prefix="mcp-js-") as tmp:
        bundle_path = Path(tmp) / "bundle.js"
        harness_path = Path(tmp) / "harness.mjs"
        bundle_path.write_text(bundle_js, encoding="utf-8")
        harness_path.write_text(harness, encoding="utf-8")
        res = _run(["node", str(harness_path), str(bundle_path)])
        print(res.stdout.strip())


def _verify_claude_desktop_mcpb(dist_dir: Path) -> None:
    mcpb = dist_dir / "spot-instance-claude-desktop.mcpb"
    assert mcpb.is_file(), f"Missing {mcpb}"
    _run(["npx", "--yes", "@anthropic-ai/mcpb@2.1.2", "info", str(mcpb)])
    with tempfile.TemporaryDirectory(prefix="mcpb-unpack-") as tmp:
        out = Path(tmp) / "unpacked"
        _run(["npx", "--yes", "@anthropic-ai/mcpb@2.1.2", "unpack", str(mcpb), str(out)])
        _run(["npx", "--yes", "@anthropic-ai/mcpb@2.1.2", "validate", str(out / "manifest.json")])
        env = dict(os.environ, SPOT_DEMO_MODE="true", SPOT_DATA_DIR=str(Path(tmp) / "data"))
        reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "ui://spot-instance/dashboard.html"}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "spot_dashboard", "arguments": {}}}),
        ]) + "\n"
        proc = subprocess.run(
            [sys.executable, "-B", str(out / "scripts" / "spot_mcp_server.py"), "--data-dir", str(Path(tmp) / "data")],
            input=reqs,
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
            check=True,
        )
        lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
        assert len(lines) == 3 and lines[2]["result"]["structuredContent"]["connection_mode"] == "demo"
    print("[PASS] Claude Desktop .mcpb unpack, validate, and MCP round-trip passed")


def _verify_claude_cli_and_desktop_zip(dist_dir: Path) -> None:
    for pkg in ("spot-instance-claude-cli.zip", "spot-instance-claude-desktop.zip"):
        path = dist_dir / pkg
        assert path.is_file(), f"Missing {path}"
        with tempfile.TemporaryDirectory(prefix="claude-val-") as tmp:
            plugin_dir = Path(tmp) / "spot-instance"
            with zipfile.ZipFile(path) as zf:
                zf.extractall(plugin_dir)
            _run(["claude", "plugin", "validate", "--strict", str(plugin_dir)])
        print(f"[PASS] Claude strict validation passed for {pkg}")

    # End-to-end isolated Claude CLI install + deterministic SSE fixture execution
    with tempfile.TemporaryDirectory(prefix="claude-e2e-") as tmp:
        base = Path(tmp).resolve()
        mp = base / "marketplace"
        plugin_dir = mp / "plugins" / "spot-instance"
        (mp / ".claude-plugin").mkdir(parents=True)
        plugin_dir.mkdir(parents=True)
        with zipfile.ZipFile(dist_dir / "spot-instance-claude-cli.zip") as zf:
            zf.extractall(plugin_dir)
        (mp / ".claude-plugin" / "marketplace.json").write_text(json.dumps({
            "name": "spot-instance-local",
            "version": "0.1.0",
            "owner": {"name": "swackhamer"},
            "plugins": [{"name": "spot-instance", "source": "./plugins/spot-instance", "description": "Spot Instance Fleet", "version": "0.1.0"}],
        }))
        project = base / "project"
        project.mkdir()
        _run(["git", "init", "-q", str(project)])
        cfg = base / "claude-cfg"
        cfg.mkdir()
        env = dict(os.environ, HOME=str(base), CLAUDE_CONFIG_DIR=str(cfg), ANTHROPIC_API_KEY="offline-fixture", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
        _run(["claude", "plugin", "marketplace", "add", str(mp), "--scope", "user"], env=env, cwd=project)
        _run(["claude", "plugin", "install", "spot-instance@spot-instance-local", "--scope", "user"], env=env, cwd=project)

        requests_seen: list[dict] = []

        class SseFixture(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not self.path.startswith("/v1/messages"):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                requests_seen.append(body)
                msg = {"id": "msg_1", "type": "message", "role": "assistant", "content": [], "model": body.get("model"), "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
                events = [
                    ("message_start", {"message": msg}),
                    ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
                    ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "Spot Fleet verified."}}),
                    ("content_block_stop", {"index": 0}),
                    ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}),
                    ("message_stop", {}),
                ]
                raw = "".join(f"event: {n}\ndata: {json.dumps(dict(type=n, **d))}\n\n" for n, d in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), SseFixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
        try:
            _run(
                ["claude", "-p", "/spot-instance:spot-fleet status", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions", "--max-turns", "2"],
                env=env,
                cwd=project,
            )
        finally:
            server.shutdown()
            server.server_close()
        assert requests_seen, "Claude CLI did not hit local SSE fixture"
        dumped = json.dumps(requests_seen[0])
        assert "Spot fleet overview" in dumped or "spot_dashboard" in dumped, "Claude CLI did not expand spot-fleet skill"
    print("[PASS] Claude CLI isolated install and skill expansion E2E passed")


def _verify_codex_cli_and_desktop(dist_dir: Path) -> None:
    # 1. Codex CLI zip
    with tempfile.TemporaryDirectory(prefix="codex-cli-e2e-") as tmp:
        base = Path(tmp).resolve()
        mp = base / "marketplace"
        plugin_dir = mp / "plugins" / "spot-instance"
        (mp / ".agents" / "plugins").mkdir(parents=True)
        plugin_dir.mkdir(parents=True)
        with zipfile.ZipFile(dist_dir / "spot-instance-codex-cli.zip") as zf:
            zf.extractall(plugin_dir)
        shutil.copyfile(ROOT / ".agents" / "plugins" / "marketplace.json", mp / ".agents" / "plugins" / "marketplace.json")
        project = base / "project"
        project.mkdir()
        _run(["git", "init", "-q", str(project)])
        codex_home = base / "codex"
        codex_home.mkdir()
        env = dict(os.environ, HOME=str(base), CODEX_HOME=str(codex_home))
        _run(["codex", "plugin", "marketplace", "add", str(mp)], env=env, cwd=project)
        _run(["codex", "plugin", "add", "spot-instance@spot-instance-local"], env=env, cwd=project)

        requests_seen: list[dict] = []

        class ResponsesFixture(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests_seen.append(body)
                out = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "Codex Spot Fleet verified.", "annotations": []}]}
                resp = {"id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "gpt-5.4", "output": [out], "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
                events = [
                    ("response.created", {"response": dict(resp, status="in_progress", output=[])}),
                    ("response.output_item.added", {"output_index": 0, "item": out}),
                    ("response.output_item.done", {"output_index": 0, "item": out}),
                    ("response.completed", {"response": resp}),
                ]
                raw = "".join(f"event: {n}\ndata: {json.dumps(dict(type=n, **d))}\n\n" for n, d in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), ResponsesFixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        (codex_home / "config.toml").write_text(
            f'model = "gpt-5.4"\nmodel_provider = "fixture"\n'
            f'[model_providers.fixture]\nname = "Offline"\nbase_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            f'wire_api = "responses"\nrequires_openai_auth = false\n'
            f'[features]\nhooks = true\n'
            f'[projects.{json.dumps(str(project))}]\ntrust_level = "trusted"\n'
        )
        try:
            _run(["codex", "exec", "--ephemeral", "--dangerously-bypass-hook-trust", "-C", str(project), "-s", "danger-full-access", "--json", "$spot-instance:spot-fleet status"], env=env, cwd=project)
        finally:
            server.shutdown()
            server.server_close()
        assert requests_seen, "Codex CLI did not hit local Responses fixture"
        dumped = json.dumps(requests_seen[0])
        assert "spot-instance:spot-fleet" in dumped, "Codex CLI did not discover spot-instance:spot-fleet skill"
    print("[PASS] Codex CLI isolated marketplace install and skill execution E2E passed")

    # 2. Codex Desktop zip + app-server startup check
    with tempfile.TemporaryDirectory(prefix="codex-desk-e2e-") as tmp:
        base = Path(tmp).resolve()
        mp = base / "marketplace"
        mp.mkdir(parents=True)
        with zipfile.ZipFile(dist_dir / "spot-instance-codex-desktop.zip") as zf:
            zf.extractall(mp)
        codex_home = base / "codex"
        codex_home.mkdir()
        env = dict(os.environ, HOME=str(base), CODEX_HOME=str(codex_home))
        _run(["codex", "plugin", "marketplace", "add", str(mp)], env=env)
        _run(["codex", "plugin", "add", "spot-instance@spot-instance-local"], env=env)
        _run(["codex", "app-server", "--print-startup-config"], env=env)
    print("[PASS] Codex Desktop zip install and app-server startup config check passed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, required=True)
    args = parser.parse_args()
    dist_dir = args.dist_dir.resolve()
    _check_sha256sums(dist_dir)
    _verify_antigravity(dist_dir)
    _verify_mcp_app_js_runtime(dist_dir)
    _verify_claude_desktop_mcpb(dist_dir)
    _verify_claude_cli_and_desktop_zip(dist_dir)
    _verify_codex_cli_and_desktop(dist_dir)
    print("ALL 6 CLIENT PACKAGE VERIFICATIONS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
