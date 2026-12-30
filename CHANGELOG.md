# Changelog

All notable changes to RelaySwitcher are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [5.0.0] - 2026-12-30

### Added
- Publisher and Windows PE metadata for **PogungSoftwareHouseTeam (PSHT)** (`packaging/version_info.py`, `RelaySwitcher.spec`, `RelaySwitcher.iss`, `LICENSE`, `pyproject.toml`), with optional Authenticode signing support (`INNO_SIGNTOOL_CMD` / `#ifdef SignToolCmd`).
- Zero-CLI bundled `cloudflared.exe` build pipeline (`THIRD_PARTY_NOTICES.md`, `packaging/build_installer.py`, `.github/workflows/release.yml`) staging official Cloudflare `cloudflared` (Apache-2.0) into gitignored `build/vendor/bin/cloudflared.exe` for both the Windows installer and portable zip.
- Dependency Manager (`dependency_manager.py`, `GET /api/deps/status`, `POST /api/deps/install-cloudflared`, `POST /api/deps/configure-opencode`) with strict `bundled > managed > system` `cloudflared` lookup priority, pinned HTTPS official downloader with PE/`--version` checks, and non-destructive OpenCode MCP config merging with `.bak` backups.
- Cross-executor Swarm & Sub-Agent orchestration (`swarm_orchestrator.py`, MCP tool #16 `orchestrate_swarm`, `/api/swarm/*`) with file-ownership conflict rejection, bounded parallel OpenCode sub-agents with benchmark-ranked free-tier 429 failover, AGY/Gemini dispatch, `review_worker` auto-respawn, and `stop_swarm`.
- Dependency Readiness card (`Koneksi`), Swarm & Sub-Agent Monitor (`OpenCode`), and PSHT publisher/copyright display (`Pengaturan` + sidebar footer).
- Open-source repository foundation: MIT License, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, issue/PR templates, and GitHub Actions CI/Release workflows.
- Windows installer packaging pipeline (`packaging/RelaySwitcher.spec`, `packaging/RelaySwitcher.iss`, `packaging/build_installer.py`) producing per-user `RelaySwitcher-Setup-<version>-win64.exe` (zero admin UAC), portable `.zip`, and `SHA256SUMS.txt` on `v*.*.*` tags via `windows-latest`.
- Read-only GitHub Releases update checker (`update_checker.py`, `GET /api/update/check`) with strict `api.github.com` HTTPS host pinning, semver comparison, 3600s cache, zero telemetry, and Settings UI card.
- Benchmark-first free-tier OpenCode model discovery and ranking (`is_free_model`, `rank_free_models`, `BENCHMARK_REGISTRY`, `opencode_free_only` config) prioritizing verified coding/reasoning benchmarks over raw context window size, with explicit `verified`, `partial`, and `unverified` (stealth) status badges, cooldown tracking, and live refresh.
- Honest two-window Gemini Web/Desktop quota tracker (`gemini_quota.py`, `GET/POST /api/gemini/quota`) matching Gemini's `Penggunaan saat ini` and `Batas mingguan` percentage-used windows with independent reset countdowns, separated from live Antigravity CLI Gemini bucket usage, with explicit `manual`, `event_429`, and `agy_shared` sources and no browser cookie scraping.
- Frozen-mode `APP_DIR` vs `DATA_DIR` (`%LOCALAPPDATA%\RelaySwitcher\data`) path separation in `hub_core.py` so PyInstaller builds preserve user data across upgrades.
- Research documentation comparing desktop app stacks (Tauri v2 vs Wails vs Go+Rust hybrid vs Python), Gemini quota visibility, and benchmark-backed OpenCode free-model ranking (`docs/research/`).

### Changed
- Rebranded application, MCP server title, and desktop UI to **RelaySwitcher** while keeping the MCP server key `gemini-agy-hub` for backward compatibility with existing configs.
- Aligned the `Salin Log` header action cleanly inside the communication and tunnel log view.

### Fixed
- Guarded `stop_session(task_id)` in OpenCode dispatcher against boolean task IDs.

## [4.2.0] - Prior Architecture Baseline

Summary of capabilities carried into RelaySwitcher v5.0.0:
- Local-first Python + Starlette MCP Streamable HTTP server (`127.0.0.1:8765/mcp`) with `pywebview` native window and `pystray` system tray.
- SQLite WAL Kanban store (`kanban_store.py`) with context envelopes (`context_envelope.py`) for multi-executor task continuity across Gemini, Antigravity Desktop, and OpenCode.
- Hardened Cloudflare Quick Tunnel manager (`cloudflared_manager.py`) with lifecycle tracking and diagnostics.
- Antigravity capability/quota inspection (`agy_capabilities.py`), dispatcher (`agy_dispatcher.py`), and workspace filesystem sandbox (`workspace_fs.py`).
- Role registry (`roles_registry.py`), local skill catalog (`skill_catalog.py`), and fluid Light/Dark dashboard UI (`ui/`).
