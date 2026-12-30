# Changelog

All notable changes to RelaySwitcher are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (`MAJOR.MINOR.PATCH`):
- `MAJOR`: Breaking changes to MCP contracts, configuration schemas, or storage compatibility.
- `MINOR`: Backward-compatible new features, executors, or installer enhancements.
- `PATCH`: Backward-compatible bug fixes, security hardening, and documentation updates.

## [1.4.3] - 2026-12-31

### Fixed
- **Path-Embedded MCP Token (`/mcp/<token>`) for Gemini Custom Connectors**: `HubRuntime.get_gemini_urls()` now generates `https://<tunnel>/mcp/<token>` so clients that strip `?token=...` query strings on MCP sub-requests remain authenticated. `RelaySecurityMiddleware` verifies the segment in constant time (`secrets.compare_digest`) and rewrites to `/mcp`, while continuing to accept `Authorization: Bearer` and `?token=` authentication.
- **Return `404` on Remote `/.well-known/*` OAuth Discovery Probes**: Remote `/.well-known/oauth-protected-resource` (and other `/.well-known/*`) probes now return `404 Not Found` instead of `403 Forbidden` so MCP clients do not falsely report an unsupported OAuth configuration.
- **Safe Non-Secret `401` Auth Logging**: Remote `/mcp*` rejections log method and presence flags (`has_bearer`, `has_query`, `has_path_token`) to `comm_logs` without ever recording token values.

## [1.4.2] - 2026-12-31

### Fixed
- **Seamless 1-Click Tailscale Funnel Onboarding**: When `tailscale funnel` prints a Tailscale activation link (`https://login.tailscale.com/f/funnel?...`), RelaySwitcher now emits `action_url` and `needs_action=True` immediately over WebSocket (instead of waiting for timeout) and extends the watchdog from `25s` to `180s` so the process stays alive waiting for browser approval. Once Funnel activates, `action_url`, `needs_action`, and the prompt message clear automatically.
- **Open Tailscale Activation in Default System Browser**: Added strictly localhost-only `POST /api/tunnel/open-action` (validating HTTPS `login.tailscale.com` / `tailscale.com` hosts only) using `webbrowser.open()` so clicking the activation button opens the user's real default browser instead of Edge WebView2.

## [1.4.1] - 2026-12-31

