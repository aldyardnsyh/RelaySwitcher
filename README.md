# RelaySwitcher

**One Local Hub. Three AI Brains. Zero API Keys.**

[![Release](https://img.shields.io/github/v/release/aldyardnsyh/RelaySwitcher?color=1B4298&label=release)](https://github.com/aldyardnsyh/RelaySwitcher/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/aldyardnsyh/RelaySwitcher/ci.yml?branch=main&label=CI)](https://github.com/aldyardnsyh/RelaySwitcher/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-2553B8.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0f172a.svg)](https://github.com/aldyardnsyh/RelaySwitcher/releases)

RelaySwitcher is a local-first Windows Desktop & System Tray MCP Hub crafted by **PogungSoftwareHouseTeam (PSHT)**. It connects **Gemini**, **Antigravity Desktop**, and **OpenCode** into a single shared workspace so your AI tools collaborate on the same Kanban boards, remember the same context, and hand off work cleanly without LLM API keys or messy copy-paste loops.

---

## Why RelaySwitcher?

Working across multiple AI assistants usually breaks down in three places:

1. **Context fragmentation**: You plan with Gemini, edit inside Antigravity Desktop, and test or iterate with OpenCode, constantly re-explaining the same architecture and acceptance criteria.
2. **Quota guesswork & sudden stops**: When one executor hits a limit or a free model slows down, switching manually wastes flow state and often lands on weaker models with misleading context-window marketing.
3. **Painful local setup**: Installing separate CLIs, configuring tunnels by hand, and editing MCP JSON files breaks easily on Windows.

RelaySwitcher solves all three with a single zero-CLI Windows installer and an honest, local-first orchestration hub.

## Features Built for Real Workflows

- **Satu Jiwa Multi-Agent Collaboration**: A shared SQLite WAL Kanban store (`hub.db`) and structured context envelopes keep tasks, specs, artifacts, and review verdicts synchronized across Gemini, Antigravity Desktop, and OpenCode.
- **Cross-Executor Swarm MCP (`orchestrate_swarm`)**: Callable from Gemini, Antigravity, or OpenCode to plan tasks, guard against overlapping file ownership (`file_ownership_conflict`), and spawn bounded parallel specialist sub-agents across OpenCode (with automatic benchmark-ranked free-model failover), Antigravity, or Gemini review loops.
- **Benchmark-Backed Free Model Ranking**: Discovers live models from the local `opencode` CLI, restricts failover to genuinely free-tier models when `opencode_free_only` is enabled, prioritizes **published reasoning and coding benchmark scores** over raw context-window size, and transparently flags unverified or stealth models.
- **Honest Quota Visibility**: Tracks live Antigravity CLI model buckets side by side with a two-window Gemini Web/Desktop usage tracker (`Penggunaan saat ini` and `Batas mingguan` percentage-used windows with reset countdowns). Consumer quotas are never faked as live and browser cookies are never scraped.
- **Structured Kanban with 32 Roles & 270 Skills**: Built-in project/board directory, role registry, and local skill clustering route each task to the right specialist persona automatically.
- **Multi-Provider & Permanent HTTPS Tunnels**: Choose **Tailscale Funnel** for a free, permanent 24/7 `https://<pc>.<tailnet>.ts.net` URL without buying a domain, **Cloudflare Named Tunnel** for custom domains, or zero-config **Auto-Failover** (`Cloudflare Quick -> Pinggy -> localhost.run`). All tunnel ingress is socket-isolated on a dedicated loopback port (`UntrustedTunnelGatewayASGI`) so `/`, `/api/*`, and `/ws/board` can never be reached remotely.
- **Zero-CLI Bundled Windows Installer**: Ships with unmodified official Cloudflare `cloudflared.exe` (Apache-2.0) pre-bundled at `bin/cloudflared.exe`, plus a 1-click dependency manager for optional OpenCode MCP setup and an automatic GitHub Releases update checker.

## How It Works

```mermaid
flowchart LR
    G["Gemini (Web / Desktop / Mobile)"] -- "HTTPS + Bearer Token" --> CF["Isolated HTTPS Tunnel (Tailscale Funnel / Cloudflare / Pinggy)"]
    CF -- "http://127.0.0.1:8765/mcp" --> HUB["RelaySwitcher Hub (Starlette + MCP + SQLite WAL)"]
    AGY["Antigravity Desktop (AGY CLI + IDE)"] <-- "Local MCP / Bridge" --> HUB
    OC["OpenCode CLI (Free-Tier Sub-Agents)"] <-- "Managed Subprocess + MCP" --> HUB
    HUB --> UI["Local Dashboard & System Tray (127.0.0.1 only)"]
```

## Quick Start in 60 Seconds

### 1. Install on Windows (No Terminal Needed)
Download the latest `RelaySwitcher-Setup-<version>-win64.exe` (or `RelaySwitcher-<version>-win64-portable.zip`) from [GitHub Releases](https://github.com/aldyardnsyh/RelaySwitcher/releases). The installer runs per-user under `%LOCALAPPDATA%\RelaySwitcher` with no admin UAC prompt, bundles `bin\cloudflared.exe`, creates Desktop and Start Menu shortcuts, and preserves your local data across upgrades.

Verify integrity optionally:
```powershell
Get-FileHash .\RelaySwitcher-Setup-1.4.1-win64.exe -Algorithm SHA256
```

### 2. Connect Your AI Executors
Launch **RelaySwitcher** from your Desktop or System Tray:
- **Gemini**: Copy the HTTPS `/mcp` URL and Bearer token from the **Koneksi** tab into **Gemini > Connectors > Custom**.
- **Antigravity Desktop**: Click **Pasang ke Antigravity** to merge `gemini-agy-hub` non-destructively into your MCP config (existing servers are untouched).
- **OpenCode**: Click **Hubungkan MCP OpenCode** to register the local MCP bridge cleanly with an automatic `.bak` backup.

### 3. Orchestrate Tasks or Parallel Swarms
Create a project and board in the dashboard, or let Gemini/Antigravity call `orchestrate_swarm` to spin up isolated parallel sub-agents across your workspaces.

## Trust, Privacy & Security

RelaySwitcher is designed around strict local-first transparency:

- **100% Open Source (MIT)** and built reproducibly via GitHub Actions with published `SHA256SUMS.txt` checksums.
- **Localhost-Only Management Surface & Socket-Level Tunnel Isolation**: The dashboard and REST API bind strictly to `127.0.0.1:8765`, while all external tunnel traffic (`Tailscale Funnel`, `Cloudflare`, `Pinggy`, `localhost.run`) terminates on a separate isolated loopback port wrapped by `UntrustedTunnelGatewayASGI`. Requests arriving through any tunnel can never reach `/`, `/api/*`, `/ws/board`, or unauthenticated `/mcp`, regardless of HTTP headers.
- **Zero Telemetry & Zero Credential Theft**: No usage analytics, no browser cookie scraping, and no undocumented consumer API probing.
- **Strict NO IP/WARP Rotation Policy**: RelaySwitcher never rotates IP addresses, proxies, or WARP endpoints to evade provider limits. Failover strictly uses legitimate free-tier model switching and executor handoffs.
- **Hardened Execution Guards**: Strict HTTPS host allowlists for `cloudflared` downloads and update checks, SSH host-key verification (`StrictHostKeyChecking=accept-new` with isolated `tunnel_known_hosts`), workspace path traversal checks, PE `MZ` + `--version` binary validation, and `shell=False` subprocess execution.
- **Honest Windows SmartScreen Note**: Community builds are currently unsigned unless a code-signing certificate is supplied via `INNO_SIGNTOOL_CMD` during release builds. Windows Defender SmartScreen may show an "Unknown publisher" notice on first launch; verify the checksum against `SHA256SUMS.txt`, then click **More info > Run anyway**. Embedded Windows file properties identify the publisher as **PogungSoftwareHouseTeam (PSHT)**.

See [SECURITY.md](SECURITY.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details.

## Run From Source & Build Locally

Requirements: Windows 10/11, Python 3.11+ (3.12 recommended), and [uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/aldyardnsyh/RelaySwitcher.git
cd RelaySwitcher
uv sync
uv run python app.py
```

Build the Windows installer locally (requires Inno Setup 6):

```powershell
uv run --with pyinstaller python packaging/build_installer.py --clean --download-cloudflared --require-cloudflared --require-installer
```

Run tests & checks:

```powershell
uv run python -m unittest discover -s tests -p "test_*.py" -v
node --check ui/app.js
```

## Versioning Policy (SemVer)

RelaySwitcher follows [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`):

| Bump | Meaning | Example |
| --- | --- | --- |
| `MAJOR` | Breaking changes to MCP tool contracts, config schema, or database compatibility | `1.0.0` -> `2.0.0` |
| `MINOR` | Backward-compatible new features, UI panels, executors, or installer capabilities | `1.0.0` -> `1.1.0` |
| `PATCH` | Backward-compatible bug fixes, security hardening, and ranking/doc updates | `1.0.0` -> `1.0.1` |

## Shipped Releases

Every release below is built, tested, and published on [GitHub Releases](https://github.com/aldyardnsyh/RelaySwitcher/releases) (full details in [CHANGELOG.md](CHANGELOG.md)):

- **v1.4.x**: Permanent 24/7 **Tailscale Funnel** provider (zero domain purchase, no 60-minute cap) and non-poisoning `dns.google` DoH polling with a 38s auto-failover grace window + patient mode for Cloudflare Quick Tunnels.
- **v1.3.x**: Zero-config multi-provider HTTPS auto-failover (`Cloudflare Quick -> Pinggy -> localhost.run`), automatic `POST /mcp` health verification on connect, socket-level tunnel gateway isolation (`UntrustedTunnelGatewayASGI`), strict loopback `Host` checks, and SSH host-key TOFU verification.
- **v1.2.x**: Derived `lifecycle_state` (`active | completed | archived`), activity-based sorting, smart default board selection, card/list disambiguation parity, unified `effective_state` tunnel telemetry, and responsive/WCAG UI fixes.
- **v1.1.0**: Automatic read-only GitHub Releases update checks (startup, reconnect, 6h periodic) with a dismissible top banner and tray shortcut.
- **v1.0.0**: Initial Windows 10/11 release with bundled `cloudflared.exe`, PSHT metadata, `orchestrate_swarm`, benchmark-backed free OpenCode model ranking, and 2-window Gemini usage tracking.

## Documentation

- [Changelog](CHANGELOG.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [Third-Party Notices](THIRD_PARTY_NOTICES.md)

## License & Maintainer

Published under the [MIT License](LICENSE).
Copyright (c) 2026 **PogungSoftwareHouseTeam (PSHT)**.
