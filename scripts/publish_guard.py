"""Publish and secret guard for RelaySwitcher.

Fails with a non-zero exit code if any git-tracked (or staged) file violates
open-source publishing hygiene rules:
  - Internal directories (docs/research/, scratch/)
  - Forbidden runtime/user/cert files (hub.db*, config.json, .env*, *.pfx, etc.)
  - Tracked binary executables/archives (*.exe, *.msi, *.zip, *.dll)
  - Hardcoded personal user paths (C:\\Users\\<real_user>, D:\\Riset Pribadi)
  - Secret/token patterns (private keys, PATs, API keys, tunnel tokens)
  - Em/en dashes in code, config, and workflow files
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

FORBIDDEN_PATH_RE = re.compile(
    r"(^|/)(docs/research/|scratch/|obsidian_vault/|hub\.db.*|config\.json|bridge_state\.json|"
    r"relay_tunnel_ed25519.*|tunnel_known_hosts.*|"
    r"\.env(\..*)?|.*\.local\..*|.*\.log|.*\.pid|.*\.lnk|.*\.pfx|.*\.pem|.*\.key|"
    r".*\.exe|.*\.msi|.*\.zip|.*\.dll)$",
    re.IGNORECASE,
)

ALLOWED_USER_PATH_NAMES = frozenset({"you", "user", "username", "runner", "runneradmin", "example", "public", "default"})

PERSONAL_USER_RE = re.compile(r"(?i)\bc:[\\/]+users[\\/]+([a-z0-9._-]+)")
PRIVATE_DRIVE_RE = re.compile(r"(?i)\bd:[\\/]+riset\s+pribadi\b")

SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer_literal", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{28,}")),
    ("cloudflare_tunnel_token", re.compile(r"\beyJhIjoi[A-Za-z0-9_-]{24,}")),
]

TEXT_EXTS = {".py", ".js", ".css", ".html", ".md", ".yml", ".yaml", ".toml", ".vbs", ".json", ".svg", ".txt", ".iss", ".spec"}
DASH_CHECK_EXTS = {".py", ".js", ".css", ".html", ".yml", ".yaml", ".vbs", ".iss", ".spec"}
SELF_SKIP = {"scripts/publish_guard.py", ".github/workflows/ci.yml"}


def list_files() -> list[str]:
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    staged = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=ROOT, text=True).splitlines()
    return sorted({p.strip().replace("\\", "/") for p in (*tracked, *staged) if p.strip()})


def main() -> int:
    files = list_files()
    errors: list[str] = []

    for rel in files:
        if FORBIDDEN_PATH_RE.search(rel):
            errors.append(f"FORBIDDEN_PATH: {rel}")
            continue

        if rel in SELF_SKIP:
            continue

        path = ROOT / rel
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_EXTS and path.name not in {"LICENSE", ".gitignore"}:
            continue

        content = path.read_text(encoding="utf-8", errors="ignore")
        for line_no, line in enumerate(content.splitlines(), 1):
            for m in PERSONAL_USER_RE.finditer(line):
                user_name = m.group(1).lower()
                if user_name not in ALLOWED_USER_PATH_NAMES:
                    errors.append(f"PERSONAL_PATH ({m.group(0)}): {rel}:{line_no}")
            if PRIVATE_DRIVE_RE.search(line):
                errors.append(f"PRIVATE_DRIVE_PATH: {rel}:{line_no}")
            for label, pat in SECRET_PATTERNS:
                if pat.search(line):
                    errors.append(f"SECRET_{label.upper()}: {rel}:{line_no}")
            if path.suffix.lower() in DASH_CHECK_EXTS and ("\u2014" in line or "\u2013" in line):
                errors.append(f"EM_EN_DASH: {rel}:{line_no}")

    if errors:
        print("PUBLISH GUARD FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"PUBLISH GUARD PASSED across {len(files)} tracked/staged files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