### Fixed
- **Non-Poisoning `dns.google` DoH Polling for Cloudflare Quick Tunnels**: Stopped querying the local Windows/WARP DNS resolver before `*.trycloudflare.com` records publish (preventing 60-second negative NXDOMAIN cache poisoning). Polling now checks `dns.google` DoH first (matching Google Gemini's resolver).
- **Wider Auto-Failover Grace Window & Patient Cloudflare Mode**: Extended `auto` mode's Cloudflare Quick propagation window from `13s` to `38s` (`8s + 10s + 10s + 10s`) so normal ~26s publications stay on Cloudflare (no 60-minute limit) instead of prematurely switching to Pinggy. Explicit `cloudflare` mode now polls patiently up to ~10 minutes without restarting or resetting the Cloudflare DNS queue.
- **Honest Local Cache Lag Classification**: `POST /api/probe` now checks `dns.google` first when local `getaddrinfo` fails and reports `dns_local_cache` (`DNS global OK`) instead of falsely claiming `NXDOMAIN`.

## [1.4.0] - 2026-12-31

### Added
- **Tailscale Funnel Permanent HTTPS Provider (`tailscale`)**: Added 1-click **Tailscale Funnel** selection (`https://<pc>.<tailnet>.ts.net`, 24/7 permanent URL without buying a domain and without a 60-minute session timeout) routed strictly to the isolated `UntrustedTunnelGatewayASGI` loopback port in foreground mode (auto-teardown on stop/quit without touching unrelated user serve/funnel rules).
- **Actionable Tailscale Onboarding Guidance**: Automatically inspects `tailscale status --json`, detects missing install, login state, missing MagicDNS, or Windows operator permissions (`tailscale set --operator=$env:USERNAME`), and surfaces a validated 1-click activation link button in the connection banner when Funnel needs initial tailnet opt-in.

## [1.3.1] - 2026-12-31

### Security
- **Socket-Level Tunnel Ingress Isolation (`UntrustedTunnelGatewayASGI`)**: Separated untrusted tunnel traffic onto its own dedicated loopback listener port (`runtime.allocate_tunnel_port()`, separate from local dashboard `:8765`). Every request arriving through any tunnel provider (Cloudflare, Pinggy, localhost.run) is unconditionally tagged `relay_untrusted_tunnel=True` at the socket layer, making it impossible to access `/`, `/api/*`, `/ws/board`, or unauthenticated `/mcp` regardless of `Host` or missing `X-Forwarded-For` headers.
- **Strict `Host` & Extended Proxy-Header Validation on Localhost**: Hardened `_is_direct_localhost()` and `/ws/board` to enforce loopback `Host` header validation (blocking reverse-proxy pass-through and DNS rebinding) and reject extended forwarding headers (`cf-ray`, `x-forwarded-host`, `x-forwarded-proto`, `via`, `true-client-ip`, `x-pinggy-client-ip`, `x-original-host`).
- **SSH Host Key Verification (TOFU)**: Replaced `StrictHostKeyChecking=no` + `UserKnownHostsFile=NUL` with `StrictHostKeyChecking=accept-new` + isolated `DATA_DIR/tunnel_known_hosts` to protect SSH tunnels against MITM key substitution.

## [1.3.0] - 2026-12-30

### Added
- **Zero-Config Multi-Provider HTTPS Tunnel Auto-Failover**: Added built-in OpenSSH reverse tunnel providers (`Pinggy` over port 443 and `localhost.run` over SSH using native Windows `ssh.exe` with an app-isolated Ed25519 key in `DATA_DIR` - zero extra binaries, zero accounts, zero browser interstitials). In default `auto` mode, when Cloudflare Quick Tunnel hits upstream DNS NXDOMAIN (`cloudflared#1835`), timeout, rate-limit, or missing binary, RelaySwitcher automatically fails over to Pinggy in seconds so users get a working HTTPS URL immediately.
- **1-Click Tunnel Provider Selector**: Added a compact provider selector (`Otomatis | Pinggy | Cloudflare Quick | localhost.run`) directly on the Gemini connection panel (`POST /api/settings` `tunnel_provider`), while preserving Cloudflare Named Tunnel as permanent-URL priority when configured.
- **Automatic End-to-End HTTPS Verification on Connect**: Added background `_auto_verify_tunnel_probe()` in `hub_core.py` lifespan to automatically verify `POST /mcp` (`tools/list`) when a fresh tunnel URL becomes DNS-ready and push live results over WebSocket.

### Fixed
- **Premature Negative DNS Cache Poisoning**: Increased Cloudflare Quick Tunnel initial DNS check delay from `1s` to `4s` and rejected local WARP sinkhole IPs (`0.0.0.0`) during IPv4 resolution checks.

## [1.2.1] - 2026-12-30

### Fixed
- **Unified Tunnel Reachability State (`effective_state`)**: Sidebar status, System Tray icon/tooltip, KPI tile, Architecture Strip, Gemini mode tag, and Copy URL button now share one truthful state (`connected` only when DNS is actually verified ready, `dns_pending` while propagating, `dns_error` when Cloudflare authoritative DNS returns NXDOMAIN).
- **Clear Stale Probe Results on Restart/Stop**: `start_tunnel()` and `POST /api/tunnel/stop` now reset `probe_last` to `null` so old tunnel failures never linger in `Tes Koneksi` after restarting.
- **Authoritative DoH NXDOMAIN Detection & Crisp Messages**: Background DNS verification and `POST /api/probe` now distinguish local DNS cache lag (`dns_local_cache`) from genuine Cloudflare `NXDOMAIN` (`dns_nxdomain`) via read-only DoH checks, broadcasting `tunnel_status` live over WebSocket.

## [1.2.0] - 2026-12-30

### Added
- **Derived `lifecycle_state` (Active vs Completed vs Archived)**: Boards and projects now compute true completion state (`active` when unarchived with incomplete/empty tasks, `completed` when all tasks are done, `archived` when archived), powering truthful `Aktif | Selesai | Dipin | Arsip | Semua` filters and KPI counts.
- **Activity Recency & Smart Default Board**: Bumps `last_activity_at` across task, subtask, review, and thread updates, sorts projects/boards/tasks by latest activity first, and opens the most recently active board on startup.
- **Card & List Disambiguation Parity**: Project-scope Kanban cards and List rows show board/phase pills, role badges, subtask progress, story points, and relative recency, plus a Sort selector (`Terbaru diubah | Prioritas | ID`).

### Fixed
- **Kanban Card Crushing & `700x900` Breakpoint**: Prevented vertical crushing in crowded Kanban columns (scrollable columns with `flex-shrink: 0` cards), fixed the `641-740px` layout collision, kept role filter chips on one scrollable horizontal row, aligned `Task Berjalan` KPI counts, and fixed dark/light control contrast (`WCAG 1.4.11`).
- **Contextual Chrome & Security Hardening**: Made topbar actions context-aware per tab, placed active OpenCode sessions above the failover policy banner, added CSWSH Origin guarding on WebSockets, hardened Swarm/update_checker edge cases, and isolated the `SkillCatalogService` unit test fixture for clean CI runners.

## [1.1.0] - 2026-12-30

### Added
- **Automatic Background Update Checking**: Checks GitHub Releases non-blockingly on app startup (~3s after launch), on network reconnect (tunnel online or browser `online` event with 60s anti-flap retry guard), and periodically every 6 hours (`update_checker.py`, `check_if_needed()`, `GET /api/update/check?trigger=online`).
- **Dismissible Update Banner & Live Notifications**: Non-intrusive top banner (`#update-banner`) appears only when a newer release exists (remembering dismissals per version in `sessionStorage`), updated live over WS/SSE `update_status` events.
- **System Tray Update Shortcut**: Added `Cek Pembaruan...` menu item in the Windows System Tray opening Settings directly.

## [1.0.0] - 2026-12-30

Initial public open-source release of **RelaySwitcher** by **PogungSoftwareHouseTeam (PSHT)**.

### Added
- **Multi-Executor Satu Jiwa Core**: Local-first Python + Starlette MCP Streamable HTTP server (`127.0.0.1:8765/mcp`) with native `pywebview` window, `pystray` system tray, SQLite WAL Kanban store (`kanban_store.py`), shared context envelopes (`context_envelope.py`), workspace filesystem sandbox (`workspace_fs.py`), 32-role registry (`roles_registry.py`), and 270-skill local catalog (`skill_catalog.py`).
- **Cross-Executor Swarm Orchestration**: MCP tool #16 `orchestrate_swarm` and `SwarmOrchestrator` (`swarm_orchestrator.py`, `/api/swarm/*`) supporting file-ownership conflict rejection, bounded parallel OpenCode specialist sub-agents with benchmark-ranked free-tier 429 failover, Antigravity/Gemini dispatch, `review_worker` auto-respawn, and `stop_swarm`.
- **Benchmark-Backed Free OpenCode Model Ranking**: Live discovery via `opencode` CLI (`opencode_dispatcher.py`), strict free-tier filtering (`opencode_free_only`), published reasoning/coding benchmark prioritization (`BENCHMARK_REGISTRY`) with explicit `verified`, `partial`, and `unverified` (stealth) status badges, cooldown tracking, and live session logs.
- **AGY Live + Honest Two-Window Gemini Quota Tracker**: Side-by-side live Antigravity CLI model quota (`agy_capabilities.py`) and consumer Gemini Web/Desktop percentage-used tracker (`gemini_quota.py`, `Penggunaan saat ini` + `Batas mingguan` windows with independent reset countdowns, no cookie scraping).
- **Zero-CLI Bundled Windows Installer & Dependency Manager**: Reproducible PyInstaller + Inno Setup 6 pipeline (`packaging/`) embedding **PogungSoftwareHouseTeam (PSHT)** PE `VSVersionInfo` metadata, optional Authenticode signing (`INNO_SIGNTOOL_CMD`), and official bundled Cloudflare `cloudflared.exe` (Apache-2.0, `THIRD_PARTY_NOTICES.md`) for both `.exe` installer and portable `.zip`. Includes `DependencyManager` (`dependency_manager.py`, `/api/deps/*`) with `bundled > managed > system` priority, strict HTTPS downloader, and non-destructive OpenCode MCP config merging with `.bak` backups.
- **GitHub Releases Update Checker**: Read-only HTTPS checker (`update_checker.py`, `GET /api/update/check`) pinned to `api.github.com` with semver comparison, 3600s cache, zero telemetry, and Settings UI card.
- **Fluid Light/Dark Desktop UI**: Self-hosted fonts (`Plus Jakarta Sans`, `IBM Plex Mono`), full-page Project & Board directory, Dependency Readiness card (`Koneksi`), Swarm & Sub-Agent Monitor (`OpenCode`), OpenCode free-model ranking view, two-window Gemini tracker, and PSHT publisher attribution.
- **Open-Source Foundation & CI/CD**: MIT License, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `THIRD_PARTY_NOTICES.md`, issue/PR templates, publish/secret guard (`scripts/publish_guard.py`), GitHub Actions CI matrix (`ubuntu-latest` + `windows-latest`), and tag-based Windows release workflow.

### Security
- Dashboard and management REST APIs strictly bind to `127.0.0.1` (`403` on remote headers); only Bearer-authenticated `/mcp` is exposed over the Cloudflare Quick Tunnel.
- Strict prohibition against IP/WARP rotation, rate-limit evasion, and browser cookie scraping.
- Frozen-mode `APP_DIR` vs `DATA_DIR` (`%LOCALAPPDATA%\RelaySwitcher\data`) separation keeps user databases, logs, and settings preserved across upgrades.
