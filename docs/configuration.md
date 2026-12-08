# Configuration

When `gcloud` has an active project configured, the Spot Instance Coordinator
MCP server automatically starts in **Live GCP Mode** (`demo_mode: false`).
Set `SPOT_DEMO_MODE=1` (or call `spot_configure(demo_mode=true)`) to run in
offline Demo Mode.

## Environment variables

| Variable | Purpose | Example |
| --- | --- | --- |
| `SPOT_GCP_PROJECT` | Target GCP project ID (defaults to `gcloud config`) | `my-gcp-project` |
| `SPOT_DEMO_MODE` | Force demo mode (`true`) or live GCP mode (`false`) | `false` |
| `SPOT_HOOK_MODE` | Override hook enforcement (`enforce`, `warn`, `off`) | `enforce` |
| `SPOT_DATA_DIR` | Directory for `config.json` and passive spend tracking | `~/.local/share/spot-instance` |
| `SPOT_SSH_DIR` | Directory for `spot_instance_ed25519`, `config`, and `config.d` | `~/.ssh` |

## Persistent settings

The `spot_configure` tool stores non-secret preferences in
`${SPOT_DATA_DIR}/config.json` (mode `0600`):

- `demo_mode`
- `gcp_project`
- `default_geo_area`
- `default_region`
- `hook_mode`
- `allowed_name_prefixes`
