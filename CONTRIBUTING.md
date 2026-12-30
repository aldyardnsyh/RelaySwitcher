# Contributing to RelaySwitcher

Thanks for contributing to RelaySwitcher. Keep changes focused, verifiable, and honest about platform limits.

## Development Setup

```powershell
git clone https://github.com/aldyardnsyh/RelaySwitcher.git
cd RelaySwitcher
uv sync
```

Run the checks below before opening a pull request:

```powershell
uv run python -m unittest discover -s tests -p "test_*.py"
node --check ui/app.js
```

## Commit Messages (Conventional Commits)

Use atomic commits that match a single logical change:

- `feat`: new user-facing capability or module
- `fix`: bug fix or regression repair
- `docs`: documentation and research updates
- `refactor`: structural change without changing behavior
- `test`: unit, integration, migration, or security tests
- `ci`: GitHub Actions workflows and automation
- `chore`: repo maintenance, packaging, dependencies

Examples:

```text
feat(opencode): rank free-tier models by reasoning and context length
fix(tunnel): handle early cloudflared exit without leaving stale PID
docs(oss): clarify manual source policy for Gemini Web quota
```

## Pull Request Expectations

1. Keep PRs scoped to one task or closely related fix.
2. Add or update unit tests for behavioral changes.
3. Never commit runtime or personal data:
   - `hub.db`, `hub.db-wal`, `hub.db-shm`
   - `config.json`, `bridge_state.json`
   - `logs/`, `*.log`, `*.pid`, `*.lnk`
   - API keys, Bearer tokens, cookies, or personal absolute paths
4. Respect the project policy against rate-limit evasion, IP/WARP rotation, and browser cookie scraping.
5. Keep UI copy, code comments, and docs free of placeholder claims and unverified metrics.

## Reporting Bugs and Requesting Features

Use the templates under `.github/ISSUE_TEMPLATE/` and include reproduction steps, OS/Python versions, and sanitized logs only (redact tokens and local user paths).
