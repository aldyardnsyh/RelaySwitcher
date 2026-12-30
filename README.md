# RelaySwitcher

Desktop and System Tray MCP Hub that connects **Gemini**, **Antigravity Desktop**, and **OpenCode** into a single local-first orchestration workspace without LLM API keys.

Built for Windows first, RelaySwitcher runs a local MCP Streamable HTTP server (`127.0.0.1:8765/mcp`), manages an optional Cloudflare Quick Tunnel with Bearer token authentication for remote Gemini connectors, tracks SQLite-backed Kanban boards with shared context envelopes, and coordinates multi-executor failover honestly without rate-limit evasion or IP rotation.

## Architecture

```text
+-----------------------+        HTTPS + Bearer         +------------------------+
|  Gemini               | ----------------------------> |  Cloudflare Quick      |
|  (Web / Desktop / MP) |                               |  Tunnel (cloudflared)  |
+-----------------------+                               +-----------+------------+
                                                                    |
                                                        http://127.0.0.1:8765/mcp
                                                                    v
+-----------------------+      Local MCP / Bridge       +-----------+------------+
|  Antigravity Desktop  | <---------------------------> |  RelaySwitcher Hub     |
|  (AGY CLI + IDE)      |                               |  (Python + Starlette   |
+-----------------------+                               |   + SQLite WAL         |
                                                        |   + pywebview UI       |
+-----------------------+      Managed Subprocess       |   + System Tray)       |
|  OpenCode CLI         | <---------------------------> +-----------+------------+
|  (Free-Tier Pool)     |                                           |
+-----------------------+                                           v
                                                        +------------------------+
                                                        |  Local Dashboard       |
                                                        |  127.0.0.1 only        |
                                                        |  (Projects, Boards,    |
                                                        |   Quotas, Skills, Log) |
                                                        +------------------------+
```

## Key Features

- **Multi-Executor Satu Jiwa**: Shared SQLite Kanban store (`hub.db`) and structured context envelopes let tasks move between Gemini, Antigravity Desktop, and OpenCode without losing state, artifacts, or verification criteria.
- **Benchmark-Backed Free OpenCode Ranking**: Discovers available models from the local `opencode` CLI, filters to genuinely free-tier models when `opencode_free_only` is enabled, prioritizes verified coding and reasoning benchmark performance over raw context window size, clearly marks unverified or stealth models, applies per-model cooldowns, and exposes live session logs.
- **AGY Live + 2-Window Gemini Quota Tracker**: Displays Antigravity CLI model quota side by side with an honest Gemini Web/Desktop consumer quota tracker modeled after Gemini's real usage screen (`Penggunaan saat ini` and `Batas mingguan` percentage-used windows with reset countdowns). Consumer quota is never fabricated as live and browser cookies are never scraped.
- **GitHub Releases Update Check**: Checks the official `aldyardnsyh/RelaySwitcher` GitHub Releases endpoint (read-only HTTPS, cached, zero telemetry) and surfaces direct links to new Windows installer (`.exe`) and portable builds right inside Settings.
- **Full-Page Project and Board Manager**: Manage projects, Kanban boards, task handoffs, and workspace boundaries inside a desktop dashboard built with self-hosted fonts and Light/Dark themes.
- **Role and Skill Clustering**: Inspect local agent skills and roles cataloged from the environment to route tasks consistently.
- **Hardened Tunnel Lifecycle**: Manages `cloudflared` Quick Tunnel startup, shutdown, health diagnostics, and fallback messaging with zero orphaned processes when closed cleanly.

## Security Posture

- **Localhost-only dashboard and REST API**: Management endpoints bind to `127.0.0.1` and are not exposed over the tunnel.
- **Bearer-authenticated remote `/mcp`**: Public tunnel access requires the generated Bearer token; the MCP server key remains `gemini-agy-hub` for compatibility with existing Antigravity and Gemini configs.
- **Path traversal and SSRF guards**: Workspace file helpers and outbound probes restrict paths and disallow unsafe targets.
- **Strict NO IP/WARP rotation policy**: RelaySwitcher never rotates IPs, proxies, or WARP endpoints and never attempts to bypass provider rate limits or scrape private browser cookies. Failover uses sanctioned free-tier model switching and executor handoff only.

