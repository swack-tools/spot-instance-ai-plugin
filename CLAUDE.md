# Claude guidance

Follow the package boundaries, hygiene rules, and verification commands in
[AGENTS.md](AGENTS.md).

- Validate the Claude package layout with
  `claude plugin validate --strict plugins/spot-instance` and
  `claude plugin validate --strict .claude-plugin/marketplace.json`.
- Keep `.mcp.json` portable using `${CLAUDE_PLUGIN_ROOT}` and avoid echoing
  SSH private keys or sensitive credentials.
