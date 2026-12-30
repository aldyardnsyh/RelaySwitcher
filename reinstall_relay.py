"""Clean uninstall, reinstall, relaunch, and live verification for Relay.

Preserves user data (`hub.db`, `config.json`) while cleanly removing and reinstalling:
- Desktop, Start Menu, and Startup shortcuts (with fresh Bright Navy icons + SHChangeNotify)
- Antigravity `mcp_config.json` entry (`gemini-agy-hub`)
- Antigravity `hooks.json` SessionStart hook (`relay-bridge`) & global `relay-executor` skill
- Stale `__pycache__` directories (outside `.venv`)

Run anytime after updating Relay:
    uv run python reinstall_relay.py
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import hub_core
import install_shortcuts
from agy_dispatcher import AgyBridgeManager

EXPECTED_VERSION = "1.1.0"
EXPECTED_ROLE_SUBSET = {"crawler", "researcher", "analyst", "fact-checker", "planner", "communicator"}
EXPECTED_ROLE_COUNT_MIN = 19
EXPECTED_TOOL_COUNT = 16

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _http_json(url: str, method: str = "GET", payload: dict | None = None, timeout: float = 12.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_text(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, method="GET")
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _stop_running_processes(port: int) -> None:
    my_pid = os.getpid()
    ps = (
        "$myPid = " + str(my_pid) + "; "
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.ProcessId -ne $myPid -and "
        "$_.CommandLine -match 'gemini-agy-mcp-hub' -and "
        "$_.CommandLine -match 'app\\.py' "
        "} | ForEach-Object { "
        "Write-Output \"KILL_RELAY:$($_.ProcessId)\"; "
        "Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue "
        "}"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    for line in (res.stdout or "").splitlines():
        if line.strip():
            print(f"  {line.strip()}")

    pid_file = APP_DIR / "cloudflared.pid"
    if pid_file.is_file():
        try:
            raw_pid = pid_file.read_text(encoding="utf-8").strip()
            if raw_pid.isdigit():
                cf_pid = int(raw_pid)
                subprocess.run(
                    ["taskkill", "/PID", str(cf_pid), "/F", "/T"],
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                print(f"  KILL_CLOUDFLARED:{cf_pid}")
        except Exception as exc:
            print(f"  WARN stopping cloudflared.pid: {exc}")
        finally:
            pid_file.unlink(missing_ok=True)

    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if not _is_port_open(port):
            break
        time.sleep(0.25)

    if _is_port_open(port):
        raise RuntimeError(f"Port {port} is still open after stopping Relay processes.")
    print(f"  [PASS] Port {port} is free.")


def _shortcut_targets() -> tuple[list[Path], list[Path]]:
    desktop_dir = install_shortcuts._get_desktop_dir()
    programs_dir = (
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
    )
    startup_dir = programs_dir / "Startup"

    core_shortcuts = [
        desktop_dir / "RelaySwitcher.lnk",
        programs_dir / "RelaySwitcher.lnk",
        desktop_dir / "Relay.lnk",
        programs_dir / "Relay.lnk",
    ]
    for legacy_name in ("RelaySwitcher.lnk", "Relay.lnk"):
        default_desktop = Path(os.environ.get("USERPROFILE", "")) / "Desktop" / legacy_name
        if default_desktop.resolve() not in {p.resolve() for p in core_shortcuts}:
            core_shortcuts.append(default_desktop)

    startup_shortcuts = [startup_dir / name for name in install_shortcuts.STARTUP_SHORTCUT_NAMES]
    return core_shortcuts, startup_shortcuts


def _clean_pycache() -> int:
    removed = 0
    candidates = [
        APP_DIR / "__pycache__",
        APP_DIR / "assets" / "__pycache__",
        APP_DIR / "hooks" / "__pycache__",
    ]
    for path in candidates:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed


def phase_uninstall(local_mcp_url: str, port: int) -> bool:
    print("[UNINSTALL] Stopping running Relay and removing integrations (preserving hub.db & config.json)...")
    _stop_running_processes(port)

    had_startup = hub_core.is_startup_enabled()
    core_shortcuts, startup_shortcuts = _shortcut_targets()
    for sc in core_shortcuts + startup_shortcuts:
        if sc.is_file():
            sc.unlink()
            print(f"  Removed shortcut: {sc}")

    mcp_res = hub_core.uninstall_antigravity_config(local_mcp_url)
    print(f"  Removed MCP config from {len(mcp_res.get('updated', []))} file(s).")

    bridge = AgyBridgeManager(APP_DIR)
    auto_res = bridge.uninstall_automation()
    if not auto_res.get("ok"):
        raise RuntimeError(f"uninstall_automation failed: {auto_res.get('error')}")
    print(
        f"  Removed hook={auto_res.get('removed_hook')}, skill={auto_res.get('removed_skill')}."
    )

    py_cnt = _clean_pycache()
    print(f"  Cleaned {py_cnt} __pycache__ directory(ies).")

    # Verify clean uninstall state
    assert hub_core.inspect_antigravity_config(local_mcp_url)["installed"] is False, (
        "MCP config still reports installed after uninstall!"
    )
    b_status = bridge.status(verify=False)
    assert b_status["hook_installed"] is False, "SessionStart hook still installed after uninstall!"
    assert b_status["skill_installed"] is False, "relay-executor skill still installed after uninstall!"
    for sc in core_shortcuts:
        assert not sc.exists(), f"Shortcut still exists after uninstall: {sc}"
    print("  [PASS] Uninstall verified clean (shortcuts, MCP config, hook, skill removed).")
    return had_startup


def phase_reinstall(local_mcp_url: str, port: int, had_startup: bool) -> None:
    print("[REINSTALL] Reinstalling Relay shortcuts, MCP config, hook, skill, and DB migrations...")
    created_shortcuts = install_shortcuts.install_shortcuts()
    for sc in created_shortcuts:
        print(f"  Created shortcut: {sc}")

    if had_startup:
        hub_core.set_startup_enabled(True)
        print("  Restored Startup shortcut.")

    mcp_res = hub_core.install_antigravity_config(local_mcp_url)
    if not mcp_res.get("ok"):
        raise RuntimeError(f"install_antigravity_config failed: {mcp_res}")
    print(f"  Installed MCP config into {len(mcp_res.get('updated', []))} file(s).")

    bridge = AgyBridgeManager(APP_DIR)
    auto_res = bridge.install_automation(hub_port=port)
    if not auto_res.get("ok"):
        raise RuntimeError(f"install_automation failed: {auto_res.get('error')}")
    print(f"  Installed hook ({auto_res.get('hooks_json')}) and skill ({auto_res.get('skill_path')}).")

    hub_core.init_db()
    print("  [PASS] Non-destructive DB migration applied (hub.db preserved).")


def phase_launch(port: int) -> None:
    print("[LAUNCH] Starting Relay fresh via Launch-Relay.vbs...")
    vbs_path = APP_DIR / "Launch-Relay.vbs"
    if not vbs_path.is_file():
        raise FileNotFoundError(f"Missing launcher: {vbs_path}")

    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        ["wscript.exe", str(vbs_path)],
        cwd=str(APP_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )

    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20.0
    last_err = ""
    while time.monotonic() < deadline:
        try:
            st = _http_json(f"{base}/api/state", timeout=2.0)
            if isinstance(st, dict) and st.get("app"):
                print(f"  [PASS] Relay HTTP server is live at {base} (version={st['app'].get('version')}).")
                return
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Relay did not start at {base} within 20s. Last error: {last_err}")


def phase_verify(port: int) -> None:
    base = f"http://127.0.0.1:{port}"
    print(f"[VERIFY] Running live checks against {base}...")

    # Re-register Antigravity bridge immediately if env vars are present
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if ls_addr and csrf:
        try:
            reg = _http_json(
                f"{base}/api/antigravity/register-bridge",
                method="POST",
                payload={"ls_address": ls_addr, "csrf_token": csrf, "project_id": proj},
                timeout=5.0,
            )
            print(f"  [PASS] Auto-Dispatch Bridge re-registered (ok={reg.get('ok')}).")
        except Exception as exc:
            print(f"  [WARN] Bridge re-registration skipped: {exc}")

    # Wait up to 18s for tunnel to reach connected or error
    tunnel_state = "connecting"
    st: dict = {}
    deadline = time.monotonic() + 18.0
    while time.monotonic() < deadline:
        st = _http_json(f"{base}/api/state", timeout=4.0)
        tunnel_state = str((st.get("tunnel") or {}).get("state") or "")
        if tunnel_state in ("connected", "error"):
            break
        time.sleep(1.0)

    # 1. Version & integration state
    assert st["app"]["version"] == EXPECTED_VERSION, f"Expected version {EXPECTED_VERSION}, got {st['app']['version']}"
    print(f"  [PASS] Version: {st['app']['version']}")

    assert st["antigravity"]["installed"] is True, "Antigravity MCP config not installed!"
    print("  [PASS] Antigravity MCP config: installed=True")

    bridge_st = st.get("agy_bridge") or {}
    assert bridge_st.get("hook_installed") is True, "SessionStart hook not installed!"
    assert bridge_st.get("skill_installed") is True, "relay-executor skill not installed!"
    print(
        f"  [PASS] Auto-Dispatch Bridge: hook=True, skill=True, connected={bridge_st.get('connected')}"
    )

    # 2. Roles (core + dynamic skill-cluster roles)
    roles_resp = _http_json(f"{base}/api/roles", timeout=5.0)
    roles = roles_resp.get("roles") or []
    role_ids = {r.get("id") for r in roles}
    assert len(roles) >= EXPECTED_ROLE_COUNT_MIN, f"Expected >= {EXPECTED_ROLE_COUNT_MIN} roles, got {len(roles)}"
    assert EXPECTED_ROLE_SUBSET.issubset(role_ids), f"Missing roles: {EXPECTED_ROLE_SUBSET - role_ids}"
    print(f"  [PASS] Roles: {len(roles)} total roles (core + dynamic skill clusters)")

    # 2b. Skill Catalog
    skills_resp = _http_json(f"{base}/api/skills", timeout=8.0)
    assert int(skills_resp.get("total_skills") or 0) >= 1, "Expected discovered local skills >= 1"
    assert int(skills_resp.get("total_clusters") or 0) >= 1, "Expected active skill clusters >= 1"
    print(
        f"  [PASS] Skills: {skills_resp.get('total_skills')} local skills across "
        f"{skills_resp.get('total_clusters')} clusters and {len(skills_resp.get('providers') or [])} providers"
    )

    # 3. Boards schema
    boards_resp = _http_json(f"{base}/api/boards", timeout=5.0)
    boards = boards_resp.get("boards") or []
    assert len(boards) >= 1, "Expected at least 1 board in hub.db"
    for b in boards:
        assert "pinned" in b and "archived" in b, f"Board #{b.get('id')} missing pinned/archived keys!"
    print(f"  [PASS] Boards: {len(boards)} board(s), all with pinned/archived fields.")

    # 4. Gem prompt
    gem_resp = _http_json(f"{base}/api/gem-prompt", timeout=5.0)
    gem_prompt = str(gem_resp.get("prompt") or "")
    assert "crawler" in gem_prompt and "communicator" in gem_prompt, "Gem prompt missing new roles!"
    print("  [PASS] Gem prompt includes new v3.2 pipeline roles.")

    # 5. Live UI HTML
    html = _http_text(f"{base}/", timeout=5.0)
    assert 'id="btn-board-picker"' in html and 'id="board-picker-dialog"' in html, (
        "Live HTML missing Board Switcher elements!"
    )
    assert 'id="tab-projects"' in html and 'id="panel-projects"' in html, (
        "Live HTML missing v4.2 Project & Board view!"
    )
    assert 'id="tab-opencode"' in html and 'id="panel-opencode"' in html, (
        "Live HTML missing v4.2 OpenCode Live Sessions view!"
    )
    assert 'id="card-agy-capabilities"' in html and 'id="panel-skills"' in html, (
        "Live HTML missing AGY capabilities or Skill & Role panel!"
    )
    assert 'id="sidebar-project-tree"' not in html and 'id="btn-sidebar-new-task"' not in html and 'id="input-agy-quota"' not in html, (
        "Live HTML still has removed cramped sidebar tree, redundant new-task button, or manual quota input!"
    )
    print("  [PASS] Live HTML verified clean (v4.2 Project & Board view, OpenCode view, clean sidebar).")

    # 5b. v4.2 OpenCode observability & Tunnel diagnostics endpoints
    oc_sess = _http_json(f"{base}/api/opencode/sessions", timeout=5.0)
    assert oc_sess.get("ok") is True and isinstance(oc_sess.get("sessions"), list), (
        f"Unexpected /api/opencode/sessions payload: {oc_sess}"
    )
    oc_models = _http_json(f"{base}/api/opencode/models", timeout=25.0)
    assert isinstance(oc_models.get("models"), list) and "cooldowns" in oc_models, (
        f"Unexpected /api/opencode/models payload: {oc_models}"
    )
    assert isinstance(oc_models.get("free_models"), list) and "recommended_primary_free" in oc_models, (
        f"Missing v5.0 free_models ranking fields in /api/opencode/models: {list(oc_models.keys())}"
    )
    gq = _http_json(f"{base}/api/gemini/quota", timeout=5.0)
    assert (
        gq.get("ok") is True
        and gq.get("is_live") is False
        and gq.get("cookie_scraping_enabled") is False
        and "current_used_pct" in gq
        and "weekly_used_pct" in gq
    ), f"Unexpected /api/gemini/quota payload: {gq}"
    upd = _http_json(f"{base}/api/update/check", timeout=10.0)
    assert "current_version" in upd and "update_available" in upd and "source" in upd, (
        f"Unexpected /api/update/check payload: {upd}"
    )
    deps = _http_json(f"{base}/api/deps/status", timeout=8.0)
    assert deps.get("ok") is True and "cloudflared" in deps and "opencode" in deps and "antigravity" in deps, (
        f"Unexpected /api/deps/status payload: {deps}"
    )
    swarms = _http_json(f"{base}/api/swarm/runs", timeout=5.0)
    assert swarms.get("ok") is True and isinstance(swarms.get("swarms"), list), (
        f"Unexpected /api/swarm/runs payload: {swarms}"
    )
    assert st["app"].get("publisher") == "PogungSoftwareHouseTeam (PSHT)", (
        f"Missing PSHT publisher metadata: {st['app']}"
    )
    diag = _http_json(f"{base}/api/tunnel/diagnose", method="POST", timeout=15.0)
    assert "binary_found" in diag and "dns_status" in diag and "recommended_action" in diag, (
        f"Unexpected /api/tunnel/diagnose payload: {diag}"
    )
    print(
        f"  [PASS] v5.0 endpoints: opencode_sessions={len(oc_sess['sessions'])}, "
        f"opencode_models={len(oc_models['models'])} (free={len(oc_models['free_models'])}, "
        f"primary={oc_models.get('recommended_primary_free')}), "
        f"gemini_quota_tier={gq.get('plan_tier')}, tunnel_diag_dns={diag.get('dns_status')}"
    )

    # 6. Probe MCP tools
    probe = _http_json(f"{base}/api/probe", method="POST", timeout=20.0)
    local_p = probe.get("local") or {}
    remote_p = probe.get("remote") or {}
    if not remote_p.get("ok") and tunnel_state == "connected":
        time.sleep(3.0)
        probe = _http_json(f"{base}/api/probe", method="POST", timeout=20.0)
        local_p = probe.get("local") or {}
        remote_p = probe.get("remote") or {}

    assert local_p.get("ok") is True, f"Local MCP probe failed: {local_p}"
    assert local_p.get("tool_count") == EXPECTED_TOOL_COUNT, (
        f"Expected {EXPECTED_TOOL_COUNT} MCP tools, got {local_p.get('tool_count')}"
    )
    print(
        f"  [PASS] Local MCP probe: ok=True, tools={local_p.get('tool_count')}, latency={local_p.get('latency_ms')}ms"
    )
    print(
        f"  [INFO] Tunnel state={tunnel_state}, remote probe: ok={remote_p.get('ok')}, "
        f"tools={remote_p.get('tool_count')}, latency={remote_p.get('latency_ms')}ms"
        + (f", error={remote_p.get('error')}" if remote_p.get("error") else "")
    )

    # 7. Files on disk
    desktop_dir = install_shortcuts._get_desktop_dir()
    programs_dir = (
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
    )
    assert (desktop_dir / "RelaySwitcher.lnk").is_file(), "Desktop RelaySwitcher.lnk missing!"
    assert (programs_dir / "RelaySwitcher.lnk").is_file(), "Start Menu RelaySwitcher.lnk missing!"
    assert not (desktop_dir / "Relay.lnk").exists(), "Legacy Desktop Relay.lnk should be removed!"
    skill_path = Path.home() / ".gemini" / "config" / "skills" / "relay-executor" / "SKILL.md"
    skill_text = skill_path.read_text(encoding="utf-8") if skill_path.is_file() else ""
    assert skill_path.is_file() and ("v4.2" in skill_text or "v4.0" in skill_text), (
        "SKILL.md missing or not updated to v4.2/v4.0!"
    )
    assert (APP_DIR / "hub.db").is_file(), "hub.db missing!"
    assert (APP_DIR / "config.json").is_file(), "config.json missing!"
    print("  [PASS] Shortcuts, SKILL.md (v4.2/v4.0), hub.db, and config.json all verified on disk.")


def main() -> int:
    cfg = hub_core.load_config()
    port = int(cfg.get("port", 8765))
    local_mcp_url = f"http://127.0.0.1:{port}/mcp"

    had_startup = phase_uninstall(local_mcp_url, port)
    phase_reinstall(local_mcp_url, port, had_startup)
    phase_launch(port)
    phase_verify(port)
    print("[DONE] RelaySwitcher v5.0 clean reinstall & live verification succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
