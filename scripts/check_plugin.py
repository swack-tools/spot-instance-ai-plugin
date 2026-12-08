#!/usr/bin/env python3
"""Offline package contract and schema checks for spot-instance (stdlib only)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "spot-instance"
EXPECTED_SKILLS = {"spot-fleet", "spot-deals", "spot-launch", "spot-ssh", "spot-ops", "spot-install-monitoring"}
EXPECTED_COMMANDS = {"deals", "launch", "ssh", "ops", "budget", "install-monitoring"}
FORBIDDEN = {".DS_Store", "Thumbs.db", "__pycache__", ".env", ".data", "node_modules"}
errors: list[str] = []


def check(cond: object, msg: str) -> None:
    if not cond:
        errors.append(msg)


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"{path.relative_to(ROOT)}: {exc}")
        return {}


def main() -> int:
    agy = load_json(PLUGIN / ".antigravity-plugin" / "plugin.json")
    claude = load_json(PLUGIN / ".claude-plugin" / "plugin.json")
    codex = load_json(PLUGIN / ".codex-plugin" / "plugin.json")

    check(not (PLUGIN / "plugin.json").exists(), "root plugin.json must not exist alongside multi-client manifests")
    check(agy.get("$schema") == "https://antigravity.google/schemas/v1/plugin.json", ".antigravity-plugin/plugin.json: invalid $schema")
    check(agy.get("displayName") == "Spot Instance Coordinator", ".antigravity-plugin/plugin.json: invalid displayName")

    for label, manifest in (("antigravity", agy), ("claude", claude), ("codex", codex)):
        check(manifest.get("name") == "spot-instance", f"{label}: name must be 'spot-instance'")
        check(re.fullmatch(r"\d+\.\d+\.\d+", str(manifest.get("version", ""))) is not None, f"{label}: version must be semver")
        check(manifest.get("version") == agy.get("version"), f"{label}: version mismatch")
        check(str(manifest.get("repository", "")).startswith("https://"), f"{label}: repository must be https:// URL")

    for png_rel in ("assets/icon.png", "assets/logo.png"):
        pp = PLUGIN / png_rel
        check(pp.is_file() and pp.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", f"{png_rel} missing or invalid PNG")

    logo_path = PLUGIN / "assets" / "logo.svg"
    check(logo_path.is_file() and "<svg" in logo_path.read_text(encoding="utf-8"), "assets/logo.svg missing or invalid")

    dash_path = PLUGIN / "assets" / "dashboard.html"
    check(dash_path.is_file() and 2_000 < dash_path.stat().st_size < 1024 * 1024, "assets/dashboard.html missing or exceeds 1 MiB")
    if dash_path.is_file():
        html_text = dash_path.read_text(encoding="utf-8")
        check("ui/initialize" in html_text, "dashboard.html missing MCP Apps SDK handshake")

    check((PLUGIN / "rules" / "AGENTS.md").is_file(), "rules/AGENTS.md missing")
    agent_path = PLUGIN / "agents" / "spot-fleet-operator.md"
    check(agent_path.is_file() and "name: spot-fleet-operator" in agent_path.read_text(encoding="utf-8"), "agents/spot-fleet-operator.md invalid")

    agy_hooks = load_json(PLUGIN / "hooks.json")
    check(list(agy_hooks) == ["spot-instance"], f"hooks.json: expected ['spot-instance'], got {list(agy_hooks)}")
    cc_hooks = load_json(PLUGIN / "hooks" / "hooks.json")
    check(isinstance(cc_hooks.get("hooks"), dict) and set(cc_hooks["hooks"]) == {"SessionStart", "PreToolUse", "Stop"}, "hooks/hooks.json invalid")

    for mcp_rel in ("mcp_config.json", ".mcp.json"):
        mcp = load_json(PLUGIN / mcp_rel)
        check("fleet" in mcp.get("mcpServers", {}), f"{mcp_rel}: missing 'fleet' server")

    found_skills = {p.name for p in (PLUGIN / "skills").iterdir() if p.is_dir()}
    check(found_skills == EXPECTED_SKILLS, f"skills mismatch: {sorted(found_skills)} != {sorted(EXPECTED_SKILLS)}")
    for name in sorted(found_skills):
        sp = PLUGIN / "skills" / name / "SKILL.md"
        check(sp.is_file(), f"skills/{name}/SKILL.md missing")
        if sp.is_file():
            m = re.match(r"---\nname:\s*(.+)\ndescription:", sp.read_text(encoding="utf-8"))
            check(m is not None and m.group(1).strip() == name, f"skills/{name}/SKILL.md frontmatter name mismatch")
        openai_yaml = PLUGIN / "skills" / name / "agents" / "openai.yaml"
        check(openai_yaml.is_file(), f"skills/{name}/agents/openai.yaml missing")

    found_commands = {p.stem for p in (PLUGIN / "commands").glob("*.md")} if (PLUGIN / "commands").is_dir() else set()
    check(found_commands == EXPECTED_COMMANDS, f"commands mismatch: {sorted(found_commands)} != {sorted(EXPECTED_COMMANDS)}")
    for cname in sorted(found_commands):
        cp = PLUGIN / "commands" / f"{cname}.md"
        ctext = cp.read_text(encoding="utf-8")
        check(ctext.startswith("---\ndescription:"), f"commands/{cname}.md missing description frontmatter")

    api_tools_path = ROOT / "api" / "spot-instance" / "tools.json"
    check(api_tools_path.is_file(), "api/spot-instance/tools.json missing")
    if api_tools_path.is_file():
        sys.path.insert(0, str(PLUGIN / "scripts"))
        import spot_mcp_server  # noqa: E402
        api_tools = json.loads(api_tools_path.read_text(encoding="utf-8"))
        check(api_tools == spot_mcp_server.TOOLS, "api/spot-instance/tools.json out of sync with spot_mcp_server.TOOLS")

    scripts = sorted((PLUGIN / "scripts").glob("*.py"))
    check(len(scripts) == 4, f"expected 4 scripts, found {len(scripts)}")
    for sc in scripts:
        check((sc.stat().st_mode & 0o111) != 0, f"{sc.relative_to(ROOT)}: must be executable (0755)")

    for p in PLUGIN.rglob("*"):
        rel = p.relative_to(PLUGIN)
        check(not p.is_symlink(), f"symlink forbidden: {rel}")
        check(not any(part in FORBIDDEN or part.startswith("._") or part.endswith(".pyc") for part in rel.parts), f"forbidden file/dir: {rel}")

    if errors:
        print("\n".join(f"ERROR: {e}" for e in errors), file=sys.stderr)
        return 1

    print(f"OK: spot-instance v{agy.get('version')} (3 client manifests, {len(found_skills)} skills, {len(scripts)} scripts, hooks, mcp, UI)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
