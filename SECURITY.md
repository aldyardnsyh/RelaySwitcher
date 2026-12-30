# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| 5.0.x | Yes |
| < 5.0.0 | No |

## Security Architecture

RelaySwitcher is designed for local-first desktop orchestration with minimal exposed surface:

- **Localhost-only dashboard and management API**: Web UI routes and admin REST endpoints bind to `127.0.0.1`. Do not expose the management UI port directly to the public internet.
- **Bearer-authenticated remote `/mcp`**: Remote connections via Cloudflare Quick Tunnel target only the `/mcp` endpoint and require a Bearer token configured locally in `config.json`.
- **Workspace path traversal guards**: File access helpers validate and constrain paths to registered workspace roots.
- **Anti-SSRF protections**: Local probe and health-check routines reject unintended external or unsafe redirect targets.
- **No credential or cookie scraping**: RelaySwitcher does not read browser cookies, session stores, or undocumented consumer endpoints to estimate Gemini Web quotas.
- **No rate-limit evasion**: RelaySwitcher strictly prohibits IP rotation, WARP/VPN cycling, or automated abuse to bypass provider quotas. Failover relies only on sanctioned free-tier model switching and manual/orchestrated executor handoffs.

## Secret Hygiene

Never commit or share:

- `config.json` (contains local Bearer tokens and settings)
- `hub.db*` (contains local projects, tasks, and logs)
- `bridge_state.json`, `logs/`, `*.log`, `*.pid`
- Personal absolute file paths in screenshots or issue reports

## Reporting a Vulnerability

Do **not** open a public GitHub issue for security vulnerabilities.

Instead, use GitHub's **Private Vulnerability Reporting** feature on the repository (`Security` tab -> `Report a vulnerability`), or contact the maintainer privately if private reporting is unavailable.

Please include:

1. Affected version and OS.
2. Clear reproduction steps or proof of concept.
3. Potential impact (for example: token leak, localhost bypass, path traversal).
4. Any suggested remediation.

You can expect an initial acknowledgment within 7 days and a follow-up status update as the issue is triaged and fixed.
