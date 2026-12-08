# Repository guidelines

## Package boundaries

- Keep `plugins/spot-instance` as the canonical plugin source tree.
- Keep all runtime and validation Python scripts restricted to the Python 3.9+
  standard library with zero third-party Python package requirements.
- Never commit workstation paths, local hostnames, internal project IDs, or
  secret tokens anywhere in the repository.

## Checks

Run these checks before committing:

```sh
python3 -B scripts/check_hygiene.py
vale sync
vale README.md AGENTS.md CLAUDE.md SECURITY.md docs/*.md plugins/spot-instance/README.md plugins/spot-instance/rules/AGENTS.md plugins/spot-instance/skills/*/SKILL.md plugins/spot-instance/agents/*.md
python3 -B scripts/check_plugin.py
python3 -B -m unittest discover -s tests -v
```

Use commits authored as `swackhamer` for `swack-tools/spot-instance-ai-plugin`.
