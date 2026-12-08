# Install and use Spot instance coordinator

## Requirements

- Python 3.9 or later (pure standard library; zero third-party Python dependencies)
- The `gcloud` command-line tool with an active project for Live GCP Mode, or set `SPOT_DEMO_MODE=1` for offline Demo Mode

## Client usage

- **Antigravity**: install from the release archive (`agy plugin install spot-instance-agy-cli.zip`) or repository tree and invoke `/spot-fleet`, `/spot-deals`, `/spot-launch`, `/spot-ssh`, `/spot-ops`, or `/spot-install-monitoring`.
- **Claude Code**: add `swack-tools/ai-plugin-marketplace` and install `spot-instance@swack-tools-community`. Invoke `/spot-instance:deals` or ask Claude to manage your Spot VMs.
- **Codex**: add `https://github.com/swack-tools/ai-plugin-marketplace.git` and install `spot-instance@swack-tools-community`. Invoke `$spot-fleet` or `$spot-deals` in chat.

See the [installation and client setup guide](https://spot.ai.swacktech.com/install.html) for detailed walkthroughs and Live GCP configuration.
