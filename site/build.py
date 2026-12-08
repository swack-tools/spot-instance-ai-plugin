#!/usr/bin/env python3
"""Render the Spot Instance Coordinator documentation site into an empty output directory; stdlib only."""

from __future__ import annotations

import argparse
import os
import shutil
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

BASE_URL = os.environ.get("DOCS_BASE_URL", "https://spot.ai.swacktech.com").rstrip("/")
if (
    urlsplit(BASE_URL).scheme != "https"
    or not urlsplit(BASE_URL).hostname
    or urlsplit(BASE_URL).path
    or urlsplit(BASE_URL).query
    or urlsplit(BASE_URL).fragment
    or urlsplit(BASE_URL).username
    or urlsplit(BASE_URL).password
):
    raise SystemExit("DOCS_BASE_URL must be an HTTPS origin")

CNAME_HOST = urlsplit(BASE_URL).hostname
ROOT = Path(__file__).resolve().parent
PAGES = {
    "index": (
        "Spot Instance Coordinator — Multi-client MCP App for GCP Spot VMs",
        "Manage GCP Spot VMs with quick launch and parallel delete, native SSH and dynamic sshd configs, 120-second Ops Agent observability, and AMD64 + ARM64 deal ranking.",
    ),
    "ui-tour": (
        "MCP App UI tour — Spot Instance Coordinator",
        "Visual tour of the Spot Instance Coordinator MCP App: Fleet & SSH, 120s Ops Agent Observability, AMD64/ARM64 Spot Finder, and Billing.",
    ),
    "install": (
        "Install and connect — Spot Instance Coordinator",
        "Install Spot Instance Coordinator in Antigravity, Claude Code, Claude Desktop, Codex CLI, and Codex Desktop, and configure Live GCP Mode.",
    ),
    "workflows": (
        "Workflows, slash commands, and guardrails — Spot Instance Coordinator",
        "Use six slash commands, six skills, lifecycle hooks, and the autonomous spot-fleet-operator subagent safely.",
    ),
    "reference": (
        "Technical reference — Spot Instance Coordinator",
        "Complete reference for all 17 MCP tools, ui://spot-instance/dashboard.html, lifecycle hooks, and deterministic client release archives.",
    ),
}

NAV_ITEMS = [
    ("index", "Overview"),
    ("ui-tour", "MCP App UI"),
    ("install", "Install"),
    ("workflows", "Workflows"),
    ("reference", "Reference"),
]


def render_shell(slug: str, title: str, description: str, body: str) -> str:
    nav_links = "".join(
        f'<a href="{page}.html"'
        + (' aria-current="page"' if page == slug else "")
        + f">{escape(label)}</a>"
        for page, label in NAV_ITEMS
    )
    canonical_suffix = "" if slug == "index" else f"{slug}.html"
    canonical_url = f"{BASE_URL}/{canonical_suffix}"
    return (
        f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title>"
        f'<meta name="description" content="{escape(description, quote=True)}">'
        f'<meta name="theme-color" content="#0b1220">'
        f'<meta property="og:title" content="{escape(title, quote=True)}">'
        f'<meta property="og:description" content="{escape(description, quote=True)}">'
        f'<meta property="og:type" content="website">'
        f'<meta property="og:url" content="{escape(canonical_url, quote=True)}">'
        f'<link rel="canonical" href="{escape(canonical_url, quote=True)}">'
        f'<link rel="icon" href="assets/favicon.svg" type="image/svg+xml">'
        f'<link rel="stylesheet" href="assets/style.css">'
        f'<script src="assets/site.js" defer></script></head><body>'
        f'<a class="skip" href="#main">Skip to content</a>'
        f'<header><div class="header-inner">'
        f'<a class="brand" href="index.html"><span class="brand-mark" aria-hidden="true">▣</span>Spot Instance Coordinator</a>'
        f'<nav aria-label="Main navigation">{nav_links}'
        f'<a href="https://github.com/swack-tools/spot-instance-ai-plugin">GitHub ↗</a></nav>'
        f"</div></header>"
        f'<main id="main">{body}</main>'
        f'<footer><div><a class="brand" href="index.html">Spot Instance Coordinator</a>'
        f"<p>Multi-client MCP App for GCP Spot VMs, native SSH/sshd, and live observability.</p></div>"
        f'<p><a href="https://github.com/swack-tools/spot-instance-ai-plugin">Repository</a> · '
        f'<a href="reference.html">Technical reference</a> · '
        f'<a href="install.html">Install guide</a><br>'
        f"Apache-2.0 License.</p></footer>"
        f"</body></html>\n"
    )


def build(destination: Path) -> None:
    destination = destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit("Output directory must be empty; choose a fresh directory.")
    destination.mkdir(parents=True, exist_ok=True)
    for name, (title, description) in PAGES.items():
        body = (ROOT / "pages" / f"{name}.html").read_text(encoding="utf-8")
        (destination / f"{name}.html").write_text(render_shell(name, title, description, body), encoding="utf-8")
    not_found_body = (
        '<p class="eyebrow">404 · Not found</p>'
        "<h1>Page not found</h1>"
        '<p class="lead">The requested documentation page does not exist on this site.</p>'
        '<div class="actions"><a class="button" href="index.html">Return to overview →</a>'
        '<a class="button secondary" href="reference.html">Open technical reference</a></div>'
    )
    (destination / "404.html").write_text(
        render_shell("404", "Page not found — Spot Instance Coordinator", "Page not found.", not_found_body),
        encoding="utf-8",
    )
    shutil.copytree(ROOT / "assets", destination / "assets")
    (destination / "CNAME").write_text(f"{CNAME_HOST}\n", encoding="utf-8")
    (destination / ".nojekyll").touch()
    sitemap_urls = "".join(
        f"<url><loc>{BASE_URL}/{'' if slug == 'index' else slug + '.html'}</loc></url>"
        for slug in PAGES
    )
    (destination / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{sitemap_urls}</urlset>\n',
        encoding="utf-8",
    )
    print(f"Built {len(PAGES) + 1} pages in {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
