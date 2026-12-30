# Changelog

All notable changes to RelaySwitcher are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [5.0.0] - 2026-12-30

### Added
- Open-source repository foundation: MIT License, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, issue/PR templates, and GitHub Actions CI/Release workflows.
- Dynamic free-tier OpenCode model discovery and ranking (`is_free_model`, `rank_free_models`, `opencode_free_only` config) with reasoning/thinking priority, context-window fallback chain, cooldown tracking, and live refresh.
- Honest Gemini Web/Desktop quota and reset tracker (`gemini_quota.py` + `GET/POST /api/gemini/quota`) separated from live Antigravity CLI Gemini bucket usage, with explicit `manual`, `event_429`, and `agy_shared` sources and no browser cookie scraping.
- Research documentation comparing desktop app stacks (Tauri v2 vs Wails vs Go+Rust hybrid vs Python), Gemini quota visibility, and OpenCode free-model rotation (`docs/research/`).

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
