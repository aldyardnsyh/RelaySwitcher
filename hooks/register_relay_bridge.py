"""Antigravity SessionStart hook that registers the live language server bridge with Relay.

Must stay fast (<100ms), fail open silently, always print `{}` to stdout, and exit 0.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

DEFAULT_HUB_PORT = 8765
REQUEST_TIMEOUT_SECONDS = 1.5


def _register_bridge() -> None:
    ls_address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if not ls_address or not csrf_token:
        return

    port_raw = os.environ.get("RELAY_HUB_PORT", "").strip()
    try:
        hub_port = int(port_raw) if port_raw else DEFAULT_HUB_PORT
    except ValueError:
        hub_port = DEFAULT_HUB_PORT

    payload = json.dumps(
        {
            "ls_address": ls_address,
            "csrf_token": csrf_token,
            "project_id": project_id,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        url=f"http://127.0.0.1:{hub_port}/api/antigravity/register-bridge",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        resp.read(256)


def main() -> int:
    try:
        # Consume stdin payload if provided so Antigravity never hits a broken pipe.
        if not sys.stdin.isatty():
            sys.stdin.read()
    except Exception:
        pass

    try:
        _register_bridge()
    except Exception:
        # Always fail open silently so session startup is never disrupted.
        pass

    sys.stdout.write("{}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