See [SECURITY.md](SECURITY.md) for the full policy and reporting instructions.

## Installation (Windows)

### Option 1: Windows Installer (Recommended)

1. Download `RelaySwitcher-Setup-<version>-win64.exe` (or `RelaySwitcher-<version>-win64-portable.zip`) from [GitHub Releases](https://github.com/aldyardnsyh/RelaySwitcher/releases).
2. Verify the download against `SHA256SUMS.txt` if desired:
   ```powershell
   Get-FileHash .\RelaySwitcher-Setup-*.exe -Algorithm SHA256
   ```
3. Run the installer. It installs per-user under `%LOCALAPPDATA%\RelaySwitcher` with no admin UAC prompt, adds Bright Navy Desktop and Start Menu shortcuts, and offers an optional Start-with-Windows toggle.
4. When a newer tag is published on GitHub Releases, Settings -> **Pembaruan Aplikasi** detects it automatically and provides a direct download link.

### Option 2: Run From Source

Requirements: Windows 10 or 11, Python 3.11+ (3.12 recommended), [uv](https://docs.astral.sh/uv/), and optional local tools (`cloudflared`, `agy`, `opencode`).

```powershell
git clone https://github.com/aldyardnsyh/RelaySwitcher.git
cd RelaySwitcher
uv sync
uv run python app.py
```

1. On first launch, RelaySwitcher creates local runtime files (`hub.db`, `config.json`, logs) that are excluded by `.gitignore`.
2. Open the dashboard from the native window or System Tray icon.
3. Copy the HTTPS `/mcp` URL and Bearer token for Gemini Custom Connectors (if using the tunnel).
4. Use **Pasang ke Antigravity** to register the `gemini-agy-hub` entry in your Antigravity MCP config without removing other servers.
5. Optionally install desktop and Start Menu shortcuts:

```powershell
uv run python install_shortcuts.py
```

### Building the Windows Installer Locally

Requires PyInstaller and Inno Setup 6 (`ISCC.exe`):

```powershell
uv pip install pyinstaller
uv run --no-sync python packaging/build_installer.py --clean
```

Outputs are written to `dist/`:
- `RelaySwitcher-Setup-<version>-win64.exe`
- `RelaySwitcher-<version>-win64-portable.zip`
- `SHA256SUMS.txt`

### Verification

```powershell
uv run python -m py_compile agy_capabilities.py agy_dispatcher.py app.py cloudflared_manager.py context_envelope.py gemini_quota.py hub_core.py install_shortcuts.py kanban_store.py opencode_dispatcher.py reinstall_relay.py roles_registry.py server.py skill_catalog.py update_checker.py workspace_fs.py
uv run python -m unittest discover -s tests -p "test_*.py"
node --check ui/app.js
```

## Documentation

- [Architecture Stack Comparison](docs/research/ARCHITECTURE_STACK.md)
- [Gemini Quota Research](docs/research/GEMINI_QUOTA_RESEARCH.md)
- [OpenCode Free Models Research](docs/research/OPENCODE_FREE_MODELS.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## Open-Source Roadmap

- [x] **Windows `.exe` Installer & Portable Zip Pipeline**: Automated PyInstaller + Inno Setup 6 builds via `.github/workflows/release.yml` on `v*.*.*` tags.
- [ ] **v5.x stabilization**: Expand cross-machine setup checks, headless diagnostics, and test coverage around tunnel recovery and model rotation.
- [ ] **Native binary evaluation**: Follow findings in `docs/research/ARCHITECTURE_STACK.md` to evaluate migrating the shell/runtime from Python + pywebview toward **Wails** (Go + WebView2) or **Tauri v2** (Rust + WebView2) for smaller installers, lower idle RAM, and faster startup.

## License

MIT License. See [LICENSE](LICENSE).
