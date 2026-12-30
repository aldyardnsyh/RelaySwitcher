"""Core MCP Hub + localhost-only Control API for Relay Desktop & System Tray app."""

from __future__ import annotations

import asyncio
import base64
from io import BytesIO
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
import webbrowser
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import Icon
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from agy_capabilities import AgyCapabilityService
from cloudflared_manager import (
    VALID_TUNNEL_PROVIDERS,
    CloudflaredManager,
    _check_authoritative_doh,
    _check_google_doh,
    compute_effective_tunnel_state,
    provider_display_label,
)
from dependency_manager import DependencyManager
from gemini_quota import GeminiQuotaTracker
from swarm_orchestrator import SwarmOrchestrator
from update_checker import UpdateCheckerService
from context_envelope import (
    MAX_IMAGE_BYTES,
    MAX_REFERENCES,
    build_context_envelope,
    render_gemini_work_order,
    render_with_budget,
    vision_gaps,
)
from kanban_store import (
    MAX_DESCRIPTION_LEN,
    MAX_LOCATION_PATH_LEN,
    MAX_LOCATION_URL_LEN,
    MAX_NAME_LEN,
    KanbanStore,
)
from opencode_dispatcher import (
    DEFAULT_MODEL as OPENCODE_DEFAULT_MODEL,
    OpenCodeExecutorManager,
    build_opencode_prompt,
    ensure_mcp_config,
    parse_rate_limit as parse_opencode_rate_limit,
    resolve_agent as resolve_opencode_agent,
)
from roles_registry import (
    build_gem_orchestrator_prompt,
    get_role,
    list_roles,
    normalize_role,
    recommend_model_tier,
    report_requirements,
)
from skill_catalog import get_skill_catalog_service
from workspace_fs import run_workspace_fs, validate_path_in_roots

try:
    from agy_dispatcher import AgyBridgeManager
except Exception:
    AgyBridgeManager = None  # type: ignore[assignment,misc]

APP_VERSION = "1.4.3"
APP_PUBLISHER = "PogungSoftwareHouseTeam (PSHT)"
APP_COPYRIGHT = "Copyright (c) 2026 PogungSoftwareHouseTeam (PSHT)"

IS_FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)).resolve()
DATA_DIR = Path(
    os.environ.get("RELAY_DATA_DIR")
    or ((Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RelaySwitcher" / "data") if IS_FROZEN else APP_DIR)
).resolve()
UI_DIR = APP_DIR / "ui"
ASSETS_DIR = APP_DIR / "assets"
CONFIG_PATH = Path(os.environ.get("HUB_CONFIG_PATH", DATA_DIR / "config.json"))
DB_PATH = Path(os.environ.get("HUB_DB_PATH", DATA_DIR / "hub.db"))

ANTIGRAVITY_CONFIG_PATHS = [
    Path.home() / ".gemini" / "config" / "mcp_config.json",
    Path.home() / ".gemini" / "antigravity" / "mcp_config.json",
]
MCP_SERVER_KEY = "gemini-agy-hub"
STARTUP_SHORTCUT_PATH = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
    / "RelaySwitcher.lnk"
)
LEGACY_STARTUP_SHORTCUT_NAMES = ("Relay MCP Hub.lnk", "Relay.lnk")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_config() -> dict:
    defaults = {
        "port": 8765,
        "auth_token": secrets.token_urlsafe(24),
        "theme": "light",
        "named_tunnel_token": "",
        "named_tunnel_hostname": "",
        "tunnel_provider": "auto",
        "default_executor": "auto",
        "agy_quota_pct": 100,
        "agy_quota_threshold": 10,
        "auto_model_routing": True,
        "allowed_workspaces": [],
        "opencode_timeout_seconds": 1800,
        "opencode_max_concurrent": 3,
        "opencode_fallback_models": [],
        "opencode_auto_fallback_executor": True,
        "opencode_free_only": True,
        "agy_cli_path": "",
        "agy_quota_refresh_seconds": 300,
        "agy_models_refresh_seconds": 1800,
        "agy_quota_stale_seconds": 300,
        "agy_quota_refresh_on_dispatch": True,
        "agy_quota_dispatch_cooldown_seconds": 30,
    }
    if CONFIG_PATH.is_file():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
        except Exception:
            pass
    if not str(defaults.get("auth_token", "")).strip():
        defaults["auth_token"] = secrets.token_urlsafe(24)
    save_config(defaults)
    return defaults


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def _get_store() -> KanbanStore:
    return KanbanStore(DB_PATH, app_dir=DATA_DIR)


@contextmanager
def _db():
    with _get_store().connect() as conn:
        yield conn


def init_db() -> None:
    _get_store().init_db()


def _row_to_task(row: sqlite3.Row, include_messages: bool = False) -> dict:
    store = _get_store()
    with store.connect() as conn:
        return store._serialize_task_conn(conn, row, include_messages=include_messages)


def get_task_counts(board_id: int | None = None) -> dict[str, int]:
    return _get_store().get_task_counts(board_id=board_id)


class _FallbackAgyBridge:
    """Graceful stub when agy_dispatcher.py is unavailable."""

    def __init__(self, app_dir: Path | None = None) -> None:
        self.app_dir = app_dir

    def status(self, verify: bool = False) -> dict:
        return {
            "connected": False,
            "ls_address": "",
            "project_id": "",
            "hook_installed": False,
            "skill_installed": False,
            "last_checked": _now(),
            "error": "agy_dispatcher module not available.",
        }

    def register(self, ls_address: str, csrf_token: str, project_id: str = "") -> dict:
        return {
            "ok": False,
            "verified": False,
            "error": "agy_dispatcher module not available.",
            "status": self.status(),
        }

    def group_conversation(self, conversation_id: str, group_id: str, title: str = "") -> tuple[bool, str]:
        return False, "agy_dispatcher module not available."

    def regroup_board_conversations(self, board: dict, tasks: list) -> dict:
        return {"ok": False, "regrouped": 0, "error": "agy_dispatcher module not available."}

    def dispatch_task(
        self, task: dict, model: str = "pro", workspace_path: str = "", use_swarm: bool = False, **kwargs
    ) -> dict:
        return {
            "ok": False,
            "conversation_id": "",
            "run_state": "",
            "error": "agy_dispatcher module not available.",
        }

    def get_conversation_state(self, conversation_id: str) -> dict:
        return {
            "ok": False,
            "run_state": "",
            "summary": "",
            "error": "agy_dispatcher module not available.",
        }

    def install_automation(self, hub_port: int = 8765) -> dict:
        return {"ok": False, "error": "agy_dispatcher module not available."}

    def uninstall_automation(self) -> dict:
        return {"ok": False, "error": "agy_dispatcher module not available."}


def _make_agy_bridge(app_dir: Path):
    if AgyBridgeManager is not None:
        return AgyBridgeManager(app_dir)
    return _FallbackAgyBridge(app_dir)


class BoardEventBus:
    """Thread-safe event bus broadcasting live board mutations to WebSocket clients & await_update waiters."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._task_waiters: dict[int, set[asyncio.Event]] = {}
        self._seq: int = 0

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add_client(self, ws: WebSocket) -> None:
        self._clients.add(ws)

    def remove_client(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    def register_waiter(self, task_id: int) -> asyncio.Event:
        ev = asyncio.Event()
        self._task_waiters.setdefault(int(task_id), set()).add(ev)
        return ev

    def unregister_waiter(self, task_id: int, ev: asyncio.Event) -> None:
        waiters = self._task_waiters.get(int(task_id))
        if waiters:
            waiters.discard(ev)
            if not waiters:
                self._task_waiters.pop(int(task_id), None)

    def publish(
        self,
        event: str,
        task_id: int | None = None,
        board_id: int | None = None,
        meta: dict | None = None,
    ) -> None:
        self._seq += 1
        payload = {
            "type": "board_changed",
            "seq": self._seq,
            "event": event,
            "task_id": int(task_id) if task_id is not None else None,
            "board_id": int(board_id) if board_id is not None else None,
            "timestamp": _now(),
        }
        if meta:
            payload["meta"] = meta

        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._dispatch_on_loop(payload)
        else:
            loop.call_soon_threadsafe(self._dispatch_on_loop, payload)

    def _dispatch_on_loop(self, payload: dict) -> None:
        tid = payload.get("task_id")
        if tid is not None:
            for ev in list(self._task_waiters.get(int(tid), ())):
                ev.set()
        if not self._clients:
            return
        asyncio.create_task(self._broadcast(payload))

    def broadcast_raw(self, payload: dict) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._clients:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            asyncio.create_task(self._broadcast(payload))
        else:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._broadcast(payload)))

    async def _broadcast(self, payload: dict) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


event_bus = BoardEventBus()
_active_runtime: HubRuntime | None = None


def _publish_board_event(
    event: str,
    task_id: int | None = None,
    board_id: int | None = None,
    meta: dict | None = None,
) -> None:
    if _active_runtime is not None:
        _active_runtime.event_bus.publish(event, task_id=task_id, board_id=board_id, meta=meta)
    else:
        event_bus.publish(event, task_id=task_id, board_id=board_id, meta=meta)


def _get_bridge():
    if _active_runtime is not None and _active_runtime.agy_bridge is not None:
        return _active_runtime.agy_bridge
    return _make_agy_bridge(DATA_DIR)


EXECUTOR_CHOICES = ("antigravity", "gemini", "opencode")
ALL_EXECUTOR_MODES = ("auto", "antigravity", "gemini", "opencode")

_opencode_fallback_manager: OpenCodeExecutorManager | None = None
_agy_cap_fallback_service: AgyCapabilityService | None = None
_MAX_IMAGE_PIXELS = 25_000_000


def _error_body(code: str, message: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"ok": False, "error": {"code": code, "message": message}}
    body.update(extra)
    return body


def _make_agy_capability_service(
    config_getter: Callable[[], dict],
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> AgyCapabilityService:
    return AgyCapabilityService(
        load_cache=lambda k: _get_store().get_cache(k),
        save_cache=lambda k, v: _get_store().set_cache(k, v),
        config_getter=config_getter,
        on_event=on_event,
    )


def _get_agy_capability_service() -> AgyCapabilityService:
    global _agy_cap_fallback_service
    if _active_runtime is not None and getattr(_active_runtime, "agy_capabilities", None) is not None:
        return _active_runtime.agy_capabilities
    if _agy_cap_fallback_service is None:
        _agy_cap_fallback_service = _make_agy_capability_service(_effective_config)
    return _agy_cap_fallback_service


def _evaluate_agy_guard(model_family: str | None = None) -> dict[str, Any]:
    svc = _get_agy_capability_service()
    decision = svc.evaluate_guard(model_family=model_family)
    if _active_runtime is not None:
        _active_runtime.quota_guard_last = decision
    return decision


def _validate_ref_or_artifact(
    item: Any,
    *,
    allowed_roots: list[str] | None = None,
    verify_image_file: bool = True,
) -> tuple[bool, dict[str, Any] | str]:
    if not isinstance(item, dict):
        return False, "Item harus berupa objek JSON."
    kind = str(item.get("kind") or "").strip().lower()
    if kind not in ("image", "document", "url"):
        return False, f"kind tidak valid '{kind}' (gunakan image|document|url)."
    name = str(item.get("name") or "").strip()
    if not name:
        return False, "name wajib diisi."
    if len(name) > MAX_NAME_LEN:
        return False, f"name melebihi {MAX_NAME_LEN} karakter."
    desc = str(item.get("description") or "")
    if len(desc) > MAX_DESCRIPTION_LEN:
        return False, f"description melebihi {MAX_DESCRIPTION_LEN} karakter."
    if kind == "image" and not desc.strip():
        return False, "description wajib diisi untuk kind='image'."
    loc = str(item.get("location") or "").strip()
    if not loc:
        return False, "location wajib diisi."

    if kind == "url":
        if len(loc) > MAX_LOCATION_URL_LEN:
            return False, f"URL melebihi {MAX_LOCATION_URL_LEN} karakter."
        parsed = urlparse(loc)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False, "URL harus memakai skema http:// atau https:// yang valid."
        return True, {"kind": kind, "name": name, "location": loc, "description": desc}

    if len(loc) > MAX_LOCATION_PATH_LEN:
        return False, f"Path melebihi {MAX_LOCATION_PATH_LEN} karakter."
    roots = allowed_roots if allowed_roots is not None else _allowed_workspace_roots()
    resolved_path, path_err = validate_path_in_roots(loc, roots)
    if resolved_path is None:
        return False, str(path_err or "Path di luar workspace yang diizinkan.")
    resolved_loc = str(resolved_path)

    if kind == "image" and verify_image_file:
        p = Path(resolved_loc)
        if p.exists():
            if not p.is_file():
                return False, "Lokasi image bukan file reguler."
            try:
                size = p.stat().st_size
            except OSError as exc:
                return False, f"Gagal membaca ukuran file image: {exc}"
            if size > MAX_IMAGE_BYTES:
                return False, f"Ukuran image melebihi batas {MAX_IMAGE_BYTES // (1024 * 1024)} MB."
            try:
                from PIL import Image

                Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
                with Image.open(p) as im:
                    im.verify()
            except Exception as exc:
                return False, f"File image tidak valid atau melebihi batas piksel: {exc}"

    return True, {"kind": kind, "name": name, "location": resolved_loc, "description": desc}


def _validate_references_batch(
    raw_refs: Any,
    *,
    allowed_roots: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if raw_refs is None:
        return [], []
    if not isinstance(raw_refs, list):
        return [], [{"index": 0, "name": "", "reason": "references harus berupa array."}]
    if len(raw_refs) > MAX_REFERENCES:
        return [], [{"index": 0, "name": "", "reason": f"Maksimal {MAX_REFERENCES} referensi per task."}]
    valid_items: list[dict[str, Any]] = []
    invalid_items: list[dict[str, Any]] = []
    roots = allowed_roots if allowed_roots is not None else _allowed_workspace_roots()
    for idx, item in enumerate(raw_refs):
        ok, res = _validate_ref_or_artifact(item, allowed_roots=roots, verify_image_file=True)
        if ok and isinstance(res, dict):
            valid_items.append(res)
        else:
            item_name = str(item.get("name") or "") if isinstance(item, dict) else ""
            invalid_items.append({"index": idx, "name": item_name, "reason": str(res)})
    return valid_items, invalid_items


def _bounded_int(value, default: int, low: int, high: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        num = default
    return max(low, min(high, num))


def _make_opencode_manager(cfg: dict | None = None) -> OpenCodeExecutorManager:
    c = cfg if cfg is not None else _effective_config()
    return OpenCodeExecutorManager(
        app_dir=DATA_DIR,
        timeout_seconds=_bounded_int(c.get("opencode_timeout_seconds", 1800), 1800, 60, 7200),
        max_concurrent=_bounded_int(c.get("opencode_max_concurrent", 3), 3, 1, 12),
    )


def _get_opencode_manager() -> OpenCodeExecutorManager:
    global _opencode_fallback_manager
    if _active_runtime is not None and getattr(_active_runtime, "opencode_manager", None) is not None:
        return _active_runtime.opencode_manager
    if _opencode_fallback_manager is None:
        _opencode_fallback_manager = _make_opencode_manager()
    return _opencode_fallback_manager


_gemini_quota_fallback_tracker: GeminiQuotaTracker | None = None


def _get_gemini_quota_tracker() -> GeminiQuotaTracker:
    global _gemini_quota_fallback_tracker
    if _active_runtime is not None and getattr(_active_runtime, "gemini_quota", None) is not None:
        return _active_runtime.gemini_quota
    if _gemini_quota_fallback_tracker is None:
        _gemini_quota_fallback_tracker = GeminiQuotaTracker(
            load_cache=lambda k: _get_store().get_cache(k),
            save_cache=lambda k, v: _get_store().set_cache(k, v),
        )
    return _gemini_quota_fallback_tracker


_swarm_fallback_orchestrator: SwarmOrchestrator | None = None


def _get_swarm_orchestrator() -> SwarmOrchestrator:
    global _swarm_fallback_orchestrator
    if _active_runtime is not None and getattr(_active_runtime, "swarm_orchestrator", None) is not None:
        return _active_runtime.swarm_orchestrator
    if _swarm_fallback_orchestrator is None:
        _swarm_fallback_orchestrator = SwarmOrchestrator(
            _get_store(),
            opencode_manager=_get_opencode_manager(),
            agy_bridge=_get_bridge(),
            skill_catalog=get_skill_catalog_service(),
            allowed_roots_getter=_allowed_workspace_roots,
            on_event=lambda name, meta: _publish_board_event(name, meta=meta),
        )
    return _swarm_fallback_orchestrator


def _log_comm(
    source: str,
    action: str,
    status: str = "ok",
    detail: str = "",
    task_id: int | None = None,
    board_id: int | None = None,
) -> None:
    try:
        _get_store().log_comm(source, action, status=status, detail=detail, task_id=task_id, board_id=board_id)
    except Exception:
        pass


def _allowed_workspace_roots() -> list[str]:
    cfg = _effective_config()
    roots: list[str] = []
    raw_cfg = cfg.get("allowed_workspaces")
    if isinstance(raw_cfg, list):
        roots.extend(str(p) for p in raw_cfg if str(p).strip())
    elif isinstance(raw_cfg, str) and raw_cfg.strip():
        roots.extend(line.strip() for line in raw_cfg.splitlines() if line.strip())
    try:
        for b in _get_store().list_boards(include_archived=True):
            wp = str(b.get("workspace_path") or "").strip()
            if wp:
                roots.append(wp)
    except Exception:
        pass
    return roots


def _effective_config() -> dict:
    if _active_runtime is not None:
        return _active_runtime.config
    return load_config()


def _is_agy_quota_critical(cfg: dict | None = None, model_family: str | None = None) -> bool:
    if cfg is None:
        return bool(_evaluate_agy_guard(model_family=model_family).get("critical", False))
    svc = _get_agy_capability_service()
    snap = svc._snapshot if hasattr(svc, "_snapshot") else None
    try:
        pct = float(cfg.get("agy_quota_pct", 100))
        thr = float(cfg.get("agy_quota_threshold", 10))
        stale_s = float(cfg.get("agy_quota_stale_seconds", 300))
    except (TypeError, ValueError):
        return False
    from agy_capabilities import evaluate_guard

    decision = evaluate_guard(
        snap,
        model_family=model_family,
        manual_pct=pct,
        threshold=thr,
        stale_seconds=stale_s,
    )
    if _active_runtime is not None:
        _active_runtime.quota_guard_last = decision
    return bool(decision.get("critical", False))


def _validate_allowed_workspace(workspace_path: str, roots: list[str] | None = None) -> dict:
    raw = str(workspace_path or "").strip().strip('"')
    if not raw:
        return {
            "ok": False,
            "error": "Workspace belum diisi. Isi workspace task/board atau field workspace_path.",
        }
    try:
        ws = Path(os.path.expandvars(os.path.expanduser(raw))).resolve()
    except Exception as exc:
        return {"ok": False, "error": f"Workspace tidak valid: {exc}"}
    if not ws.exists() or not ws.is_dir():
        return {"ok": False, "error": f"Folder workspace tidak ditemukan: {ws}"}
    if ws == APP_DIR.resolve():
        return {"ok": False, "error": "Workspace tidak boleh folder aplikasi Relay sendiri."}
    source_roots = roots if roots is not None else _allowed_workspace_roots()
    checked: list[str] = []
    for root in source_roots:
        text = str(root or "").strip().strip('"')
        if not text:
            continue
        try:
            rr = Path(os.path.expandvars(os.path.expanduser(text))).resolve()
        except Exception:
            continue
        checked.append(str(rr))
        if ws == rr or ws.is_relative_to(rr):
            return {"ok": True, "workspace": str(ws)}
    return {
        "ok": False,
        "error": (
            f"Workspace '{ws}' di luar allowed_workspaces / workspace board. "
            "Tambahkan folder ini di Settings atau isi workspace board. "
            f"Root diizinkan: {', '.join(checked) if checked else '(kosong)'}"
        ),
    }


def _resolve_executor(
    task: dict,
    board: dict | None = None,
    override: str = "",
    *,
    model_family: str | None = None,
    quota_decision: dict | None = None,
) -> str:
    """Effective executor: explicit override > task > board > global, with AGY quota guard only migrating antigravity/auto to gemini."""
    cfg = _effective_config()
    global_mode = str(cfg.get("default_executor", "auto") or "auto").strip().lower()
    if quota_decision is not None:
        quota_critical = bool(quota_decision.get("critical", False))
    else:
        quota_critical = _is_agy_quota_critical(model_family=model_family)

    override_val = str(override or "").strip().lower()
    if override_val in EXECUTOR_CHOICES:
        if override_val == "antigravity":
            return "antigravity"
        return override_val

    for cand in (task.get("executor"), (board or {}).get("default_executor")):
        val = str(cand or "").strip().lower()
        if val == "opencode":
            return "opencode"
        if val == "gemini":
            return "gemini"
        if val == "antigravity":
            return "gemini" if quota_critical else "antigravity"

    if global_mode == "opencode":
        return "opencode"
    if global_mode == "gemini":
        return "gemini"
    if global_mode == "antigravity":
        return "gemini" if quota_critical else "antigravity"
    return "gemini" if quota_critical else "auto"


def _resolve_model_detail(
    task: dict,
    requested_model: str,
    role_id: str,
    thinking_level: str = "",
) -> dict[str, Any]:
    """Resolve model & thinking level through AgyCapabilityService catalog (with auto-routing)."""
    svc = _get_agy_capability_service()
    raw_req = str(requested_model or "").strip()
    req_low = raw_req.lower()
    lvl = str(thinking_level or task.get("thinking_level") or "").strip().lower()

    if req_low in ("", "auto", "default"):
        saved_req = str(task.get("model_requested") or "").strip()
        if saved_req and saved_req.lower() not in ("auto", "default"):
            raw_req = saved_req
            req_low = saved_req.lower()

    if req_low and req_low not in ("auto", "default"):
        res = svc.resolve_model(raw_req, lvl)
        if not res.get("ok"):
            return {
                "ok": False,
                "error": res.get("error", "model_not_in_catalog"),
                "message": res.get("message", f"Model '{raw_req}' tidak valid."),
                "model_requested": raw_req,
                "model_resolved": "",
                "thinking_level": lvl,
                "tier": "pro",
                "family": "",
                "reason": "manual override invalid",
            }
        return {**res, "reason": "manual override"}

    cfg = _effective_config()
    if not bool(cfg.get("auto_model_routing", True)):
        tier = "pro"
        reason = "auto_model_routing dimatikan"
    else:
        rec = recommend_model_tier(
            role_id,
            priority=str(task.get("priority") or "normal"),
            title=str(task.get("title") or ""),
            instructions=str(task.get("instructions") or ""),
            acceptance_criteria=str(task.get("acceptance_criteria") or ""),
            subtask_count=len(task.get("subtasks") or []),
        )
        tier = rec["tier"]
        reason = rec["reason"]

    res = svc.resolve_model(tier, lvl)
    if not res.get("ok") and lvl:
        res = svc.resolve_model(tier, "")
    if not res.get("ok"):
        return {
            "ok": True,
            "model_requested": tier,
            "model_resolved": tier,
            "thinking_level": "",
            "legacy_alias": tier,
            "tier": tier,
            "family": "gemini",
            "source": "fallback",
            "reason": reason,
        }
    return {**res, "model_requested": raw_req or tier, "reason": reason}


def _resolve_model(task: dict, requested_model: str, role_id: str) -> tuple[str, str]:
    """Legacy wrapper returning (model_resolved_or_tier, reason)."""
    info = _resolve_model_detail(task, requested_model, role_id)
    if not info.get("ok"):
        return str(requested_model or "pro"), str(info.get("message") or "invalid")
    return str(info.get("model_resolved") or info.get("tier") or "pro"), str(info.get("reason") or "")


def _build_task_envelope(
    store: KanbanStore,
    task: dict,
    board: dict | None,
    role_id: str,
    executor: str,
    *,
    review_feedback: str = "",
    review_round: int = 0,
    workspace_path: str = "",
    use_swarm: bool = False,
) -> dict[str, Any]:
    task_id = int(task.get("id") or 0)
    history: list[dict[str, Any]] = []
    if task_id:
        try:
            all_logs = store.list_comm_logs(limit=40)
            history = [
                {
                    "at": lg.get("created_at", ""),
                    "kind": lg.get("action", ""),
                    "text": f"{lg.get('source', '')}: {lg.get('detail', '')}".strip(": "),
                }
                for lg in reversed(all_logs)
                if lg.get("task_id") == task_id
            ][-5:]
        except Exception:
            history = []
    return build_context_envelope(
        store,
        task,
        board,
        role_id,
        executor,
        review_messages=task.get("messages"),
        history_excerpt=history,
        review_feedback=review_feedback,
        review_round=review_round,
        workspace_path=workspace_path,
        use_swarm=use_swarm,
    )


def _build_upstream(store: KanbanStore, task: dict) -> list[dict]:
    """Verified outputs of finished dependencies, so downstream roles build on facts instead of guessing."""
    out: list[dict] = []
    for dep_id in task.get("depends_on") or []:
        dep = store.get_task(int(dep_id))
        if not dep or dep.get("column_key") != "done":
            continue
        out.append(
            {
                "id": dep["id"],
                "title": dep["title"],
                "role": dep.get("assigned_agent") or "",
                "summary": str(dep.get("summary") or "")[:700],
                "notes_excerpt": str(dep.get("notes_md") or "")[:500],
            }
        )
    return out


def _build_work_order(
    task: dict,
    board: dict | None,
    upstream: list[dict],
    role_id: str,
    *,
    envelope: dict[str, Any] | None = None,
) -> str:
    """Structured brief rendered from the canonical Satu Jiwa context_envelope for Gemini execution."""
    env = envelope
    if env is None:
        enriched = dict(task)
        if upstream and not enriched.get("upstream"):
            enriched["upstream"] = upstream
        env = _build_task_envelope(_get_store(), enriched, board, role_id, "gemini")
    text, _meta = render_with_budget(env, render_gemini_work_order)
    return text


def _task_next_actions(task: dict, board: dict | None = None) -> list[str]:
    """Explicit, ordered instructions telling the orchestrator what to do next for this task."""
    tid = int(task["id"])
    status = task.get("status")
    if task.get("column_key") == "done":
        return []
    blockers = task.get("blocked_by") or []
    if status == "needs_review":
        return [
            f"Review Task #{tid} sekarang: baca summary, self_check, verification_result, lalu "
            f"submit_review(task_id={tid}, verdict='approved' atau 'changes_requested', feedback=..., "
            f"revision_subtasks=[...], auto_redispatch=True)."
        ]
    if blockers:
        ids = ", ".join(f"#{b['id']}" for b in blockers)
        return [f"Task #{tid} menunggu dependensi {ids}; selesaikan itu lebih dulu."]
    ex = _resolve_executor(task, board)
    if status == "changes_requested":
        return [f"Kirim revisi Task #{tid}: dispatch_to_antigravity(task_id={tid}, review_feedback=...)."]
    if status == "in_progress":
        if ex == "gemini":
            return [
                f"Kerjakan sendiri Task #{tid} mengikuti work_order dari get_task(task_id={tid}), lalu submit_report "
                "(atau jalankan langsung di mode AGY-Direct bila kuota Gemini habis)."
            ]
        return [
            f"Eksekutor sedang mengerjakan Task #{tid}. Lanjutkan dispatch_to_antigravity("
            f"action='await_board', board_id={task.get('board_id')}, wait_seconds=25)."
        ]
    if status == "pending" and task.get("column_key") != "backlog":
        return [f"Mulai Task #{tid}: dispatch_to_antigravity(task_id={tid}, action='dispatch')."]
    return []


def _board_digest(store: KanbanStore, board_id: int | None) -> dict:
    tasks = store.list_tasks(status="all", board_id=board_id, limit=200, include_messages=False)
    digest: dict = {
        "total": len(tasks),
        "done": 0,
        "needs_review": [],
        "in_progress": [],
        "ready_to_start": [],
        "blocked": [],
    }
    review_actions: list[str] = []
    work_actions: list[str] = []
    wait_actions: list[str] = []
    start_actions: list[str] = []
    for t in tasks:
        if t.get("column_key") == "done":
            digest["done"] += 1
            continue
        tid = t["id"]
        acts = _task_next_actions(t)
        if t.get("status") == "needs_review":
            digest["needs_review"].append(tid)
            review_actions.extend(acts)
        elif t.get("blocked_by"):
            digest["blocked"].append(tid)
        elif t.get("status") == "in_progress":
            digest["in_progress"].append(tid)
            if _resolve_executor(t) == "gemini":
                work_actions.extend(acts)
            elif not wait_actions:
                wait_actions.extend(acts)
        elif t.get("status") in ("pending", "changes_requested") and t.get("column_key") != "backlog":
            digest["ready_to_start"].append(tid)
            start_actions.extend(acts)
    actions = review_actions + work_actions + start_actions[:4] + wait_actions
    if digest["total"] and digest["done"] == digest["total"]:
        actions = [
            "Semua task di board ini sudah Final Deal. Susun laporan akhir yang jelas untuk pengguna: "
            "hasil utama, role yang bekerja, jumlah ronde review, dan hal yang masih perlu perhatian."
        ]
    elif not actions and digest["blocked"]:
        actions = [f"Hanya tersisa task yang terblokir: {digest['blocked']}. Periksa dependensinya."]
    return {"digest": digest, "next_actions": actions}


def _with_inbox(res: dict, board_id: int | None = None) -> dict:
    """Attach unread executor events (reports, messages, stalled sessions) to a tool response."""
    try:
        inbox = _get_store().pending_events(board_id=board_id, limit=6)
    except Exception:
        return res
    if inbox["count"]:
        res["orchestrator_inbox"] = inbox
    return res


def _sync_run_state(task: dict) -> None:
    """Refresh a task's Antigravity run state; raise an inbox event if the session went idle without reporting."""
    conv_id = str(task.get("agy_conversation_id") or "").strip()
    if not conv_id:
        return
    bridge = _get_bridge()
    if not bridge.status(verify=False).get("connected"):
        return
    live = bridge.get_conversation_state(conv_id)
    if not (live.get("ok") and live.get("run_state")):
        return
    new_state = str(live["run_state"]).strip()
    cur_state = str(task.get("agy_run_state") or "")
    if not new_state or new_state == cur_state:
        return
    store = _get_store()
    store.update_meta(task["id"], agy_run_state=new_state)
    _publish_board_event(
        "agy_state_changed", task_id=task["id"], board_id=task.get("board_id"), meta={"run_state": new_state}
    )
    if new_state == "RUN_STATE_IDLE" and cur_state == "RUN_STATE_RUNNING":
        fresh = store.get_task(int(task["id"]))
        if fresh and fresh.get("status") == "in_progress" and fresh.get("executor") != "gemini":
            store.add_event(
                "executor_idle_no_report",
                int(task["id"]),
                f"Task #{task['id']} '{fresh['title']}': Antigravity berhenti tanpa submit_report "
                "(mungkin menunggu input atau gagal). Periksa get_task, lalu redispatch atau minta eksekutor melapor.",
            )
            _publish_board_event("executor_idle", task_id=task["id"], board_id=task.get("board_id"))


def _regroup_board(board_id: int) -> dict:
    store = _get_store()
    board = store.get_board(int(board_id), include_tasks=True)
    if not board:
        return {"ok": False, "error": f"Board #{board_id} not found.", "regrouped": 0}
    bridge = _get_bridge()
    if not bridge.status(verify=False).get("connected"):
        return {"ok": False, "error": "Antigravity Desktop belum terhubung.", "regrouped": 0}
    return bridge.regroup_board_conversations(board, board.get("tasks") or [])


def _start_gemini_execution(
    store: KanbanStore,
    task: dict,
    board: dict | None,
    role_id: str,
    review_round: int,
    review_feedback: str,
    reason: str = "",
    *,
    model_info: dict[str, Any] | None = None,
    quota_decision: dict[str, Any] | None = None,
) -> dict:
    task_id = int(task["id"])
    upstream = task.get("upstream") or _build_upstream(store, task)
    new_deal = "revising" if (review_round > 1 or review_feedback) else "executing"
    store.update_meta(task_id, executor="gemini", agy_run_state="", deal_status=new_deal)
    m_req = str((model_info or {}).get("model_requested") or task.get("model_requested") or "")
    m_res = str((model_info or {}).get("model_resolved") or task.get("model_resolved") or "")
    t_lvl = str((model_info or {}).get("thinking_level") or task.get("thinking_level") or "")
    store.update_task_model_fields(
        task_id,
        model_requested=m_req,
        model_resolved=m_res,
        thinking_level=t_lvl,
        executor_actual="gemini",
    )
    move_res = store.move_task(task_id, "in_progress", force=True)
    updated = move_res.get("task") if move_res.get("ok") else store.get_task(task_id)
    env = _build_task_envelope(
        store,
        updated or task,
        board,
        role_id,
        "gemini",
        review_feedback=review_feedback,
        review_round=review_round,
    )
    v_gaps = vision_gaps(env)
    vision_warning = (
        f"Eksekutor gemini tidak membaca gambar langsung; {len(v_gaps)} referensi gambar bergantung pada deskripsi."
        if v_gaps
        else ""
    )
    work_order = _build_work_order(updated or task, board, upstream, role_id, envelope=env)
    _publish_board_event(
        "task_dispatched",
        task_id=task_id,
        board_id=(updated or task).get("board_id"),
        meta={"role": role_id, "executor": "gemini", "review_round": review_round},
    )
    return {
        "ok": True,
        "executor": "gemini",
        "executor_actual": "gemini",
        "task_id": task_id,
        "role": role_id,
        "reason": reason,
        "model_requested": m_req,
        "model_resolved": m_res,
        "thinking_level": t_lvl,
        "quota_decision": quota_decision,
        "vision_warning": vision_warning,
        "work_order": work_order,
        "context_envelope": env,
        "report_requirements": report_requirements(role_id),
        "task": updated,
        "next_actions": [
            f"Kerjakan work_order ini sendiri sekarang (tanpa Antigravity): toggle subtask, lalu submit_report(task_id={task_id}), "
            f"lalu audit sebagai reviewer dan submit_review(task_id={task_id})."
        ],
    }


def _on_opencode_exit(task_id: int, exit_code: int | None, log_path: str, timed_out: bool, elapsed: float) -> None:
    try:
        store = _get_store()
        fresh = store.get_task(int(task_id))
        if not fresh:
            return
        manager = _get_opencode_manager()
        if not manager.is_running(int(task_id)):
            store.update_meta(int(task_id), agy_run_state="")

        # Detect legitimate HTTP 429 / quota exhaustion in task log (NO IP/WARP rotation)
        rl_info: dict[str, Any] = {"rate_limited": False, "retry_after_seconds": 0, "reason": ""}
        log_res = manager.read_session_log(int(task_id), tail_lines=160)
        if log_res.get("ok"):
            rl_info = dict(log_res.get("rate_limit") or parse_opencode_rate_limit(str(log_res.get("text") or "")))
        elif log_path:
            try:
                p = Path(log_path)
                if p.is_file():
                    tail_txt = p.read_text(encoding="utf-8", errors="replace")[-32768:]
                    rl_info = parse_opencode_rate_limit(tail_txt)
            except Exception:
                pass

        if rl_info.get("rate_limited"):
            cfg = _effective_config()
            fb_models = [
                str(m).strip()
                for m in (cfg.get("opencode_fallback_models") or [])
                if isinstance(m, str) and str(m).strip()
            ]
            auto_fb = bool(cfg.get("opencode_auto_fallback_executor", True))
            ran_model = str(fresh.get("model_resolved") or OPENCODE_DEFAULT_MODEL).strip() or OPENCODE_DEFAULT_MODEL
            cooldown_s = max(60, min(3600, int(rl_info.get("retry_after_seconds") or 300)))
            rl_reason = str(rl_info.get("reason") or "http_429")
            manager.record_model_cooldown(ran_model, seconds=cooldown_s, reason=rl_reason)
            next_model = manager.pick_available_model(
                ran_model,
                fb_models,
                free_only=bool(cfg.get("opencode_free_only", True)),
            )
            if auto_fb and next_model:
                hint = f"Fallback model berikutnya tersedia: {next_model}. Redispatch untuk melanjutkan secara legal."
            elif auto_fb:
                hint = (
                    "Semua model fallback OpenCode sedang cooldown; disarankan beralih ke "
                    "Antigravity/AGY-Direct atau Gemini."
                )
            else:
                hint = f"Tunggu cooldown {cooldown_s}s sebelum mencoba ulang model {ran_model}."
            detail = (
                f"Task #{task_id} '{fresh.get('title', '')}': OpenCode rate-limited pada {ran_model} "
                f"({rl_reason}, cooldown {cooldown_s}s). {hint}"
            )
            store.add_event("opencode_rate_limited", int(task_id), detail)
            _log_comm(
                "opencode",
                "rate_limit",
                status="error",
                detail=f"model={ran_model} reason={rl_reason} cooldown={cooldown_s}s next={next_model or 'none'}",
                task_id=int(task_id),
                board_id=fresh.get("board_id"),
            )
            _publish_board_event(
                "opencode_rate_limited",
                task_id=int(task_id),
                board_id=fresh.get("board_id"),
                meta={
                    "model": ran_model,
                    "reason": rl_reason,
                    "cooldown_seconds": cooldown_s,
                    "next_fallback_model": next_model or "",
                    "auto_fallback_executor": auto_fb,
                },
            )
            return

        if fresh.get("status") == "in_progress":
            reason = f"timeout setelah {elapsed}s" if timed_out else f"exit code {exit_code}"
            store.add_event(
                "executor_idle_no_report",
                int(task_id),
                f"Task #{task_id} '{fresh.get('title', '')}': OpenCode berhenti tanpa submit_report "
                f"({reason}, {elapsed}s). Lihat log {log_path}, lalu redispatch atau alihkan executor "
                "(atau selesaikan di AGY-Direct bila kuota Gemini habis).",
            )
            _publish_board_event("executor_idle", task_id=int(task_id), board_id=fresh.get("board_id"))
    except Exception:
        pass


def _start_opencode_execution(
    store: KanbanStore,
    task: dict,
    board: dict | None,
    role_id: str,
    review_round: int,
    review_feedback: str,
    *,
    ws_candidate: str,
    model_tier: str,
    model_reason: str,
    model_info: dict[str, Any] | None = None,
    quota_decision: dict[str, Any] | None = None,
) -> dict:
    task_id = int(task["id"])
    m_req = str((model_info or {}).get("model_requested") or model_tier or "")
    m_res = str((model_info or {}).get("model_resolved") or OPENCODE_DEFAULT_MODEL)
    t_lvl = str((model_info or {}).get("thinking_level") or "")
    base = {
        "ok": False,
        "executor": "opencode",
        "executor_actual": "opencode",
        "task_id": task_id,
        "role": role_id,
        "model": OPENCODE_DEFAULT_MODEL,
        "model_tier": model_tier,
        "model_requested": m_req,
        "model_resolved": m_res,
        "thinking_level": t_lvl,
        "model_reason": model_reason,
        "quota_decision": quota_decision,
        "vision_warning": "",
        "workspace_path": ws_candidate,
        "next_actions": [
            f"Alihkan Task #{task_id} ke eksekutor Gemini: dispatch_to_antigravity(task_id={task_id}, executor='gemini') "
            "(atau tangani langsung di mode AGY-Direct bila kuota Gemini habis)."
        ],
    }
    ws_check = _validate_allowed_workspace(ws_candidate)
    if not ws_check.get("ok"):
        base["error"] = str(ws_check.get("error") or "Workspace OpenCode tidak valid.")
        return base
    ws = str(ws_check["workspace"])
    manager = _get_opencode_manager()
    if manager.is_running(task_id):
        base["error"] = f"Task #{task_id} masih dikerjakan OpenCode. Tunggu selesai sebelum dispatch ulang."
        base["already_running"] = True
        return base

    runtime = _active_runtime
    cfg = _effective_config()
    free_only = bool(cfg.get("opencode_free_only", True))
    fb_models = [
        str(m).strip()
        for m in (cfg.get("opencode_fallback_models") or [])
        if isinstance(m, str) and str(m).strip()
    ]
    preferred_model = m_res if (m_res and "/" in m_res) else ("" if free_only else OPENCODE_DEFAULT_MODEL)
    chosen_model = manager.pick_available_model(preferred_model, fb_models, free_only=free_only)
    if not chosen_model:
        auto_fb = bool(cfg.get("opencode_auto_fallback_executor", True))
        cooldowns = manager.get_model_cooldowns()
        chain_desc = ", ".join([m for m in [preferred_model, *fb_models] if m]) or (
            "model free-tier OpenCode" if free_only else OPENCODE_DEFAULT_MODEL
        )
        base["error"] = (
            f"Semua model OpenCode ({chain_desc}) sedang cooldown rate-limit (HTTP 429). "
            "RelaySwitcher tidak melakukan rotasi IP/WARP; gunakan model fallback lain atau alihkan executor."
        )
        base["rate_limited"] = True
        base["cooldowns"] = cooldowns
        base["fallback_recommended"] = "antigravity" if auto_fb else ""
        base["next_actions"] = [
            f"Alihkan Task #{task_id} ke eksekutor Antigravity/AGY-Direct atau Gemini: "
            f"dispatch_to_antigravity(task_id={task_id}, executor='antigravity' atau 'gemini')."
        ]
        _log_comm(
            "opencode",
            "dispatch_blocked_cooldown",
            status="error",
            detail=base["error"][:240],
            task_id=task_id,
            board_id=task.get("board_id"),
        )
        return base

    fallback_used = chosen_model != preferred_model
    base["model"] = chosen_model
    base["model_resolved"] = chosen_model

    local_url = runtime.local_mcp_url if runtime is not None else f"http://127.0.0.1:{int(cfg.get('port', 8765))}/mcp"
    mcp_cfg = ensure_mcp_config(local_url)
    if not mcp_cfg.get("ok"):
        base["error"] = str(mcp_cfg.get("error") or "Gagal mendaftarkan MCP Relay ke config OpenCode.")
        return base

    agent = resolve_opencode_agent(role_id)
    env = _build_task_envelope(
        store,
        task,
        board,
        role_id,
        "opencode",
        review_feedback=review_feedback,
        review_round=review_round,
        workspace_path=ws,
    )
    v_gaps = vision_gaps(env)
    vision_warning = (
        f"OpenCode CLI tidak mendukung vision langsung; {len(v_gaps)} referensi gambar akan memakai deskripsi teks."
        if v_gaps
        else ""
    )
    prompt = build_opencode_prompt(
        task,
        board=board,
        upstream=task.get("upstream") or [],
        role_id=role_id,
        agent=agent,
        workspace_path=ws,
        review_feedback=review_feedback,
        review_round=review_round,
        envelope=env,
    )
    prev_deal = str(task.get("deal_status") or "open")
    prev_column = str(task.get("column_key") or "planned")
    if prev_column not in ("backlog", "planned", "in_progress", "review", "done"):
        prev_column = "planned"
    new_deal = "revising" if (review_round > 1 or review_feedback) else "executing"
    store.update_meta(
        task_id,
        executor="opencode",
        agy_conversation_id="",
        agy_run_state="RUN_STATE_RUNNING",
        deal_status=new_deal,
    )
    store.update_task_model_fields(
        task_id,
        model_requested=m_req,
        model_resolved=chosen_model,
        thinking_level=t_lvl,
        executor_actual="opencode",
    )
    move_res = store.move_task(task_id, "in_progress", force=True)
    if not move_res.get("ok"):
        store.update_meta(task_id, agy_run_state="", deal_status=prev_deal)
        base["error"] = str(move_res.get("error") or f"Gagal memindahkan Task #{task_id} ke in_progress.")
        return base
    updated = move_res.get("task") or store.get_task(task_id)
    ticket = str(task.get("ticket_key") or f"#{task_id}")
    start_res = manager.start(
        task_id,
        prompt=prompt,
        workspace_path=ws,
        agent=agent,
        model=chosen_model,
        title=f"Relay {ticket} {task.get('title') or ''}",
        on_exit=_on_opencode_exit,
    )
    if not start_res.get("ok"):
        err = str(start_res.get("error") or "Gagal menjalankan OpenCode.")
        if start_res.get("already_running"):
            store.update_meta(task_id, deal_status=prev_deal)
            base["error"] = err
            base["already_running"] = True
            return base
        store.update_meta(task_id, agy_run_state="", deal_status=prev_deal)
        store.move_task(task_id, prev_column, force=True)
        store.add_event("opencode_dispatch_failed", task_id, f"OpenCode gagal dijalankan untuk Task #{task_id}: {err[:200]}")
        _publish_board_event(
            "task_dispatch_failed",
            task_id=task_id,
            board_id=(updated or task).get("board_id"),
            meta={"executor": "opencode", "error": err[:200]},
        )
        base["error"] = err
        return base

    _publish_board_event(
        "task_dispatched",
        task_id=task_id,
        board_id=(updated or task).get("board_id"),
        meta={
            "role": role_id,
            "executor": "opencode",
            "agent": agent,
            "review_round": review_round,
            "run_state": "RUN_STATE_RUNNING",
        },
    )
    updated = store.get_task(task_id) or updated
    return {
        "ok": True,
        "executor": "opencode",
        "executor_actual": "opencode",
        "task_id": task_id,
        "role": role_id,
        "agent": agent,
        "model": chosen_model,
        "model_tier": model_tier,
        "model_requested": m_req,
        "model_resolved": chosen_model,
        "model_fallback_used": fallback_used,
        "thinking_level": t_lvl,
        "model_reason": model_reason,
        "quota_decision": quota_decision,
        "vision_warning": vision_warning,
        "pid": start_res.get("pid"),
        "log_path": start_res.get("log_path", ""),
        "workspace_path": ws,
        "run_state": "RUN_STATE_RUNNING",
        "started_at": start_res.get("started_at", ""),
        "mcp_config_path": mcp_cfg.get("path", ""),
        "task": updated,
        "next_actions": [
            f"OpenCode sedang mengerjakan Task #{task_id} (agent={agent}, pid={start_res.get('pid')}, log={start_res.get('log_path', '')}). "
            f"Tunggu laporan dengan dispatch_to_antigravity(action='await_board', board_id={(updated or task).get('board_id')}, wait_seconds=25)."
        ],
    }


def _dispatch_task_internal(
    task_id: int,
    model: str = "auto",
    workspace_path: str = "",
    use_swarm: bool = False,
    role: str = "",
    review_feedback: str = "",
    review_round: int = 0,
    executor: str = "",
    thinking_level: str = "",
) -> dict:
    store = _get_store()
    task = store.get_task(task_id)
    if not task:
        return {"ok": False, "error": f"Task #{task_id} not found."}
    ws = (workspace_path or task.get("workspace_path") or "").strip()
    effective_role = normalize_role(role or task.get("assigned_agent") or "")
    effective_round = int(review_round or task.get("review_round") or 0)
    if effective_role and effective_role != (task.get("assigned_agent") or ""):
        store.update_meta(task_id, assigned_agent=effective_role)
        task["assigned_agent"] = effective_role

    board = store.get_board(int(task.get("board_id") or 1), include_tasks=False) or {}
    model_info = _resolve_model_detail(task, model, effective_role, thinking_level=thinking_level)
    if not model_info.get("ok"):
        return {
            "ok": False,
            "task_id": task_id,
            "error": str(model_info.get("message") or model_info.get("error") or "Model tidak valid."),
            "error_code": str(model_info.get("error") or "invalid_model"),
            "model_requested": model_info.get("model_requested", model),
            "thinking_level": model_info.get("thinking_level", thinking_level),
        }

    resolved_model = str(model_info.get("model_resolved") or model_info.get("tier") or "pro")
    resolved_thinking = str(model_info.get("thinking_level") or "")
    model_requested = str(model_info.get("model_requested") or model)
    model_reason = str(model_info.get("reason") or "")
    model_family = str(model_info.get("family") or resolved_model)

    # Trigger background refresh on dispatch (non-blocking, respects cooldown)
    try:
        _get_agy_capability_service().maybe_refresh_for_dispatch()
    except Exception:
        pass

    quota_decision = _evaluate_agy_guard(model_family=model_family)
    chosen = _resolve_executor(task, board, executor, model_family=model_family, quota_decision=quota_decision)

    task["board_name"] = board.get("name", "")
    task["board_goal"] = board.get("goal", "")
    task["upstream"] = _build_upstream(store, task)
    task["report_requirements"] = report_requirements(effective_role)
    task["model_tier"] = resolved_model
    task["model_requested"] = model_requested
    task["model_resolved"] = resolved_model
    task["thinking_level"] = resolved_thinking
    store.update_meta(task_id, model_tier=resolved_model)

    if chosen == "gemini":
        reason = (
            f"agy_quota_critical ({quota_decision.get('source')}: {quota_decision.get('quota_pct')}% < {quota_decision.get('threshold')}%)"
            if quota_decision.get("critical")
            else f"executor=gemini ({model_reason})"
        )
        out = _start_gemini_execution(
            store,
            task,
            board,
            effective_role,
            effective_round,
            review_feedback,
            reason=reason,
            model_info=model_info,
            quota_decision=quota_decision,
        )
        out["model_tier"] = resolved_model
        out["model_reason"] = model_reason
        return out

    if chosen == "opencode":
        ws_candidate = (workspace_path or task.get("workspace_path") or board.get("workspace_path") or "").strip()
        return _start_opencode_execution(
            store,
            task,
            board,
            effective_role,
            effective_round,
            review_feedback,
            ws_candidate=ws_candidate,
            model_tier=resolved_model,
            model_reason=model_reason,
            model_info=model_info,
            quota_decision=quota_decision,
        )

    env = _build_task_envelope(
        store,
        task,
        board,
        effective_role,
        "antigravity",
        review_feedback=review_feedback,
        review_round=effective_round,
        workspace_path=ws,
        use_swarm=use_swarm,
    )
    svc = _get_agy_capability_service()
    bridge = _get_bridge()
    res = bridge.dispatch_task(
        task,
        model=resolved_model,
        workspace_path=ws,
        use_swarm=use_swarm,
        role=effective_role,
        review_feedback=review_feedback,
        review_round=effective_round,
        board={
            "id": board.get("id", 1),
            "name": board.get("name", ""),
            "agy_project_id": board.get("agy_project_id", ""),
        },
        thinking_level=resolved_thinking,
        envelope=env,
        model_resolver=svc.resolve_model,
    )
    if not res.get("ok"):
        err = str(res.get("error", "Dispatch failed."))
        if chosen == "auto":
            store.add_event(
                "executor_fallback",
                task_id,
                f"Antigravity gagal untuk Task #{task_id} ({err[:140]}). Task dialihkan ke eksekutor Gemini.",
            )
            out = _start_gemini_execution(
                store,
                task,
                board,
                effective_role,
                effective_round,
                review_feedback,
                reason=f"fallback: {err[:200]}",
                model_info=model_info,
                quota_decision=quota_decision,
            )
            out["fallback_from"] = "antigravity"
            return out
        return {
            "ok": False,
            "task_id": task_id,
            "conversation_id": res.get("conversation_id", ""),
            "run_state": res.get("run_state", ""),
            "model_requested": model_requested,
            "model_resolved": resolved_model,
            "thinking_level": resolved_thinking,
            "quota_decision": quota_decision,
            "error": err,
            "next_actions": [
                f"Antigravity tidak bisa dipakai. Alihkan eksekusi ke Gemini: "
                f"dispatch_to_antigravity(task_id={task_id}, executor='gemini')."
            ],
        }

    conv_id = str(res.get("conversation_id", "")).strip()
    run_state = str(res.get("run_state", "") or "RUN_STATE_RUNNING").strip()
    final_model = str(res.get("model_resolved") or resolved_model)
    final_thinking = str(res.get("thinking_level") if res.get("thinking_level") is not None else resolved_thinking)
    new_deal = "revising" if (effective_round > 1 or review_feedback) else "executing"
    store.update_meta(
        task_id,
        agy_conversation_id=conv_id,
        agy_run_state=run_state,
        deal_status=new_deal,
        model_tier=final_model,
        executor="antigravity" if str(task.get("executor") or "auto") == "auto" and chosen == "antigravity" else None,
    )
    store.update_task_model_fields(
        task_id,
        model_requested=model_requested,
        model_resolved=final_model,
        thinking_level=final_thinking,
        executor_actual="antigravity",
    )
    move_res = store.move_task(task_id, "in_progress", force=True)
    updated_task = move_res.get("task") if move_res.get("ok") else store.get_task(task_id)
    _publish_board_event(
        "task_dispatched",
        task_id=task_id,
        board_id=updated_task.get("board_id") if updated_task else None,
        meta={"role": effective_role, "review_round": effective_round, "run_state": run_state},
    )
    return {
        "ok": True,
        "executor": "antigravity",
        "executor_actual": "antigravity",
        "task_id": task_id,
        "conversation_id": conv_id,
        "run_state": run_state,
        "group_id": res.get("group_id", ""),
        "role": effective_role,
        "model_tier": final_model,
        "model_requested": model_requested,
        "model_resolved": final_model,
        "thinking_level": final_thinking,
        "model_reason": model_reason,
        "quota_decision": quota_decision,
        "vision_warning": str(res.get("vision_warning") or ""),
        "task": updated_task,
        "next_actions": [
            f"Antigravity bekerja. Panggil dispatch_to_antigravity(action='await_board', "
            f"board_id={(updated_task or task).get('board_id')}, wait_seconds=25) dan ulangi sampai ada laporan."
        ],
    }


def inspect_antigravity_config(expected_url: str) -> dict:
    statuses = []
    installed_all = True
    for cfg_path in ANTIGRAVITY_CONFIG_PATHS:
        exists = cfg_path.is_file()
        has_entry = False
        url_match = False
        current_url = ""
        if exists:
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                entry = data.get("mcpServers", {}).get(MCP_SERVER_KEY)
                if isinstance(entry, dict) and entry.get("url"):
                    has_entry = True
                    current_url = str(entry.get("url"))
                    url_match = current_url.rstrip("/") == expected_url.rstrip("/")
            except Exception:
                pass
        if not (has_entry and url_match):
            installed_all = False
        statuses.append(
            {
                "path": str(cfg_path),
                "exists": exists,
                "installed": has_entry,
                "url_match": url_match,
                "current_url": current_url,
            }
        )
    return {"installed": installed_all, "files": statuses}


def install_antigravity_config(local_url: str) -> dict:
    updated_paths = []
    for cfg_path in ANTIGRAVITY_CONFIG_PATHS:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
        servers[MCP_SERVER_KEY] = {"url": local_url}
        data["mcpServers"] = servers
        cfg_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        updated_paths.append(str(cfg_path))
    return {"ok": True, "updated": updated_paths, "status": inspect_antigravity_config(local_url)}


def uninstall_antigravity_config(local_url: str) -> dict:
    updated_paths = []
    for cfg_path in ANTIGRAVITY_CONFIG_PATHS:
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
                if MCP_SERVER_KEY in data["mcpServers"]:
                    del data["mcpServers"][MCP_SERVER_KEY]
                    cfg_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                    updated_paths.append(str(cfg_path))
        except Exception:
            pass
    return {"ok": True, "updated": updated_paths, "status": inspect_antigravity_config(local_url)}


def is_startup_enabled() -> bool:
    return STARTUP_SHORTCUT_PATH.is_file()


def set_startup_enabled(enabled: bool) -> bool:
    for legacy_name in LEGACY_STARTUP_SHORTCUT_NAMES:
        legacy_path = STARTUP_SHORTCUT_PATH.parent / legacy_name
        if legacy_path.is_file():
            legacy_path.unlink(missing_ok=True)
    if not enabled:
        if STARTUP_SHORTCUT_PATH.is_file():
            STARTUP_SHORTCUT_PATH.unlink(missing_ok=True)
        return False

    vbs_path = APP_DIR / "Launch-Relay.vbs"
    navy_ico = ASSETS_DIR / "relay-navy.ico"
    ico_path = navy_ico if navy_ico.is_file() else (ASSETS_DIR / "relay.ico")
    STARTUP_SHORTCUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$sh = New-Object -ComObject WScript.Shell; "
        f"$s = $sh.CreateShortcut('{STARTUP_SHORTCUT_PATH}'); "
        f"$s.TargetPath = 'wscript.exe'; "
        f"$s.Arguments = '\"{vbs_path}\"'; "
        f"$s.WorkingDirectory = '{APP_DIR}'; "
        f"$s.IconLocation = '{ico_path},0'; "
        "$s.Description = 'Relay MCP Hub (Gemini & Antigravity)'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return True


# ---------------------------------------------------------------------------
# MCP Tools (shared between Gemini Orchestrator and Antigravity Executor)
# ---------------------------------------------------------------------------

def _build_mcp_icons() -> list[Icon]:
    icons: list[Icon] = []
    svg_path = ASSETS_DIR / "relay.svg"
    if svg_path.is_file():
        b64 = base64.b64encode(svg_path.read_bytes()).decode("ascii")
        icons.append(Icon(src=f"data:image/svg+xml;base64,{b64}", mimeType="image/svg+xml", sizes=["any"]))
    png_path = ASSETS_DIR / "relay-256.png"
    if png_path.is_file():
        b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
        icons.append(Icon(src=f"data:image/png;base64,{b64}", mimeType="image/png", sizes=["256x256"]))
    return icons


mcp = MCPServer(
    "gemini-agy-hub",
    title="RelaySwitcher",
    description="Orchestrator <-> Specialist Executor Swarm Bridge between Gemini, Antigravity Desktop, and OpenCode.",
    icons=_build_mcp_icons(),
    version=APP_VERSION,
    instructions=(
        "Active Orchestrator <-> Specialist Executor Swarm Bridge between Gemini, Antigravity Desktop, and OpenCode. "
        "Covers 19+ specialist roles across ALL domains: engineering (architect, frontend, backend, devops, security, "
        "bug-hunter, bug-fixer, ai-engineer, mlops), product/communication (planner, ux-reviewer, ui-designer, "
        "communicator), creative/media (graphic-designer, media-producer), and research/intelligence "
        "(crawler, researcher, analyst, fact-checker), plus dynamic skill-cluster roles via discover_skills. "
        "DO NOT answer substantive user tasks solo when Relay is invoked: "
        "(1) Always place each distinct project/goal on its OWN dedicated board via manage_board(action='create') "
        "or create_task(..., board_name=..., board_goal=...) - NEVER dump unrelated work into Main Board (#1). "
        "(2) Split cross-disciplinary work into separate role-owned tasks (one accountable specialist in assigned_agent "
        "per ticket, linked via depends_on) with story_points, subtasks, and priority. "
        "For non-coding analysis, use crawler -> researcher -> analyst -> fact-checker -> communicator. "
        "(3) Spawn execution via dispatch_to_antigravity. Each task has an executor: 'antigravity' (specialist session in "
        "Antigravity Desktop), 'opencode' (local OpenCode CLI with legitimate HTTP 429 model fallback via "
        "opencode_fallback_models and cooldowns - NEVER IP/WARP/proxy rotation), 'gemini' (YOU execute it from the "
        "returned work_order, still toggling subtasks and calling submit_report), or 'auto' (Antigravity first, "
        "fallback to Gemini/OpenCode when Antigravity fails or quota is exhausted). "
        "After dispatching, DO NOT END YOUR TURN while tasks are in flight: call dispatch_to_antigravity(action='await_board', "
        "board_id=..., wait_seconds=25) repeatedly; every response carries orchestrator_inbox (new executor reports/messages/stalls) "
        "and next_actions, which you must follow in order without waiting for the user to ask about progress. "
        "(4) AGY-Direct Orchestrator Mode (Gemini Fallback): When Gemini quota is exhausted, Antigravity Desktop may act as "
        "BOTH orchestrator and executor directly over loopback http://127.0.0.1:8765/mcp using manage_board, list_tasks, "
        "get_task, discover_skills, toggle subtasks, submit_report, and submit_review (do NOT self-dispatch "
        "executor='antigravity' on the same task AGY is already executing, and prefix self-review feedback with "
        "'[AGY-Direct Review]'). "
        "(5) submit_report is rejected by an evidence gate when proof is missing (research needs source URLs, engineering needs "
        "verification). Review critically (self_check & review_focus), request revisions via submit_review(verdict='changes_requested', "
        "revision_subtasks=[...], auto_redispatch=True) for any gap/bug/slop, and approve only on Final Deal."
    ),
)


@mcp.tool()
def create_task(
    title: str,
    instructions: str,
    workspace_path: str = "",
    acceptance_criteria: str = "",
    priority: Literal["critical", "high", "normal", "low"] = "normal",
    board_id: int = 1,
    board_name: str = "",
    board_goal: str = "",
    column: Literal["backlog", "planned", "in_progress", "review", "done"] = "planned",
    feature_tag: str = "",
    story_points: int = 0,
    assigned_agent: str = "",
    subtasks: list[str] | None = None,
    depends_on: list[int] | None = None,
    notes_md: str = "",
    auto_dispatch: bool = False,
    executor: str = "",
    model: str = "",
    thinking_level: str = "",
    references: list[dict] | None = None,
) -> dict:
    """[Orchestrator / Gemini] Create a role-owned Kanban task with optional model/thinking_level and Satu Jiwa references (image/document/url). Pass board_name (and board_goal) to auto-route/create a dedicated board."""
    norm_agent = normalize_role(assigned_agent)
    store = _get_store()

    # Validate explicit model/thinking before inserting task
    req_model = str(model or "").strip()
    req_thinking = str(thinking_level or "").strip().lower()
    resolved_model_info: dict[str, Any] | None = None
    if req_model and req_model.lower() not in ("auto", "default") or req_thinking:
        m_check = _get_agy_capability_service().resolve_model(req_model or "auto", req_thinking)
        if not m_check.get("ok"):
            return _error_body(
                str(m_check.get("error") or "invalid_model"),
                str(m_check.get("message") or "Model/thinking_level tidak valid."),
            )
        resolved_model_info = m_check

    # Validate references before inserting task
    valid_refs, invalid_refs = _validate_references_batch(references)
    if invalid_refs:
        return _error_body(
            "unprocessable_entity",
            "Satu atau lebih referensi tidak valid.",
            invalid_references=invalid_refs,
        )

    before_board_ids = {b["id"] for b in store.list_boards()} if (board_name or "").strip() else set()
    try:
        task = store.create_task(
            title=title,
            instructions=instructions,
            workspace_path=workspace_path,
            acceptance_criteria=acceptance_criteria,
            priority=priority,
            board_id=board_id,
            board_name=board_name,
            board_goal=board_goal,
            column=column,
            feature_tag=feature_tag,
            story_points=story_points,
            assigned_agent=norm_agent,
            subtasks=subtasks,
            depends_on=depends_on,
            notes_md=notes_md,
            executor=executor or "auto",
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    if resolved_model_info is not None:
        store.update_task_model_fields(
            task["id"],
            model_requested=req_model,
            model_resolved=str(resolved_model_info.get("model_resolved") or ""),
            thinking_level=str(resolved_model_info.get("thinking_level") or req_thinking),
            executor_actual="",
        )
    for ref in valid_refs:
        try:
            store.add_reference(
                task["id"],
                ref["kind"],
                ref["name"],
                ref["location"],
                ref.get("description", ""),
            )
        except ValueError:
            pass
    if valid_refs or resolved_model_info is not None:
        task = store.get_task(task["id"]) or task

    if before_board_ids and task["board_id"] not in before_board_ids:
        _publish_board_event("board_created", board_id=task["board_id"])
    _log_comm("gemini", "create_task", "ok", f"{task.get('ticket_key')} {task.get('title')} [{norm_agent or 'auto'}]", task_id=task["id"], board_id=task["board_id"])
    _publish_board_event("task_created", task_id=task["id"], board_id=task["board_id"])
    result: dict = {"ok": True, "task": task}
    if auto_dispatch:
        dispatch_res = _dispatch_task_internal(
            task["id"],
            model=req_model or "auto",
            workspace_path=workspace_path,
            use_swarm=False,
            role=norm_agent,
            thinking_level=req_thinking,
        )
        result["dispatch"] = dispatch_res
        if dispatch_res.get("ok") and dispatch_res.get("task"):
            result["task"] = dispatch_res["task"]
    if "dispatch" not in result:
        result["next_actions"] = _task_next_actions(result["task"])
    return _with_inbox(result, result["task"].get("board_id"))


@mcp.tool()
def list_tasks(
    status: str = "all",
    board_id: int | None = None,
    project_id: int | None = None,
    feature_tag: str = "",
    priority: str = "",
    limit: int = 30,
) -> dict:
    """[Both] List tasks on the shared Kanban board (filterable by board_id or project_id, compact view including model/thinking, specialist role, deal status, review round, and active subtask)."""
    tasks = _get_store().list_tasks(
        status=status,
        board_id=board_id,
        project_id=project_id,
        feature_tag=feature_tag,
        priority=priority,
        limit=limit,
        include_messages=False,
    )
    compact = [
        {
            "id": t["id"],
            "board_seq": t.get("board_seq", 0),
            "ticket_key": t.get("ticket_key", f"#{t['id']}"),
            "title": t["title"],
            "board_id": t["board_id"],
            "board_name": t.get("board_name", ""),
            "board_phase": t.get("board_phase", ""),
            "project_id": t.get("project_id"),
            "project_name": t.get("project_name", ""),
            "project": t.get("project"),
            "column_key": t["column_key"],
            "status": t["status"],
            "priority": t["priority"],
            "feature_tag": t["feature_tag"],
            "story_points": t["story_points"],
            "assigned_agent": t["assigned_agent"],
            "executor": t.get("executor", "auto"),
            "executor_actual": t.get("executor_actual", ""),
            "model_tier": t.get("model_tier", ""),
            "model_requested": t.get("model_requested", ""),
            "model_resolved": t.get("model_resolved", ""),
            "thinking_level": t.get("thinking_level", ""),
            "subtask_done": t["subtask_done"],
            "subtask_in_progress": t.get("subtask_in_progress", 0),
            "subtask_total": t["subtask_total"],
            "active_subtask_title": t.get("active_subtask_title", ""),
            "deal_status": t.get("deal_status", "open"),
            "review_round": t.get("review_round", 0),
            "blocked_by_ids": [b["id"] for b in t["blocked_by"]],
            "agy_conversation_id": t["agy_conversation_id"],
            "agy_run_state": t["agy_run_state"],
            "workspace_path": t["workspace_path"],
            "updated_at": t["updated_at"],
        }
        for t in tasks
    ]
    out: dict = {"count": len(compact), "tasks": compact}
    if board_id is not None:
        out["next_actions"] = _board_digest(_get_store(), board_id)["next_actions"]
    return _with_inbox(out, board_id)


@mcp.tool()
def get_task(task_id: int) -> dict:
    """[Both] Get full task details, Satu Jiwa context_envelope, references, artifacts, subtasks, dependencies, notes, live Antigravity run state, report, and messages."""
    store = _get_store()
    task = store.get_task(task_id)
    if not task:
        return {"ok": False, "error": f"Task #{task_id} not found."}
    conv_id = str(task.get("agy_conversation_id") or "").strip()
    if conv_id and task.get("column_key") != "done":
        bridge = _get_bridge()
        b_status = bridge.status(verify=False)
        if b_status.get("connected"):
            live = bridge.get_conversation_state(conv_id)
            if live.get("ok") and live.get("run_state"):
                new_state = str(live["run_state"]).strip()
                if new_state and new_state != task.get("agy_run_state"):
                    store.update_meta(task_id, agy_run_state=new_state)
                    task["agy_run_state"] = new_state
                    _publish_board_event("agy_state_changed", task_id=task_id, board_id=task["board_id"])
    board = store.get_board(int(task.get("board_id") or 1), include_tasks=False)
    role_id = normalize_role(task.get("assigned_agent") or "")
    upstream = _build_upstream(store, task)
    eff_exec = _resolve_executor(task, board)
    envelope = _build_task_envelope(store, task, board, role_id, eff_exec)
    refs = task.get("references") if isinstance(task.get("references"), list) else store.list_references(task_id)
    arts = task.get("artifacts") if isinstance(task.get("artifacts"), list) else store.list_artifacts(task_id)
    out: dict = {
        "ok": True,
        "task": task,
        "context_envelope": envelope,
        "references": refs,
        "artifacts": arts,
        "executor_effective": eff_exec,
        "upstream": upstream,
        "report_requirements": report_requirements(role_id),
        "orchestrator_next_actions": _task_next_actions(task, board),
    }
    if eff_exec == "gemini" and task.get("column_key") != "done":
        out["work_order"] = _build_work_order(task, board, upstream, role_id, envelope=envelope)
    return _with_inbox(out, task.get("board_id"))


@mcp.tool()
def claim_next_task(board_id: int | None = None, assigned_agent: str = "") -> dict:
    """[Executor / Antigravity] Claim the highest-priority unblocked pending/changes_requested task."""
    task = _get_store().claim_next_task(
        board_id=board_id, assigned_agent=normalize_role(assigned_agent)
    )
    if not task:
        return {"ok": True, "task": None, "message": "No unblocked pending or changes_requested tasks."}
    _publish_board_event("task_claimed", task_id=task["id"], board_id=task["board_id"])
    return {"ok": True, "task": task}


@mcp.tool()
def submit_report(
    task_id: int,
    summary: str,
    files_changed: list[str] | None = None,
    verification_result: str = "",
    diff_snippet: str = "",
    questions: str = "",
    self_check: str = "",
    review_focus: str = "",
    artifacts: list[dict] | None = None,
) -> dict:
    """[Executor / Antigravity / OpenCode] Submit a concise report with proactive self_check, review_focus, and optional output artifacts (image/document/url) so downstream tasks and reviewers share the exact evidence."""
    store = _get_store()
    res = store.submit_report(
        task_id=task_id,
        summary=summary,
        files_changed=files_changed,
        verification_result=verification_result,
        diff_snippet=diff_snippet,
        questions=questions,
        self_check=self_check,
        review_focus=review_focus,
    )
    if res.get("ok"):
        task = res.get("task") or {}
        round_num = int(task.get("review_round") or 1)
        recorded_arts: list[dict] = []
        invalid_arts: list[dict] = []
        if isinstance(artifacts, list) and artifacts:
            roots = _allowed_workspace_roots()
            for idx, item in enumerate(artifacts):
                ok, check = _validate_ref_or_artifact(item, allowed_roots=roots, verify_image_file=True)
                if ok and isinstance(check, dict):
                    try:
                        ar = store.add_artifact(
                            task_id,
                            check["kind"],
                            check["name"],
                            check["location"],
                            check.get("description", ""),
                            added_in_round=round_num,
                            valid=True,
                        )
                        recorded_arts.append(ar)
                    except ValueError as exc:
                        invalid_arts.append({"index": idx, "name": check["name"], "reason": str(exc)})
                else:
                    reason = str(check)
                    raw_kind = str(item.get("kind") or "document").strip().lower() if isinstance(item, dict) else "document"
                    if raw_kind not in ("image", "document", "url"):
                        raw_kind = "document"
                    raw_name = str(item.get("name") or f"artifact-{idx + 1}")[:MAX_NAME_LEN] if isinstance(item, dict) else f"artifact-{idx + 1}"
                    raw_loc = str(item.get("location") or "")[:MAX_LOCATION_PATH_LEN] if isinstance(item, dict) else ""
                    raw_desc = str(item.get("description") or "")[:MAX_DESCRIPTION_LEN] if isinstance(item, dict) else ""
                    if raw_kind == "image" and not raw_desc.strip():
                        raw_desc = "(invalid image artifact)"
                    if raw_kind == "url" and not (raw_loc.startswith("http://") or raw_loc.startswith("https://")):
                        raw_loc = "https://invalid.local"
                    if raw_loc:
                        try:
                            store.add_artifact(
                                task_id,
                                raw_kind,
                                raw_name,
                                raw_loc,
                                raw_desc,
                                added_in_round=round_num,
                                valid=False,
                                validation_error=reason[:300],
                            )
                        except ValueError:
                            pass
                    invalid_arts.append({"index": idx, "name": raw_name, "reason": reason})
            res["task"] = store.get_task(task_id) or task
            res["artifacts_recorded"] = len(recorded_arts)
            if invalid_arts:
                res["invalid_artifacts"] = invalid_arts
        _log_comm("executor", "submit_report", "ok", f"round={round_num} summary_len={len(summary or '')} arts={len(recorded_arts)}", task_id=task_id, board_id=task.get("board_id"))
        _publish_board_event("report_submitted", task_id=task_id, board_id=task.get("board_id"))
    else:
        _log_comm("relay", "submit_report", "rejected" if res.get("missing") else "error", str(res.get("missing") or res.get("error") or ""), task_id=task_id)
    return res


@mcp.tool()
def submit_review(
    task_id: int,
    verdict: Literal["approved", "changes_requested"],
    feedback: str = "",
    force: bool = False,
    revision_subtasks: list[str] | None = None,
    auto_redispatch: bool = False,
) -> dict:
    """[Orchestrator / Gemini] Critique Antigravity's report: approve (Final Deal -> done) or request changes (adds revision_subtasks, increments round, optionally auto_redispatch)."""
    res = _get_store().submit_review(
        task_id=task_id,
        verdict=verdict,
        feedback=feedback,
        force=force,
        revision_subtasks=revision_subtasks,
    )
    if res.get("ok"):
        task = res.get("task") or {}
        _publish_board_event("review_submitted", task_id=task_id, board_id=task.get("board_id"))
        if verdict == "changes_requested" and auto_redispatch:
            redispatch = _dispatch_task_internal(
                task_id=task_id,
                model="auto",
                review_feedback=feedback,
                review_round=int(res.get("review_round") or task.get("review_round") or 2),
            )
            res["redispatch"] = redispatch
            if redispatch.get("ok") and redispatch.get("task"):
                res["task"] = redispatch["task"]
    if res.get("ok"):
        t = res.get("task") or {}
        _log_comm("gemini", "submit_review", "ok", f"verdict={verdict} round={res.get('review_round')}", task_id=task_id, board_id=t.get("board_id"))
        b_id = t.get("board_id")
        res["next_actions"] = _board_digest(_get_store(), b_id)["next_actions"]
        return _with_inbox(res, b_id)
    _log_comm("relay", "submit_review", "rejected", str(res.get("error") or ""), task_id=task_id)
    return res


@mcp.tool()
def post_message(
    task_id: int,
    sender: Literal["gemini", "antigravity"],
    content: str,
) -> dict:
    """[Both] Post a short technical message, debate point, or question on a task thread."""
    res = _get_store().post_message(task_id=task_id, sender=sender, content=content)
    if res.get("ok"):
        _log_comm(sender, "post_message", "ok", (content or "")[:120], task_id=task_id)
        _publish_board_event("message_posted", task_id=task_id, meta={"sender": sender})
    return _with_inbox(res) if sender == "gemini" else res


@mcp.tool()
def manage_board(
    action: Literal["list", "create", "get", "update", "delete", "export_obsidian", "regroup"],
    board_id: int | None = None,
    name: str = "",
    goal: str = "",
    workspace_path: str = "",
    wip_in_progress: int | None = None,
    wip_review: int | None = None,
    pinned: bool | None = None,
    archived: bool | None = None,
    include_archived: bool = False,
    default_executor: str | None = None,
    agy_project_id: str | None = None,
    project_id: int | None = None,
    phase_label: str | None = None,
    vault_dir: str = "",
    force: bool = False,
) -> dict:
    """[Both] Manage goal-scoped Kanban boards grouped under optional Projects & phase_label (list, create, get, update, delete, export_obsidian, regroup)."""
    store = _get_store()
    # Security F-03: disallow adding arbitrary workspace_path outside config allowed_workspaces if configured
    if workspace_path and str(workspace_path).strip():
        cfg_roots = list(_effective_config().get("allowed_workspaces") or [])
        if cfg_roots:
            ws_check = _validate_allowed_workspace(workspace_path, roots=cfg_roots)
            if not ws_check.get("ok"):
                return _error_body("forbidden", str(ws_check.get("error") or "workspace_path di luar allowed_workspaces."))
    if action == "list":
        boards = store.list_boards(include_archived=include_archived, project_id=project_id)
        return {"ok": True, "count": len(boards), "boards": boards}
    if action == "create":
        try:
            board = store.create_board(
                name=name,
                goal=goal,
                workspace_path=workspace_path,
                wip_in_progress=3 if wip_in_progress is None else wip_in_progress,
                wip_review=3 if wip_review is None else wip_review,
                default_executor=default_executor or "auto",
                project_id=project_id,
                phase_label=phase_label or "",
            )
            _publish_board_event("board_created", board_id=board["id"])
            return {"ok": True, "board": board}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    if action == "get":
        bid = int(board_id or 1)
        board = store.get_board(bid, include_tasks=True)
        if not board:
            return {"ok": False, "error": f"Board #{bid} not found."}
        return {"ok": True, "board": board}
    if action == "update":
        if board_id is None:
            return {"ok": False, "error": "board_id is required for update."}
        kwargs: dict[str, Any] = dict(
            name=name if name != "" else None,
            goal=goal if goal != "" else None,
            workspace_path=workspace_path if workspace_path != "" else None,
            wip_in_progress=wip_in_progress,
            wip_review=wip_review,
            pinned=pinned,
            archived=archived,
            default_executor=default_executor,
            agy_project_id=agy_project_id,
            phase_label=phase_label,
        )
        if project_id is not None:
            kwargs["project_id"] = None if int(project_id) == 0 else int(project_id)
        res = store.update_board(int(board_id), **kwargs)
        if res.get("ok"):
            _publish_board_event("board_updated", board_id=int(board_id))
            if name != "":
                try:
                    res["agy_regroup"] = _regroup_board(int(board_id))
                except Exception as exc:
                    res["agy_regroup"] = {"ok": False, "error": str(exc)}
        return res
    if action == "delete":
        if board_id is None:
            return {"ok": False, "error": "board_id is required for delete."}
        res = store.delete_board(int(board_id), force=force)
        if res.get("ok"):
            _publish_board_event("board_deleted", board_id=int(board_id))
        return res
    if action == "regroup":
        if board_id is None:
            return {"ok": False, "error": "board_id is required for regroup."}
        return _regroup_board(int(board_id))
    if action == "export_obsidian":
        bid = int(board_id or 1)
        return store.export_to_obsidian(bid, export_dir=vault_dir or None)
    return {"ok": False, "error": f"Unknown board action '{action}'."}


@mcp.tool()
def update_task_flow(
    task_id: int,
    action: Literal[
        "move",
        "add_subtasks",
        "toggle_subtask",
        "set_dependencies",
        "update_notes",
        "update_meta",
        "confirm_final_deal",
        "add_reference",
        "remove_reference",
    ],
    column: str = "",
    subtasks: list[str] | None = None,
    subtask_id: int | None = None,
    subtask_done: bool | None = None,
    subtask_status: str | None = None,
    depends_on: list[int] | None = None,
    notes_md: str = "",
    feature_tag: str | None = None,
    story_points: int | None = None,
    assigned_agent: str | None = None,
    priority: str | None = None,
    executor: str | None = None,
    model: str | None = None,
    thinking_level: str | None = None,
    reference: dict | None = None,
    reference_id: int | None = None,
    note: str = "",
    force: bool = False,
) -> dict:
    """[Both] Update task workflow: move, subtasks, dependencies, notes, metadata (including model/thinking_level), add_reference/remove_reference, or confirm_final_deal."""
    store = _get_store()
    res: dict
    if action == "move":
        res = store.move_task(task_id=task_id, column=column, force=force)
    elif action == "add_subtasks":
        res = store.add_subtasks(task_id=task_id, subtasks=subtasks or [])
    elif action == "toggle_subtask":
        if subtask_id is None:
            return {"ok": False, "error": "subtask_id is required for toggle_subtask."}
        res = store.toggle_subtask(
            subtask_id=int(subtask_id), done=subtask_done, status=subtask_status
        )
    elif action == "set_dependencies":
        res = store.set_dependencies(task_id=task_id, depends_on=depends_on or [])
    elif action == "update_notes":
        res = store.update_notes(task_id=task_id, notes_md=notes_md)
    elif action == "update_meta":
        m_info: dict[str, Any] | None = None
        if model is not None or thinking_level is not None:
            cur_t = store.get_task(task_id)
            if not cur_t:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            req_m = str(model if model is not None else cur_t.get("model_requested") or "").strip()
            req_tl = str(thinking_level if thinking_level is not None else cur_t.get("thinking_level") or "").strip().lower()
            if req_m and req_m.lower() not in ("auto", "default") or req_tl:
                m_check = _get_agy_capability_service().resolve_model(req_m or "auto", req_tl)
                if not m_check.get("ok"):
                    return _error_body(
                        str(m_check.get("error") or "invalid_model"),
                        str(m_check.get("message") or "Model/thinking_level tidak valid."),
                    )
                m_info = {"req": req_m, "res": str(m_check.get("model_resolved") or ""), "tl": str(m_check.get("thinking_level") or req_tl)}
            else:
                m_info = {"req": "", "res": "", "tl": ""}
        res = store.update_meta(
            task_id=task_id,
            feature_tag=feature_tag,
            story_points=story_points,
            assigned_agent=normalize_role(assigned_agent) if assigned_agent is not None else None,
            priority=priority,
            depends_on=depends_on,
            notes_md=notes_md if notes_md != "" else None,
            executor=executor,
        )
        if res.get("ok") and m_info is not None:
            store.update_task_model_fields(
                task_id,
                model_requested=m_info["req"],
                model_resolved=m_info["res"],
                thinking_level=m_info["tl"],
                executor_actual=str((res.get("task") or {}).get("executor_actual") or ""),
            )
            res["task"] = store.get_task(task_id) or res.get("task")
    elif action == "confirm_final_deal":
        res = store.confirm_final_deal(task_id=task_id, actor="antigravity", note=note)
    elif action == "add_reference":
        ok, check = _validate_ref_or_artifact(reference, verify_image_file=True)
        if not ok or not isinstance(check, dict):
            return _error_body("unprocessable_entity", str(check))
        try:
            ref_res = store.add_reference(
                task_id, check["kind"], check["name"], check["location"], check.get("description", "")
            )
            res = {"ok": True, "reference": store.get_reference(ref_res["id"]), "task": store.get_task(task_id)}
        except ValueError as exc:
            return _error_body("unprocessable_entity", str(exc))
    elif action == "remove_reference":
        if reference_id is None:
            return _error_body("bad_request", "reference_id is required for remove_reference.")
        try:
            store.remove_reference(int(reference_id))
            res = {"ok": True, "reference_id": int(reference_id), "task": store.get_task(task_id)}
        except ValueError as exc:
            return _error_body("not_found", str(exc))
    else:
        return {"ok": False, "error": f"Unknown flow action '{action}'."}

    if res.get("ok"):
        t = res.get("task") or {}
        _publish_board_event("task_updated", task_id=task_id, board_id=t.get("board_id"), meta={"action": action})
    return res


def _await_task_update_blocking(task_id: int, wait_seconds: int = 20) -> dict:
    """Wait synchronously (run in worker thread by MCPServer) for live task progress or completion."""
    clamped_wait = max(1, min(int(wait_seconds or 20), 25))
    deadline = time.monotonic() + clamped_wait
    store = _get_store()
    initial = store.get_task(task_id)
    if not initial:
        return {"ok": False, "error": f"Task #{task_id} not found."}

    init_status = initial.get("status")
    init_msg_count = len(initial.get("messages") or [])
    init_sub_sig = tuple((s["id"], s["status"]) for s in (initial.get("subtasks") or []))
    init_run_state = str(initial.get("agy_run_state") or "")

    def _finish(cur: dict, updated: bool, waited: float) -> dict:
        store.ack_events(task_id=task_id)
        board = store.get_board(int(cur.get("board_id") or 1), include_tasks=False)
        res = {
            "ok": True,
            "updated": updated,
            "waited_seconds": round(waited, 1),
            "task": cur,
            "next_actions": _task_next_actions(cur, board),
        }
        return _with_inbox(res, cur.get("board_id"))

    while time.monotonic() < deadline:
        time.sleep(1.5)
        cur = store.get_task(task_id)
        if not cur:
            return {"ok": False, "error": f"Task #{task_id} not found."}
        _sync_run_state(cur)
        cur = store.get_task(task_id) or cur

        cur_status = cur.get("status")
        cur_msgs = cur.get("messages") or []
        cur_sub_sig = tuple((s["id"], s["status"]) for s in (cur.get("subtasks") or []))
        cur_run_state = str(cur.get("agy_run_state") or "")

        changed = (
            cur_status in ("needs_review", "done")
            and cur_status != init_status
            or len(cur_msgs) > init_msg_count
            and (cur_msgs[-1].get("sender") == "antigravity")
            or cur_sub_sig != init_sub_sig
            or (init_run_state == "RUN_STATE_RUNNING" and cur_run_state == "RUN_STATE_IDLE")
        )
        if changed:
            return _finish(cur, True, clamped_wait - max(0.0, deadline - time.monotonic()))

    latest = store.get_task(task_id) or initial
    return _finish(latest, False, clamped_wait)


def _await_board_blocking(board_id: int | None, wait_seconds: int = 20) -> dict:
    """Board-level long-poll: returns as soon as any executor report/message/stall is waiting for the orchestrator."""
    clamped = max(1, min(int(wait_seconds or 20), 25))
    store = _get_store()
    deadline = time.monotonic() + clamped
    started = time.monotonic()
    inbox: dict = {"count": 0, "items": []}
    while True:
        inbox = store.pending_events(board_id=board_id, limit=10)
        in_flight = [
            t
            for t in store.list_tasks(status="in_progress", board_id=board_id, limit=100, include_messages=False)
            if _resolve_executor(t) != "gemini"
        ]
        if inbox["count"] or not in_flight or time.monotonic() >= deadline:
            break
        time.sleep(1.5)
        for t in in_flight:
            if t.get("agy_conversation_id") and t.get("executor") != "gemini":
                try:
                    _sync_run_state(t)
                except Exception:
                    pass
    if inbox["items"]:
        for it in inbox["items"]:
            store.ack_events(task_id=int(it["task_id"]))
    digest = _board_digest(store, board_id)
    return {
        "ok": True,
        "updated": bool(inbox["items"]),
        "waited_seconds": round(time.monotonic() - started, 1),
        "orchestrator_inbox": inbox,
        "board": digest["digest"],
        "next_actions": digest["next_actions"],
    }


@mcp.tool()
def dispatch_to_antigravity(
    task_id: int = 0,
    model: str = "auto",
    thinking_level: str = "",
    workspace_path: str = "",
    use_swarm: bool = False,
    role: str = "",
    action: Literal["dispatch", "await_update", "await_board", "confirm_deal"] = "dispatch",
    wait_seconds: int = 0,
    review_feedback: str = "",
    board_id: int | None = None,
    executor: str = "",
) -> dict:
    """[Orchestrator / Gemini] Run a task (action='dispatch': Antigravity, OpenCode, or Gemini work_order with Satu Jiwa context_envelope & live quota guard), long-poll one task (await_update), long-poll the whole board (await_board), or sign off Final Deal (confirm_deal)."""
    if action == "await_board":
        return _await_board_blocking(board_id, wait_seconds=wait_seconds or 20)
    if not task_id:
        return {"ok": False, "error": "task_id is required for this action."}
    if action == "await_update":
        return _await_task_update_blocking(task_id, wait_seconds=wait_seconds or 20)
    if action == "confirm_deal":
        res = _get_store().confirm_final_deal(task_id=task_id, actor="gemini", note=review_feedback)
        if res.get("ok"):
            task = res.get("task") or {}
            _publish_board_event("deal_confirmed", task_id=task_id, board_id=task.get("board_id"))
        return res

    res = _dispatch_task_internal(
        task_id=task_id,
        model=model,
        workspace_path=workspace_path,
        use_swarm=use_swarm,
        role=role,
        review_feedback=review_feedback,
        executor=executor,
        thinking_level=thinking_level,
    )
    if res.get("ok") and res.get("executor") == "antigravity" and wait_seconds and int(wait_seconds) > 0:
        waited = _await_task_update_blocking(task_id, wait_seconds=int(wait_seconds))
        res["await_result"] = waited
        if waited.get("ok") and waited.get("task"):
            res["task"] = waited["task"]
    if action == "dispatch":
        _log_comm(
            "relay",
            "dispatch",
            "ok" if res.get("ok") else "error",
            f"executor={res.get('executor')} model={res.get('model_resolved') or res.get('model_tier')} thinking={res.get('thinking_level','')} {res.get('error','')}"[:260],
            task_id=task_id,
        )
    return _with_inbox(res, (res.get("task") or {}).get("board_id"))


@mcp.tool()
def manage_project(
    action: Literal["list", "create", "get", "update", "delete"],
    project_id: int | None = None,
    name: str = "",
    description: str = "",
    force: bool = False,
) -> dict:
    """[Both] Manage Projects that group multi-phase Kanban boards (list, create, get, update, delete)."""
    store = _get_store()
    if action == "list":
        projects = store.list_projects()
        return {"ok": True, "count": len(projects), "projects": projects}
    if action == "create":
        try:
            res = store.create_project(name=name, description=description)
            _publish_board_event("sidebar_updated", meta={"entity": "project", "action": "create"})
            return res
        except ValueError as exc:
            return _error_body("unprocessable_entity", str(exc))
    if action == "get":
        if project_id is None:
            return _error_body("bad_request", "project_id is required for get.")
        proj = store.get_project(int(project_id))
        if not proj:
            return _error_body("not_found", f"Project #{project_id} not found.")
        boards = store.list_boards(include_archived=True, project_id=int(project_id))
        return {"ok": True, "project": proj, "boards": boards}
    if action == "update":
        if project_id is None:
            return _error_body("bad_request", "project_id is required for update.")
        try:
            proj = store.update_project(
                int(project_id),
                name=name if name != "" else None,
                description=description if description != "" else None,
            )
        except ValueError as exc:
            return _error_body("unprocessable_entity", str(exc))
        if not proj:
            return _error_body("not_found", f"Project #{project_id} not found.")
        _publish_board_event("sidebar_updated", meta={"entity": "project", "action": "update"})
        return {"ok": True, "project": proj}
    if action == "delete":
        if project_id is None:
            return _error_body("bad_request", "project_id is required for delete.")
        try:
            res = store.delete_project(int(project_id), force=force)
        except ValueError as exc:
            return _error_body("conflict", str(exc))
        if not res.get("ok"):
            return _error_body("not_found", str(res.get("error") or f"Project #{project_id} not found."))
        _publish_board_event("sidebar_updated", meta={"entity": "project", "action": "delete"})
        return res
    return _error_body("bad_request", f"Unknown project action '{action}'.")


@mcp.tool()
def manage_reference(
    action: Literal["list", "add", "remove"],
    task_id: int | None = None,
    reference_id: int | None = None,
    kind: str = "",
    name: str = "",
    location: str = "",
    description: str = "",
) -> dict:
    """[Both] Manage Satu Jiwa task references (image/document/url) attached to a task so every executor receives identical context."""
    store = _get_store()
    if action == "list":
        if task_id is None:
            return _error_body("bad_request", "task_id is required for list.")
        if not store.get_task(int(task_id)):
            return _error_body("not_found", f"Task #{task_id} not found.")
        refs = store.list_references(int(task_id))
        return {"ok": True, "task_id": int(task_id), "count": len(refs), "references": refs}
    if action == "add":
        if task_id is None:
            return _error_body("bad_request", "task_id is required for add.")
        ok, check = _validate_ref_or_artifact(
            {"kind": kind, "name": name, "location": location, "description": description},
            verify_image_file=True,
        )
        if not ok or not isinstance(check, dict):
            return _error_body("unprocessable_entity", str(check))
        try:
            created = store.add_reference(
                int(task_id),
                check["kind"],
                check["name"],
                check["location"],
                check.get("description", ""),
            )
        except ValueError as exc:
            return _error_body("unprocessable_entity", str(exc))
        ref_obj = store.get_reference(created["id"])
        t = store.get_task(int(task_id)) or {}
        _publish_board_event("task_updated", task_id=int(task_id), board_id=t.get("board_id"), meta={"action": "add_reference"})
        return {"ok": True, "reference": ref_obj}
    if action == "remove":
        if reference_id is None:
            return _error_body("bad_request", "reference_id is required for remove.")
        ref_before = store.get_reference(int(reference_id))
        try:
            store.remove_reference(int(reference_id))
        except ValueError as exc:
            return _error_body("not_found", str(exc))
        if ref_before:
            _publish_board_event("task_updated", task_id=ref_before["task_id"], meta={"action": "remove_reference"})
        return {"ok": True, "reference_id": int(reference_id)}
    return _error_body("bad_request", f"Unknown reference action '{action}'.")


@mcp.tool()
def relay_status(refresh: bool = False) -> dict:
    """[Both] Inspect live Relay status: AGY weekly/5h quota snapshot, dynamic model catalog + thinking levels, quota guard decision, projects summary, and boards summary. Set refresh=True to queue an async AGY CLI refresh (10s rate limit)."""
    svc = _get_agy_capability_service()
    queued = False
    rate_limited = False
    retry_after = 0.0
    if refresh:
        allowed, wait_s = svc.check_manual_rate_limit(10.0)
        if not allowed:
            rate_limited = True
            retry_after = round(wait_s, 1)
        else:
            loop = _active_runtime.event_bus._loop if _active_runtime is not None else None
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(svc.refresh(("quota", "models"), reason="manual_mcp"))
                )
                queued = True
    snap = svc.snapshot_view()
    guard = _evaluate_agy_guard()
    store = _get_store()
    oc_mgr = _get_opencode_manager()
    oc_sessions = oc_mgr.list_sessions(limit=20)
    oc_active = [
        {
            "task_id": s.get("task_id"),
            "title": s.get("title"),
            "agent": s.get("agent"),
            "model": s.get("model"),
            "pid": s.get("pid"),
            "elapsed_seconds": s.get("elapsed_seconds"),
            "status": s.get("status"),
        }
        for s in oc_sessions
        if s.get("status") == "running"
    ][:5]
    rt = _active_runtime
    if rt is not None:
        t_snap = rt.tunnel.snapshot()
        tunnel_health = {
            "state": t_snap.get("state", "stopped"),
            "effective_state": t_snap.get(
                "effective_state",
                compute_effective_tunnel_state(
                    str(t_snap.get("state", "stopped")),
                    bool(t_snap.get("dns_ready", False)),
                    str(t_snap.get("dns_status", "idle")),
                ),
            ),
            "provider": t_snap.get("provider", "auto"),
            "active_provider": t_snap.get("active_provider", "cloudflare"),
            "failover_active": bool(t_snap.get("failover_active", False)),
            "dns_ready": bool(t_snap.get("dns_ready", False)),
            "dns_status": t_snap.get("dns_status", "idle"),
            "error_category": t_snap.get("error_category", ""),
            "protocol": t_snap.get("protocol", "http2"),
            "edge_ip_version": t_snap.get("edge_ip_version", "4"),
            "retry_count": int(t_snap.get("retry_count", 0)),
            "next_retry_seconds": int(t_snap.get("next_retry_seconds", 0)),
            "ready_connections": int(t_snap.get("ready_connections", 0)),
        }
        local_mcp_url = rt.local_mcp_url
    else:
        cfg = _effective_config()
        tunnel_health = {"state": "unknown", "effective_state": "unknown", "dns_ready": False, "dns_status": "idle"}
        local_mcp_url = f"http://127.0.0.1:{int(cfg.get('port', 8765))}/mcp"
    return {
        "ok": True,
        "version": APP_VERSION,
        "refresh_queued": queued,
        "rate_limited": rate_limited,
        "retry_after_seconds": retry_after,
        "agy_capabilities": snap,
        "quota_guard": guard,
        "gemini_quota": _get_gemini_quota_tracker().get_view(agy_gemini_snapshot=snap),
        "tunnel_health": tunnel_health,
        "opencode_sessions": {
            "active_count": len(oc_active),
            "recent_count": len(oc_sessions),
            "rate_limited_count": sum(1 for s in oc_sessions if s.get("rate_limited")),
            "cooldowns": oc_mgr.get_model_cooldowns(),
            "active": oc_active,
        },
        "agy_direct_mode": {
            "supported": True,
            "local_mcp_url": local_mcp_url,
            "note": (
                "When Gemini quota is exhausted, Antigravity Desktop can act as both orchestrator "
                "and executor over loopback MCP (prefix self-reviews with '[AGY-Direct Review]')."
            ),
        },
        "projects": store.list_projects(),
        "boards_summary": store.get_boards_summary(),
    }


@mcp.tool()
def discover_skills(
    action: Literal["clusters", "list", "recommend", "read", "refresh"] = "clusters",
    query: str = "",
    cluster: str = "",
    provider: str = "",
    role: str = "",
    skill_id: str = "",
    limit: int = 8,
) -> dict:
    """[Both / Gemini] Discover and cluster all locally installed SKILL.md capabilities across providers (plugins, agents, builtin), recommend the best cluster/skills/dynamic role for a task, or safely read an installed skill's SKILL.md excerpt so even Pure Gemini inherits local skill methodologies."""
    svc = get_skill_catalog_service()
    if action == "refresh":
        summary = svc.public_summary(force_refresh=True)
        return {
            "ok": True,
            "scanned_at": summary["scanned_at"],
            "total_skills": summary["total_skills"],
            "total_clusters": summary["total_clusters"],
            "providers": summary["providers"],
            "dynamic_roles_count": len(svc.derived_roles()),
        }
    if action == "read":
        if not str(skill_id or "").strip():
            return _error_body("bad_request", "skill_id wajib diisi untuk action='read'.")
        res = svc.read_skill_excerpt(skill_id)
        if not res.get("ok"):
            return _error_body("not_found", str(res.get("error") or "Skill tidak ditemukan."))
        return res
    if action == "recommend":
        rec = svc.recommend_skills_for_task(
            role_id=role,
            title=query,
            instructions=query,
            limit=max(1, min(int(limit or 8), 12)),
        )
        return {"ok": True, **rec}
    if action == "list":
        summary = svc.public_summary(query=query, cluster=cluster, provider=provider)
        flat: list[dict[str, Any]] = []
        for cl in summary["clusters"]:
            for s in cl["skills"]:
                flat.append({**s, "cluster_label": cl["label"], "role_id": cl["role_id"]})
        cap = max(1, min(int(limit or 25), 100))
        return {
            "ok": True,
            "total_skills": summary["total_skills"],
            "matched_skills": len(flat),
            "skills": flat[:cap],
        }
    # Default: "clusters" - compact overview of capability clusters + derived roles + top skills
    summary = svc.public_summary(query=query, cluster=cluster, provider=provider)
    compact_clusters = [
        {
            "id": cl["id"],
            "label": cl["label"],
            "role_id": cl["role_id"],
            "role_label": cl["role_label"],
            "focus": cl["focus"],
            "skill_count": cl["skill_count"],
            "providers": cl["providers"],
            "multi_provider": cl["multi_provider"],
            "sample_skills": [s["id"] for s in cl["skills"][:8]],
        }
        for cl in summary["clusters"]
        if cl["skill_count"] > 0
    ]
    return {
        "ok": True,
        "scanned_at": summary["scanned_at"],
        "total_skills": summary["total_skills"],
        "total_clusters": len(compact_clusters),
        "providers": summary["providers"],
        "clusters": compact_clusters,
    }


@mcp.tool()
def workspace_fs(
    action: Literal["list_roots", "list", "read", "write", "edit", "search"],
    root: str = "",
    path: str = "",
    content: str = "",
    target_text: str = "",
    replacement_text: str = "",
    query: str = "",
    start_line: int = 1,
    end_line: int = 300,
) -> dict:
    """[Both / Pure Gemini] Sandboxed file access inside allowed local workspace folders (board.workspace_path or Settings allowed_workspaces). Blocks path traversal and secrets."""
    res = run_workspace_fs(
        action=action,
        allowed_roots=_allowed_workspace_roots(),
        root=root,
        path=path,
        content=content,
        target_text=target_text,
        replacement_text=replacement_text,
        query=query,
        start_line=start_line,
        end_line=end_line,
    )
    _log_comm(
        "gemini",
        f"workspace_fs:{action}",
        "ok" if res.get("ok") else "rejected",
        f"{path or root or 'roots'} {res.get('error', '')}"[:180],
    )
    return res


@mcp.tool()
def orchestrate_swarm(
    action: Literal["spawn", "status", "list", "review", "stop"] = "list",
    board_id: int = 1,
    goal: str = "",
    workers: list[dict] | None = None,
    workspace_path: str = "",
    max_parallel: int = 2,
    default_executor: str = "auto",
    require_review_gate: bool = True,
    free_only: bool = True,
    created_by: str = "gemini",
    swarm_id: str = "",
    task_id: int = 0,
    verdict: Literal["approved", "needs_revision", "changes_requested"] = "approved",
    feedback: str = "",
    auto_respawn: bool = True,
    limit: int = 20,
) -> dict:
    """[All: Gemini / AGY / OpenCode] Spawn, monitor, review, or stop parallel specialist sub-agent swarms with strict file-ownership conflict detection and benchmark-ranked free-model HTTP 429 failover (no IP/WARP rotation)."""
    orch = _get_swarm_orchestrator()
    if action == "list":
        return {"ok": True, "swarms": orch.list_swarms(limit=max(1, min(int(limit or 20), 50)))}
    if action == "status":
        if not str(swarm_id or "").strip():
            return _error_body("bad_request", "swarm_id wajib diisi untuk action='status'.")
        return orch.get_swarm(str(swarm_id).strip())
    if action == "stop":
        if not str(swarm_id or "").strip():
            return _error_body("bad_request", "swarm_id wajib diisi untuk action='stop'.")
        return orch.stop_swarm(str(swarm_id).strip())
    if action == "review":
        if not str(swarm_id or "").strip() or int(task_id or 0) <= 0:
            return _error_body("bad_request", "swarm_id dan task_id wajib diisi untuk action='review'.")
        return orch.review_worker(
            str(swarm_id).strip(),
            int(task_id),
            verdict=str(verdict or "approved"),
            feedback=str(feedback or ""),
            auto_respawn=bool(auto_respawn),
            reviewer=str(created_by or "gemini"),
        )
    if action == "spawn":
        if not str(goal or "").strip() or not isinstance(workers, list) or not workers:
            return _error_body("bad_request", "goal dan workers (1..8) wajib diisi untuk action='spawn'.")
        res = orch.plan_and_spawn(
            int(board_id or 1),
            str(goal).strip(),
            workers,
            workspace_path=str(workspace_path or ""),
            max_parallel=int(max_parallel or 2),
            default_executor=str(default_executor or "auto"),
            require_review_gate=bool(require_review_gate),
            created_by=str(created_by or "gemini"),
            free_only=bool(free_only),
        )
        _log_comm(
            str(created_by or "gemini"),
            "orchestrate_swarm:spawn",
            "ok" if res.get("ok") else "rejected",
            f"goal={str(goal)[:80]} err={res.get('error', '')}",
            board_id=int(board_id or 1),
        )
        return res
    return _error_body("bad_request", f"Unknown orchestrate_swarm action '{action}'.")


# ---------------------------------------------------------------------------
# Runtime Controller & Starlette App Factory
# ---------------------------------------------------------------------------

class HubRuntime:
    def __init__(
        self,
        tunnel: CloudflaredManager | None = None,
        on_show_window: Callable[[], None] | None = None,
    ) -> None:
        self.config = load_config()
        self.tunnel = tunnel or CloudflaredManager(app_dir=APP_DIR, data_dir=DATA_DIR)
        self.on_show_window = on_show_window
        self.started_at = _now()
        self._started_monotonic = time.monotonic()
        self._tunnel_port: int | None = None
        self.probe_last: dict | None = None
        self.quota_guard_last: dict | None = None
        self.agy_bridge = _make_agy_bridge(DATA_DIR)
        self.opencode_manager = _make_opencode_manager(self.config)
        self.event_bus = event_bus
        init_db()
        self.deps = DependencyManager(app_dir=APP_DIR, data_dir=DATA_DIR, local_port=self.port)
        self._deps_cache: dict | None = None
        self._deps_cache_at: float = 0.0
        self.swarm_orchestrator = SwarmOrchestrator(
            _get_store(),
            opencode_manager=self.opencode_manager,
            agy_bridge=self.agy_bridge,
            skill_catalog=get_skill_catalog_service(),
            allowed_roots_getter=_allowed_workspace_roots,
            on_event=lambda name, meta: _publish_board_event(name, meta=meta),
        )
        self.gemini_quota = GeminiQuotaTracker(
            load_cache=lambda k: _get_store().get_cache(k),
            save_cache=lambda k, v: _get_store().set_cache(k, v),
        )
        self.update_checker = UpdateCheckerService(
            current_version=APP_VERSION,
            load_cache=lambda k: _get_store().get_cache(k),
            save_cache=lambda k, v: _get_store().set_cache(k, v),
        )
        self.agy_capabilities = _make_agy_capability_service(
            lambda: self.config,
            on_event=self._on_agy_capability_event,
        )
        global _active_runtime
        _active_runtime = self

    def _on_agy_capability_event(self, event_name: str, payload: dict[str, Any]) -> None:
        self.event_bus.publish(event_name, meta=payload)
        status = "error" if payload.get("error") else "ok"
        detail = f"source={payload.get('source', '')} status={payload.get('status', '')} {payload.get('error') or ''}".strip()
        _log_comm("agy", event_name, status=status, detail=detail[:240])

    @property
    def port(self) -> int:
        return int(self.config.get("port", 8765))

    @property
    def tunnel_port(self) -> int:
        """Isolated loopback port for untrusted tunnel ingress (never exposes dashboard/API)."""
        if self._tunnel_port is not None:
            return self._tunnel_port
        return self.port

    def allocate_tunnel_port(self) -> int:
        """Pick an available loopback port strictly separate from the local dashboard port."""
        if self._tunnel_port is not None:
            return self._tunnel_port
        import socket as _sock

        for candidate in (self.port + 1, self.port + 11, 0):
            s = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", candidate))
                chosen = int(s.getsockname()[1])
                if chosen != self.port:
                    self._tunnel_port = chosen
                    return chosen
            except OSError:
                continue
            finally:
                s.close()
        self._tunnel_port = self.port + 1
        return self._tunnel_port

    @property
    def auth_token(self) -> str:
        return str(self.config.get("auth_token", "")).strip()

    @property
    def local_mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def get_gemini_urls(self) -> dict[str, str]:
        snap = self.tunnel.snapshot()
        pub = snap["public_url"]
        if not pub:
            return {"with_token": "", "base_url": "", "bearer_token": self.auth_token}
        return {
            "with_token": f"{pub}/mcp/{self.auth_token}",
            "base_url": f"{pub}/mcp",
            "bearer_token": self.auth_token,
        }

    def start_tunnel(self) -> None:
        self.probe_last = None
        self.tunnel.start(
            port=self.tunnel_port,
            named_tunnel_token=str(self.config.get("named_tunnel_token", "")),
            named_tunnel_hostname=str(self.config.get("named_tunnel_hostname", "")),
            provider=str(self.config.get("tunnel_provider", "auto")),
        )

    def get_deps_status(self, force_refresh: bool = False) -> dict:
        now_m = time.monotonic()
        if not force_refresh and self._deps_cache is not None and (now_m - self._deps_cache_at) < 30.0:
            return self._deps_cache
        snap = self.deps.get_status()
        self._deps_cache = snap
        self._deps_cache_at = now_m
        return snap

    def state_payload(self) -> dict:
        tunnel_snap = self.tunnel.snapshot()
        urls = self.get_gemini_urls()
        store = _get_store()
        agy_cap_view = self.agy_capabilities.snapshot_view()
        guard = self.agy_capabilities.evaluate_guard()
        self.quota_guard_last = guard
        skill_cat = get_skill_catalog_service().get_catalog()
        return {
            "app": {
                "name": "RelaySwitcher",
                "version": APP_VERSION,
                "publisher": APP_PUBLISHER,
                "copyright": APP_COPYRIGHT,
                "port": self.port,
                "theme": self.config.get("theme", "light"),
                "default_executor": str(self.config.get("default_executor", "auto")),
                "agy_quota_pct": int(self.config.get("agy_quota_pct", 100)),
                "agy_quota_threshold": int(self.config.get("agy_quota_threshold", 10)),
                "auto_model_routing": bool(self.config.get("auto_model_routing", True)),
                "allowed_workspaces": list(self.config.get("allowed_workspaces") or []),
                "opencode_fallback_models": list(self.config.get("opencode_fallback_models") or []),
                "opencode_auto_fallback_executor": bool(self.config.get("opencode_auto_fallback_executor", True)),
                "opencode_free_only": bool(self.config.get("opencode_free_only", True)),
                "agy_cli_path": str(self.config.get("agy_cli_path") or ""),
                "agy_quota_refresh_seconds": int(self.config.get("agy_quota_refresh_seconds", 300)),
                "agy_models_refresh_seconds": int(self.config.get("agy_models_refresh_seconds", 1800)),
                "agy_quota_stale_seconds": int(self.config.get("agy_quota_stale_seconds", 300)),
                "agy_quota_refresh_on_dispatch": bool(self.config.get("agy_quota_refresh_on_dispatch", True)),
                "agy_quota_dispatch_cooldown_seconds": int(self.config.get("agy_quota_dispatch_cooldown_seconds", 30)),
                "started_at": self.started_at,
                "uptime_seconds": max(0, int(time.monotonic() - self._started_monotonic)),
                "data_dir": str(DATA_DIR),
                "startup_enabled": is_startup_enabled(),
            },
            "endpoints": {
                "local_mcp_url": self.local_mcp_url,
                "gemini_url_with_token": urls["with_token"],
                "gemini_base_url": urls["base_url"],
                "bearer_token": urls["bearer_token"],
            },
            "tunnel": {
                "state": tunnel_snap["state"],
                "effective_state": tunnel_snap.get(
                    "effective_state",
                    compute_effective_tunnel_state(
                        str(tunnel_snap["state"]),
                        bool(tunnel_snap.get("dns_ready", False)),
                        str(tunnel_snap.get("dns_status", "idle")),
                    ),
                ),
                "provider": str(self.config.get("tunnel_provider", "auto")),
                "active_provider": tunnel_snap.get("active_provider", "cloudflare"),
                "provider_label": tunnel_snap.get(
                    "provider_label",
                    provider_display_label(str(tunnel_snap.get("active_provider", "cloudflare"))),
                ),
                "failover_active": bool(tunnel_snap.get("failover_active", False)),
                "ssh_available": bool(tunnel_snap.get("ssh_available", False)),
                "tailscale_available": bool(tunnel_snap.get("tailscale_available", False)),
                "action_url": str(tunnel_snap.get("action_url", "")),
                "needs_action": bool(tunnel_snap.get("needs_action", False)),
                "public_url": tunnel_snap["public_url"],
                "pending_url": tunnel_snap.get("pending_url", ""),
                "error": tunnel_snap["error"],
                "error_category": tunnel_snap.get("error_category", ""),
                "protocol": tunnel_snap.get("protocol", "http2"),
                "edge_ip_version": tunnel_snap.get("edge_ip_version", "4"),
                "dns_ready": bool(tunnel_snap.get("dns_ready", False)),
                "dns_status": tunnel_snap.get("dns_status", "idle"),
                "dns_error": tunnel_snap.get("dns_error", ""),
                "dns_checked_at": tunnel_snap.get("dns_checked_at", ""),
                "retry_count": int(tunnel_snap.get("retry_count", 0)),
                "max_retries": int(tunnel_snap.get("max_retries", 0)),
                "next_retry_seconds": int(tunnel_snap.get("next_retry_seconds", 0)),
                "metrics_url": tunnel_snap.get("metrics_url", ""),
                "ready_connections": int(tunnel_snap.get("ready_connections", 0)),
                "diagnostics": tunnel_snap.get("diagnostics") or {},
                "binary_found": tunnel_snap["binary_found"],
                "binary_path": tunnel_snap["binary_path"],
                "binary_source": tunnel_snap.get("binary_source", "missing"),
                "named_mode": bool(
                    self.config.get("named_tunnel_token") and self.config.get("named_tunnel_hostname")
                ),
                "named_tunnel_hostname": self.config.get("named_tunnel_hostname", ""),
                "has_named_token": bool(self.config.get("named_tunnel_token", "")),
            },
            "antigravity": inspect_antigravity_config(self.local_mcp_url),
            "agy_bridge": self.agy_bridge.status(),
            "agy_capabilities": agy_cap_view,
            "quota_guard_last": guard,
            "gemini_quota": self.gemini_quota.get_view(agy_gemini_snapshot=agy_cap_view),
            "update_status": self.update_checker.get_cached_view(),
            "dependencies": self._deps_cache if self._deps_cache is not None else self.get_deps_status(),
            "swarms": self.swarm_orchestrator.list_swarms(limit=10),
            "skills_summary": {
                "total_skills": int(skill_cat.get("total_skills") or 0),
                "total_clusters": int(skill_cat.get("total_clusters") or 0),
                "providers_count": len(skill_cat.get("providers") or []),
            },
            "opencode": self.opencode_manager.status(),
            "projects_summary": store.list_projects(),
            "boards_summary": store.get_boards_summary(),
            "default_board_id": store.get_default_board_id(),
            "tasks": get_task_counts(),
            "probe_last": self.probe_last,
            "logs": tunnel_snap["logs"][-60:],
            "comm_logs": store.list_comm_logs(limit=80),
        }


MCP_CORS_ALLOW_METHODS = "GET, POST, DELETE, OPTIONS"
MCP_CORS_ALLOW_HEADERS = (
    "Authorization, Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID"
)
MCP_CORS_EXPOSE_HEADERS = "Mcp-Session-Id, Mcp-Protocol-Version"


_PROXY_FORWARD_HEADERS: tuple[str, ...] = (
    "cf-connecting-ip",
    "cf-ray",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "forwarded",
    "via",
    "true-client-ip",
    "x-pinggy-client-ip",
    "x-original-host",
)


def _extract_host_header_hostname(raw_host: str) -> str:
    host = str(raw_host or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host
    return host.split(":", 1)[0]


def _is_direct_localhost(request: Request | WebSocket) -> bool:
    # Layer 1 (unforgeable): traffic from the dedicated tunnel-only listener is ALWAYS untrusted.
    if request.scope.get("relay_untrusted_tunnel"):
        return False
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1"):
        return False
    if any(hdr in request.headers for hdr in _PROXY_FORWARD_HEADERS):
        return False
    # Layer 2 (defense in depth): require loopback Host header (blocks proxy pass-through & DNS rebinding).
    host_name = _extract_host_header_hostname(request.headers.get("host", ""))
    if host_name and host_name not in ("127.0.0.1", "localhost", "::1"):
        return False
    return True


class UntrustedTunnelGatewayASGI:
    """Dedicated ASGI wrapper for the isolated tunnel-ingress loopback port.

    Marks every HTTP/WebSocket scope as untrusted remote traffic at the socket layer,
    making it impossible for any tunnel provider (Cloudflare, Pinggy, localhost.run, etc.)
    to bypass localhost checks or reach dashboard/API/WS routes even if proxy headers are omitted.
    """

    def __init__(self, inner_app: Any) -> None:
        self._inner = inner_app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") in ("http", "websocket"):
            tagged = dict(scope)
            tagged["relay_untrusted_tunnel"] = True
            await self._inner(tagged, receive, send)
            return
        await self._inner(scope, receive, send)


def _mcp_cors_headers(request: Request, is_preflight: bool = False) -> dict[str, str]:
    origin = request.headers.get("origin", "").strip()
    headers: dict[str, str] = {
        "Access-Control-Allow-Origin": origin if origin else "*",
        "Access-Control-Expose-Headers": MCP_CORS_EXPOSE_HEADERS,
    }
    if origin:
        headers["Vary"] = "Origin"
    if is_preflight:
        req_headers = request.headers.get("access-control-request-headers", "").strip()
        headers["Access-Control-Allow-Methods"] = MCP_CORS_ALLOW_METHODS
        headers["Access-Control-Allow-Headers"] = (
            f"{MCP_CORS_ALLOW_HEADERS}, {req_headers}" if req_headers else MCP_CORS_ALLOW_HEADERS
        )
        headers["Access-Control-Max-Age"] = "600"
    return headers


def _apply_cors_headers(response: Response, cors_headers: dict[str, str]) -> Response:
    for key, value in cors_headers.items():
        if key.lower() == "vary":
            existing = response.headers.get("vary", "")
            parts = [p.strip() for p in existing.split(",") if p.strip()]
            if value not in parts:
                parts.append(value)
            response.headers["Vary"] = ", ".join(parts)
        else:
            response.headers[key] = value
    return response


PUBLIC_ICON_PATHS = {
    "/favicon.ico",
    "/icon.png",
    "/apple-touch-icon.png",
    "/assets/relay-icon.svg",
    "/assets/relay-icon.png",
    "/assets/relay.svg",
    "/assets/relay-256.png",
}


def _is_localhost_origin(origin: str) -> bool:
    raw = str(origin or "").strip()
    if not raw:
        return True
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1")


def _apply_security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


class RelaySecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, runtime: HubRuntime) -> None:
        super().__init__(app)
        self.runtime = runtime

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        is_mcp_path = path == "/mcp" or path.startswith("/mcp/")
        is_local = _is_direct_localhost(request)
        origin = request.headers.get("origin", "").strip()

        # Public read-only brand icons so Gemini/browsers can display the Relay connector logo.
        if not is_mcp_path and path in PUBLIC_ICON_PATHS and request.method.upper() in ("GET", "HEAD"):
            response = await call_next(request)
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Cache-Control"] = "no-cache"
            return _apply_security_headers(response)

        # Dashboard UI, static assets, and /api/* are strictly localhost-only.
        if not is_mcp_path:
            if not is_local:
                # Return 404 (not 403) on OAuth/resource discovery probes so MCP clients
                # do not misclassify token-authenticated servers as broken OAuth servers.
                if path.startswith("/.well-known/"):
                    return _apply_security_headers(
                        JSONResponse({"error": "Not Found"}, status_code=404)
                    )
                return _apply_security_headers(
                    JSONResponse(_error_body("forbidden", "Local dashboard only"), status_code=403)
                )
            if origin and not _is_localhost_origin(origin):
                return _apply_security_headers(
                    JSONResponse(
                        _error_body("forbidden", "Cross-origin browser request blocked on local API."),
                        status_code=403,
                    )
                )
            response = await call_next(request)
            return _apply_security_headers(response)

        # Handle CORS preflight cleanly for remote/browser MCP clients without executing MCP tools.
        if request.method.upper() == "OPTIONS":
            if is_local and origin and not _is_localhost_origin(origin):
                return _apply_security_headers(
                    JSONResponse(
                        _error_body("forbidden", "Cross-origin browser preflight blocked on loopback /mcp."),
                        status_code=403,
                    )
                )
            return _apply_security_headers(
                Response(status_code=204, headers=_mcp_cors_headers(request, is_preflight=True))
            )

        # /mcp allows direct localhost (Antigravity Desktop / OpenCode) but blocks foreign browser Origin (D-SEC / F-01).
        if is_local:
            if origin and not _is_localhost_origin(origin):
                return _apply_security_headers(
                    JSONResponse(
                        _error_body("forbidden", "Cross-origin browser access to local /mcp is forbidden."),
                        status_code=403,
                    )
                )
            response = await call_next(request)
            if origin:
                _apply_cors_headers(response, _mcp_cors_headers(request))
            return _apply_security_headers(response)

        token = self.runtime.auth_token
        auth_header = request.headers.get("authorization", "").strip()
        bearer_ok = False
        if token and auth_header.lower().startswith("bearer "):
            provided_bearer = auth_header[7:].strip()
            bearer_ok = bool(provided_bearer) and secrets.compare_digest(provided_bearer, token)
        provided_query = request.query_params.get("token", "").strip()
        query_ok = bool(token) and bool(provided_query) and secrets.compare_digest(provided_query, token)
        path_token_ok = False
        if path.startswith("/mcp/"):
            seg = path[5:].strip("/")
            if token and seg and "/" not in seg and secrets.compare_digest(seg, token):
                path_token_ok = True

        if not (bearer_ok or query_ok or path_token_ok):
            _log_comm(
                "gemini",
                "mcp_auth_rejected",
                status="rejected",
                detail=(
                    f"{request.method} path_prefix=/mcp "
                    f"has_bearer={bool(auth_header)} has_query={bool(provided_query)} has_path_token={path.startswith('/mcp/')}"
                ),
            )
            err_headers = _mcp_cors_headers(request) if origin else None
            return _apply_security_headers(
                JSONResponse({"error": "Unauthorized"}, status_code=401, headers=err_headers)
            )

        if path_token_ok:
            request.scope["path"] = "/mcp"
            request.scope["raw_path"] = b"/mcp"

        response = await call_next(request)
        return _apply_security_headers(_apply_cors_headers(response, _mcp_cors_headers(request)))


async def _probe_mcp_endpoint(
    url: str,
    bearer: str | None = None,
    tunnel_dns_status: str = "",
) -> dict:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if bearer:
        raw_token = bearer.strip()
        if raw_token.lower().startswith("bearer "):
            raw_token = raw_token[7:].strip()
        if raw_token:
            headers["Authorization"] = f"Bearer {raw_token}"
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

    for attempt in range(2):
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 530 and attempt == 0:
                await asyncio.sleep(2.0)
                continue
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "status": resp.status_code,
                    "latency_ms": elapsed_ms,
                    "error": f"HTTP {resp.status_code}",
                }
            try:
                body = resp.json()
            except Exception:
                return {
                    "ok": False,
                    "status": resp.status_code,
                    "latency_ms": elapsed_ms,
                    "error": "Respons server bukan JSON MCP yang valid.",
                }
            if isinstance(body, dict) and body.get("error"):
                err_obj = body["error"]
                err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
                return {
                    "ok": False,
                    "status": resp.status_code,
                    "latency_ms": elapsed_ms,
                    "error": err_msg,
                }
            tools = body.get("result", {}).get("tools", []) if isinstance(body, dict) else []
            return {
                "ok": True,
                "status": 200,
                "latency_ms": elapsed_ms,
                "tool_count": len(tools),
                "auth_mode": "bearer" if bearer else ("query" if "token=" in url else "local"),
            }
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            msg = str(exc)
            is_dns_err = "getaddrinfo failed" in msg.lower() or "getaddrinfo" in msg.lower()
            if is_dns_err and attempt == 0:
                await asyncio.sleep(2.0)
                continue
            if is_dns_err:
                host = urlparse(url).hostname or ""
                if tunnel_dns_status == "nxdomain":
                    return {
                        "ok": False,
                        "status": 0,
                        "latency_ms": elapsed_ms,
                        "error_code": "dns_nxdomain",
                        "error": "Antrean DNS Cloudflare belum terbit (NXDOMAIN).",
                    }
                # Check Google DoH first (matches Gemini's resolver and catches local cache lag cleanly).
                g_ok, _g_detail = await asyncio.to_thread(_check_google_doh, host) if host else (None, "")
                if g_ok is True:
                    return {
                        "ok": False,
                        "status": 0,
                        "latency_ms": elapsed_ms,
                        "error_code": "dns_local_cache",
                        "error": "DNS global aktif (Gemini bisa akses); cache lokal menyegarkan.",
                    }
                doh_ok, _doh_detail = await asyncio.to_thread(_check_authoritative_doh, host) if host else (None, "")
                if doh_ok is True:
                    return {
                        "ok": False,
                        "status": 0,
                        "latency_ms": elapsed_ms,
                        "error_code": "dns_local_cache",
                        "error": "DNS global aktif (Gemini bisa akses); cache lokal menyegarkan.",
                    }
                if g_ok is False or doh_ok is False:
                    return {
                        "ok": False,
                        "status": 0,
                        "latency_ms": elapsed_ms,
                        "error_code": "dns_nxdomain",
                        "error": "Antrean DNS Cloudflare belum terbit (NXDOMAIN).",
                    }
                return {
                    "ok": False,
                    "status": 0,
                    "latency_ms": elapsed_ms,
                    "error_code": "dns_propagating",
                    "error": "DNS tunnel masih propagasi.",
                }
            return {"ok": False, "status": 0, "latency_ms": elapsed_ms, "error": msg}

    return {"ok": False, "status": 0, "latency_ms": 0, "error": "Probe gagal."}


def build_app(runtime: HubRuntime) -> object:
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def index(_: Request):
        return FileResponse(UI_DIR / "index.html")

    async def favicon(_: Request):
        navy_ico = ASSETS_DIR / "relay-navy.ico"
        ico = navy_ico if navy_ico.is_file() else (ASSETS_DIR / "relay.ico")
        if ico.is_file():
            return FileResponse(ico, media_type="image/x-icon")
        return HTMLResponse("", status_code=404)

    async def public_icon_png(_: Request):
        for candidate in (ASSETS_DIR / "relay-icon.png", ASSETS_DIR / "relay-256.png"):
            if candidate.is_file():
                return FileResponse(candidate, media_type="image/png")
        return HTMLResponse("", status_code=404)

    async def api_state(_: Request):
        return JSONResponse(runtime.state_payload())

    async def api_tunnel_restart(_: Request):
        runtime.start_tunnel()
        return JSONResponse({"ok": True, "state": runtime.state_payload()})

    async def api_tunnel_stop(_: Request):
        runtime.probe_last = None
        runtime.tunnel.stop()
        return JSONResponse({"ok": True, "state": runtime.state_payload()})

    async def api_tunnel_diagnose(_: Request):
        diag = await asyncio.to_thread(runtime.tunnel.diagnose, runtime.tunnel_port)
        return JSONResponse(diag)

    async def api_tunnel_open_action(_: Request):
        url = str(runtime.tunnel.snapshot().get("action_url") or "").strip()
        if not url:
            return JSONResponse(
                _error_body("unprocessable_entity", "Tidak ada tautan aktivasi Tailscale yang aktif."),
                status_code=422,
            )
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        allowed_prefixes = ("https://login.tailscale.com/", "https://tailscale.com/")
        if parsed.scheme != "https" or host not in ("login.tailscale.com", "tailscale.com") or not url.startswith(allowed_prefixes):
            return JSONResponse(
                _error_body("unprocessable_entity", "URL aktivasi tidak diizinkan (hanya domain resmi tailscale.com)."),
                status_code=422,
            )
        opened = await asyncio.to_thread(webbrowser.open, url)
        return JSONResponse({"ok": bool(opened), "url": url})

    async def api_opencode_sessions(request: Request):
        raw_limit = request.query_params.get("limit", "30").strip()
        try:
            limit = max(1, min(100, int(raw_limit)))
        except ValueError:
            return JSONResponse(_error_body("unprocessable_entity", "limit harus integer (1..100)."), status_code=422)
        sessions = await asyncio.to_thread(runtime.opencode_manager.list_sessions, limit)
        cooldowns = runtime.opencode_manager.get_model_cooldowns()
        return JSONResponse({
            "ok": True,
            "sessions": sessions,
            "active_count": sum(1 for s in sessions if s.get("status") == "running"),
            "rate_limited_count": sum(1 for s in sessions if s.get("rate_limited")),
            "cooldowns": cooldowns,
        })

    async def api_opencode_session_log(request: Request):
        task_id = int(request.path_params["task_id"])
        raw_tail = request.query_params.get("tail", "120").strip()
        try:
            tail = max(1, min(500, int(raw_tail)))
        except ValueError:
            return JSONResponse(_error_body("unprocessable_entity", "tail harus integer (1..500)."), status_code=422)
        res = await asyncio.to_thread(runtime.opencode_manager.read_session_log, task_id, tail)
        if not res.get("ok"):
            return JSONResponse(res, status_code=404)
        return JSONResponse(res)

    async def api_opencode_session_stop(request: Request):
        task_id = int(request.path_params["task_id"])
        res = await asyncio.to_thread(runtime.opencode_manager.stop_session, task_id)
        if res.get("stopped"):
            store = _get_store()
            fresh = store.get_task(task_id)
            if fresh and not runtime.opencode_manager.is_running(task_id):
                store.update_meta(task_id, agy_run_state="")
            _log_comm("opencode", "stop_session", status="ok", detail=f"stopped pid={res.get('pid')}", task_id=task_id)
            _publish_board_event("opencode_session_stopped", task_id=task_id, board_id=(fresh or {}).get("board_id"))
        status_code = 200 if res.get("ok") else 404
        return JSONResponse(res, status_code=status_code)

    async def api_opencode_models(request: Request):
        force = request.query_params.get("refresh", "").strip().lower() in ("1", "true", "yes")
        free_only_param = request.query_params.get("free_only", "").strip().lower() in ("1", "true", "yes")
        res = await asyncio.to_thread(runtime.opencode_manager.list_models, force)
        models_out = list(res.get("models") or [])
        if free_only_param:
            models_out = [m for m in models_out if m.get("is_free")]
        return JSONResponse({
            **res,
            "models": models_out,
            "free_only_filter": free_only_param,
            "free_only": bool(runtime.config.get("opencode_free_only", True)),
            "fallback_models": list(runtime.config.get("opencode_fallback_models") or []),
            "auto_fallback_executor": bool(runtime.config.get("opencode_auto_fallback_executor", True)),
        })

    async def api_gemini_quota(_: Request):
        agy_snap = runtime.agy_capabilities.snapshot_view()
        view = runtime.gemini_quota.get_view(agy_gemini_snapshot=agy_snap)
        return JSONResponse({"ok": True, **view})

    async def api_gemini_quota_update(request: Request):
        body = await _safe_json(request)
        agy_snap = runtime.agy_capabilities.snapshot_view()
        action = str(body.get("action") or "").strip().lower()
        scope = str(body.get("scope") or "current").strip().lower()
        try:
            if action == "mark_reset":
                view = runtime.gemini_quota.mark_reset(
                    scope=scope or "current",
                    used_pct=body.get("used_pct", 0.0),
                    remaining_pct=body.get("remaining_pct"),
                    note=str(body.get("note") or ""),
                    next_reset_at=body.get("next_reset_at"),
                    agy_gemini_snapshot=agy_snap,
                )
            elif action == "record_429":
                view = runtime.gemini_quota.record_rate_limit(
                    retry_after_seconds=body.get("retry_after_seconds", 0),
                    note=str(body.get("note") or ""),
                    scope=scope or "current",
                    agy_gemini_snapshot=agy_snap,
                )
            elif action:
                return JSONResponse(
                    _error_body("unprocessable_entity", f"Unknown action '{action}'. Use mark_reset or record_429."),
                    status_code=422,
                )
            else:
                view = runtime.gemini_quota.update(body, agy_gemini_snapshot=agy_snap)
        except ValueError as exc:
            return JSONResponse(_error_body("unprocessable_entity", str(exc)), status_code=422)
        _publish_board_event("gemini_quota_updated", meta={"source": view.get("source")})
        return JSONResponse({"ok": True, **view})

    async def api_update_check(request: Request):
        force = request.query_params.get("refresh", "").strip().lower() in ("1", "true", "yes")
        trigger = request.query_params.get("trigger", "").strip().lower()
        if force:
            res = await asyncio.to_thread(runtime.update_checker.check, True)
        elif trigger == "online":
            res = await asyncio.to_thread(runtime.update_checker.check_if_needed, "reconnect")
        else:
            res = await asyncio.to_thread(runtime.update_checker.check, False)
        if res.get("source") == "github" or trigger == "online":
            runtime.event_bus.broadcast_raw({"type": "update_status", "update_status": res})
        return JSONResponse(res)

    async def api_deps_status(request: Request):
        force = request.query_params.get("refresh", "").strip().lower() in ("1", "true", "yes")
        status = await asyncio.to_thread(runtime.get_deps_status, force)
        return JSONResponse({"ok": True, **status})

    async def api_deps_install_cloudflared(_: Request):
        res = await asyncio.to_thread(runtime.deps.install_cloudflared)
        if res.get("ok"):
            runtime.tunnel.refresh_binary()
            _log_comm("deps", "install_cloudflared", status="ok", detail=f"version={res.get('version', '')} source={res.get('source', '')}")
        else:
            _log_comm("deps", "install_cloudflared", status="error", detail=str(res.get("error", ""))[:200])
        deps_status = await asyncio.to_thread(runtime.get_deps_status, True)
        code = 200 if res.get("ok") else 502
        return JSONResponse({**res, "dependencies": deps_status}, status_code=code)

    async def api_deps_configure_opencode(_: Request):
        res = await asyncio.to_thread(runtime.deps.configure_opencode_mcp, runtime.local_mcp_url)
        if res.get("ok"):
            _log_comm("deps", "configure_opencode_mcp", status="ok", detail=f"path={res.get('path', '')} changed={res.get('changed')}")
        else:
            _log_comm("deps", "configure_opencode_mcp", status="error", detail=str(res.get("error", ""))[:200])
        deps_status = await asyncio.to_thread(runtime.get_deps_status, True)
        code = 200 if res.get("ok") else 500
        return JSONResponse({**res, "dependencies": deps_status}, status_code=code)

    async def api_swarm_runs(request: Request):
        raw_limit = request.query_params.get("limit", "20").strip()
        try:
            limit = max(1, min(50, int(raw_limit)))
        except ValueError:
            return JSONResponse(_error_body("unprocessable_entity", "limit harus integer (1..50)."), status_code=422)
        return JSONResponse({"ok": True, "swarms": runtime.swarm_orchestrator.list_swarms(limit=limit)})

    async def api_swarm_get(request: Request):
        swarm_id = str(request.path_params["swarm_id"]).strip()
        res = runtime.swarm_orchestrator.get_swarm(swarm_id)
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def api_swarm_spawn(request: Request):
        body = await _safe_json(request)
        goal = str(body.get("goal") or "").strip()
        workers = body.get("workers")
        if not goal or not isinstance(workers, list) or not workers:
            return JSONResponse(_error_body("unprocessable_entity", "goal dan workers (list 1..8) wajib diisi."), status_code=422)
        try:
            board_id = int(body.get("board_id", 1))
            max_parallel = int(body.get("max_parallel", 2))
        except (TypeError, ValueError):
            return JSONResponse(_error_body("unprocessable_entity", "board_id dan max_parallel harus integer."), status_code=422)
        res = await asyncio.to_thread(
            runtime.swarm_orchestrator.plan_and_spawn,
            board_id,
            goal,
            workers,
            workspace_path=str(body.get("workspace_path") or ""),
            max_parallel=max_parallel,
            default_executor=str(body.get("default_executor") or "auto"),
            require_review_gate=bool(body.get("require_review_gate", True)),
            created_by=str(body.get("created_by") or "ui"),
            free_only=bool(body.get("free_only", runtime.config.get("opencode_free_only", True))),
        )
        if not res.get("ok"):
            return JSONResponse(res, status_code=422)
        return JSONResponse(res, status_code=201)

    async def api_swarm_stop(request: Request):
        swarm_id = str(request.path_params["swarm_id"]).strip()
        res = await asyncio.to_thread(runtime.swarm_orchestrator.stop_swarm, swarm_id)
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def api_swarm_review(request: Request):
        body = await _safe_json(request)
        swarm_id = str(body.get("swarm_id") or "").strip()
        if not swarm_id or "task_id" not in body:
            return JSONResponse(_error_body("unprocessable_entity", "swarm_id dan task_id wajib diisi."), status_code=422)
        try:
            task_id = int(body["task_id"])
        except (TypeError, ValueError):
            return JSONResponse(_error_body("unprocessable_entity", "task_id harus integer."), status_code=422)
        res = await asyncio.to_thread(
            runtime.swarm_orchestrator.review_worker,
            swarm_id,
            task_id,
            str(body.get("verdict") or "approved"),
            str(body.get("feedback") or ""),
            auto_respawn=bool(body.get("auto_respawn", True)),
            reviewer=str(body.get("reviewer") or "ui"),
        )
        if not res.get("ok"):
            code = 404 if "not_found" in str(res.get("error") or "") else 422
            return JSONResponse(res, status_code=code)
        return JSONResponse(res)

    async def api_token_regenerate(_: Request):
        runtime.config["auth_token"] = secrets.token_urlsafe(24)
        save_config(runtime.config)
        return JSONResponse({"ok": True, "state": runtime.state_payload()})

    async def api_antigravity_install(_: Request):
        res = install_antigravity_config(runtime.local_mcp_url)
        return JSONResponse({**res, "state": runtime.state_payload()})

    async def api_antigravity_uninstall(_: Request):
        res = uninstall_antigravity_config(runtime.local_mcp_url)
        return JSONResponse({**res, "state": runtime.state_payload()})

    async def api_probe(request: Request):
        local_res = await _probe_mcp_endpoint(runtime.local_mcp_url)
        urls = runtime.get_gemini_urls()
        t_snap = runtime.tunnel.snapshot()
        t_dns_status = str(t_snap.get("dns_status", ""))
        auth_mode = request.query_params.get("auth_mode", "query").strip().lower()
        if urls["with_token"]:
            if auth_mode == "bearer":
                remote_res = await _probe_mcp_endpoint(
                    urls["base_url"],
                    bearer=urls["bearer_token"],
                    tunnel_dns_status=t_dns_status,
                )
            elif auth_mode == "both":
                query_res = await _probe_mcp_endpoint(urls["with_token"], tunnel_dns_status=t_dns_status)
                bearer_res = await _probe_mcp_endpoint(
                    urls["base_url"],
                    bearer=urls["bearer_token"],
                    tunnel_dns_status=t_dns_status,
                )
                remote_res = {
                    **query_res,
                    "ok": bool(query_res.get("ok") and bearer_res.get("ok")),
                    "bearer": bearer_res,
                }
                if not query_res.get("ok"):
                    remote_res["error"] = query_res.get("error", "Query token probe gagal.")
                elif not bearer_res.get("ok"):
                    remote_res["error"] = f"Bearer probe gagal: {bearer_res.get('error', '')}".strip()
            else:
                remote_res = await _probe_mcp_endpoint(urls["with_token"], tunnel_dns_status=t_dns_status)
                if remote_res.get("ok") and urls["base_url"] and urls["bearer_token"]:
                    bearer_res = await _probe_mcp_endpoint(
                        urls["base_url"],
                        bearer=urls["bearer_token"],
                        tunnel_dns_status=t_dns_status,
                    )
                    remote_res["bearer_ok"] = bool(bearer_res.get("ok"))
        else:
            remote_res = {"ok": False, "status": 0, "latency_ms": 0, "error": "Tunnel belum terhubung."}
        result = {
            "local": local_res,
            "remote": remote_res,
            "tested_at": _now(),
        }
        runtime.probe_last = result
        return JSONResponse(result)

    async def api_window_show(_: Request):
        if runtime.on_show_window is not None:
            try:
                await asyncio.to_thread(runtime.on_show_window)
            except Exception:
                pass
        return JSONResponse({"ok": True})

    async def _safe_json(request: Request) -> dict:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}

    async def api_projects(_: Request):
        return JSONResponse({"projects": _get_store().list_projects()})

    async def api_create_project(request: Request):
        body = await _safe_json(request)
        try:
            res = _get_store().create_project(
                name=body.get("name", ""),
                description=body.get("description", ""),
            )
        except ValueError as exc:
            return JSONResponse(_error_body("unprocessable_entity", str(exc)), status_code=422)
        _publish_board_event("sidebar_updated", meta={"entity": "project", "action": "create"})
        return JSONResponse(res, status_code=201)

    async def api_update_project(request: Request):
        project_id = int(request.path_params["project_id"])
        body = await _safe_json(request)
        try:
            proj = _get_store().update_project(
                project_id,
                name=body["name"] if "name" in body else None,
                description=body["description"] if "description" in body else None,
            )
        except ValueError as exc:
            return JSONResponse(_error_body("unprocessable_entity", str(exc)), status_code=422)
        if not proj:
            return JSONResponse(_error_body("not_found", f"Project #{project_id} not found."), status_code=404)
        _publish_board_event("sidebar_updated", meta={"entity": "project", "action": "update"})
        return JSONResponse({"ok": True, "project": proj})

    async def api_delete_project(request: Request):
        project_id = int(request.path_params["project_id"])
        force = request.query_params.get("force", "").strip().lower() in ("1", "true", "yes")
        try:
            res = _get_store().delete_project(project_id, force=force)
        except ValueError as exc:
            return JSONResponse(_error_body("conflict", str(exc)), status_code=409)
        if not res.get("ok"):
            return JSONResponse(_error_body("not_found", str(res.get("error") or f"Project #{project_id} not found.")), status_code=404)
        _publish_board_event("sidebar_updated", meta={"entity": "project", "action": "delete"})
        return Response(status_code=204)

    async def api_boards(request: Request):
        pid_raw = request.query_params.get("project_id")
        pid_filter: int | str | None = None
        if pid_raw is not None and pid_raw.strip() != "":
            clean = pid_raw.strip().lower()
            if clean == "none":
                pid_filter = "none"
            elif clean.isdigit() and int(clean) > 0:
                pid_filter = int(clean)
            else:
                return JSONResponse(
                    _error_body("unprocessable_entity", f"project_id tidak valid: '{pid_raw}'."),
                    status_code=422,
                )
        store = _get_store()
        return JSONResponse({
            "boards": store.list_boards(include_archived=True, project_id=pid_filter),
            "default_board_id": store.get_default_board_id(),
        })

    async def api_roles(_: Request):
        return JSONResponse({"roles": list_roles(include_dynamic=True)})

    async def api_skills(request: Request):
        q = request.query_params.get("q", "").strip()
        cluster = request.query_params.get("cluster", "").strip()
        provider = request.query_params.get("provider", "").strip()
        summary = await asyncio.to_thread(
            get_skill_catalog_service().public_summary,
            query=q,
            cluster=cluster,
            provider=provider,
        )
        return JSONResponse({**summary, "roles": list_roles(include_dynamic=True)})

    async def api_skills_refresh(_: Request):
        summary = await asyncio.to_thread(
            get_skill_catalog_service().public_summary,
            force_refresh=True,
        )
        return JSONResponse({"ok": True, **summary, "roles": list_roles(include_dynamic=True)})

    async def api_gem_prompt(_: Request):
        return JSONResponse({"prompt": build_gem_orchestrator_prompt()})

    async def api_create_board(request: Request):
        body = await _safe_json(request)
        proj_id = body.get("project_id")
        if proj_id in ("", None):
            proj_id_val = None
        else:
            try:
                proj_id_val = int(proj_id)
            except (TypeError, ValueError):
                return JSONResponse(_error_body("unprocessable_entity", "project_id harus berupa integer."), status_code=422)
        try:
            board = _get_store().create_board(
                name=str(body.get("name", "")),
                goal=str(body.get("goal", "")),
                workspace_path=str(body.get("workspace_path", "")),
                wip_in_progress=int(body.get("wip_in_progress", 3)),
                wip_review=int(body.get("wip_review", 3)),
                default_executor=str(body.get("default_executor", "auto")),
                project_id=proj_id_val,
                phase_label=str(body.get("phase_label", "")),
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        _publish_board_event("board_created", board_id=board["id"])
        return JSONResponse({"ok": True, "board": board}, status_code=201)

    async def api_get_board(request: Request):
        board_id = int(request.path_params["board_id"])
        board = _get_store().get_board(board_id, include_tasks=True)
        if not board:
            return JSONResponse({"ok": False, "error": f"Board #{board_id} not found."}, status_code=404)
        return JSONResponse({"ok": True, "board": board})

    async def api_update_board(request: Request):
        board_id = int(request.path_params["board_id"])
        body = await _safe_json(request)
        kwargs: dict[str, Any] = dict(
            name=body["name"] if "name" in body else None,
            goal=body["goal"] if "goal" in body else None,
            workspace_path=body["workspace_path"] if "workspace_path" in body else None,
            wip_in_progress=body["wip_in_progress"] if "wip_in_progress" in body else None,
            wip_review=body["wip_review"] if "wip_review" in body else None,
            pinned=bool(body["pinned"]) if "pinned" in body else None,
            archived=bool(body["archived"]) if "archived" in body else None,
            default_executor=body["default_executor"] if "default_executor" in body else None,
            agy_project_id=body["agy_project_id"] if "agy_project_id" in body else None,
            phase_label=body["phase_label"] if "phase_label" in body else None,
        )
        if "project_id" in body:
            raw_pid = body["project_id"]
            if raw_pid in (None, "", "none", 0, "0"):
                kwargs["project_id"] = None
            else:
                try:
                    kwargs["project_id"] = int(raw_pid)
                except (TypeError, ValueError):
                    return JSONResponse(
                        _error_body("unprocessable_entity", "project_id harus berupa integer atau null."),
                        status_code=422,
                    )
        res = _get_store().update_board(board_id, **kwargs)
        if res.get("ok"):
            _publish_board_event("board_updated", board_id=board_id)
            if "name" in body or "agy_project_id" in body:
                asyncio.create_task(asyncio.to_thread(_regroup_board, board_id))
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def api_delete_board(request: Request):
        board_id = int(request.path_params["board_id"])
        force = request.query_params.get("force", "").strip().lower() in ("1", "true", "yes")
        res = _get_store().delete_board(board_id, force=force)
        if res.get("ok"):
            _publish_board_event("board_deleted", board_id=board_id)
        status_code = 200 if res.get("ok") else (404 if "not found" in str(res.get("error", "")).lower() else 409)
        return JSONResponse(res, status_code=status_code)

    async def api_regroup_board(request: Request):
        board_id = int(request.path_params["board_id"])
        res = await asyncio.to_thread(_regroup_board, board_id)
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)

    async def api_export_obsidian(request: Request):
        board_id = int(request.path_params["board_id"])
        body = await _safe_json(request)
        vault_dir = str(body.get("vault_dir", "")).strip() or None
        res = _get_store().export_to_obsidian(board_id, export_dir=vault_dir)
        status_code = 200 if res.get("ok") else 404
        return JSONResponse(res, status_code=status_code)

    async def api_tasks(request: Request):
        status = request.query_params.get("status", "all")
        board_id_raw = request.query_params.get("board_id")
        board_id = int(board_id_raw) if board_id_raw and board_id_raw.isdigit() else None
        project_id_raw = request.query_params.get("project_id")
        project_id: int | None = None
        if project_id_raw is not None and project_id_raw.strip() != "":
            clean_pid = project_id_raw.strip().lower()
            if clean_pid == "none" or not clean_pid.isdigit() or int(clean_pid) <= 0:
                return JSONResponse(
                    _error_body("unprocessable_entity", f"project_id tidak valid untuk tasks: '{project_id_raw}'."),
                    status_code=422,
                )
            project_id = int(clean_pid)
            if _get_store().get_project(project_id) is None:
                return JSONResponse(
                    _error_body("not_found", f"Project #{project_id} not found."),
                    status_code=404,
                )
        feature_tag = request.query_params.get("feature_tag", "")
        priority = request.query_params.get("priority", "")
        sort = request.query_params.get("sort", "updated").strip().lower()
        limit_raw = request.query_params.get("limit", "100")
        limit = max(1, min(200, int(limit_raw) if str(limit_raw).isdigit() else 100))
        store = _get_store()
        total_count = store.count_tasks(
            status=status,
            board_id=board_id,
            project_id=project_id,
            feature_tag=feature_tag,
            priority=priority,
        )
        tasks = store.list_tasks(
            status=status,
            board_id=board_id,
            project_id=project_id,
            feature_tag=feature_tag,
            priority=priority,
            limit=limit,
            include_messages=True,
            sort=sort,
        )
        return JSONResponse({
            "tasks": tasks,
            "count": len(tasks),
            "total_count": total_count,
            "truncated": len(tasks) < total_count,
        })

    async def api_create_task(request: Request):
        body = await _safe_json(request)
        req_model = str(body.get("model") or "").strip()
        req_thinking = str(body.get("thinking_level") or "").strip().lower()
        resolved_model_info: dict[str, Any] | None = None
        if (req_model and req_model.lower() not in ("auto", "default")) or req_thinking:
            m_check = runtime.agy_capabilities.resolve_model(req_model or "auto", req_thinking)
            if not m_check.get("ok"):
                return JSONResponse(
                    _error_body(
                        str(m_check.get("error") or "unprocessable_entity"),
                        str(m_check.get("message") or "Model/thinking_level tidak valid."),
                    ),
                    status_code=422,
                )
            resolved_model_info = m_check

        valid_refs, invalid_refs = _validate_references_batch(body.get("references"))
        if invalid_refs:
            return JSONResponse(
                _error_body(
                    "unprocessable_entity",
                    "Satu atau lebih referensi tidak valid.",
                    invalid_references=invalid_refs,
                ),
                status_code=422,
            )

        store = _get_store()
        try:
            task = store.create_task(
                title=str(body.get("title", "")),
                instructions=str(body.get("instructions", "")),
                workspace_path=str(body.get("workspace_path", "")),
                acceptance_criteria=str(body.get("acceptance_criteria", "")),
                priority=str(body.get("priority", "normal")),
                board_id=int(body.get("board_id", 1)),
                column=str(body.get("column", body.get("column_key", "planned"))),
                feature_tag=str(body.get("feature_tag", "")),
                story_points=int(body.get("story_points", 0) or 0),
                assigned_agent=normalize_role(str(body.get("assigned_agent", ""))),
                subtasks=body.get("subtasks"),
                depends_on=body.get("depends_on"),
                notes_md=str(body.get("notes_md", "")),
                executor=str(body.get("executor", "auto")),
            )
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        if resolved_model_info is not None:
            store.update_task_model_fields(
                task["id"],
                model_requested=req_model,
                model_resolved=str(resolved_model_info.get("model_resolved") or ""),
                thinking_level=str(resolved_model_info.get("thinking_level") or req_thinking),
                executor_actual="",
            )
        for ref in valid_refs:
            try:
                store.add_reference(
                    task["id"], ref["kind"], ref["name"], ref["location"], ref.get("description", "")
                )
            except ValueError:
                pass
        if resolved_model_info is not None or valid_refs:
            task = store.get_task(task["id"]) or task
        _publish_board_event("task_created", task_id=task["id"], board_id=task["board_id"])
        result: dict = {"ok": True, "task": task}
        if body.get("auto_dispatch"):
            dispatch_res = await asyncio.to_thread(
                _dispatch_task_internal,
                task["id"],
                req_model or "auto",
                str(body.get("workspace_path", "")),
                bool(body.get("use_swarm", False)),
                normalize_role(str(body.get("assigned_agent", ""))),
                "",
                0,
                str(body.get("executor", "")),
                req_thinking,
            )
            result["dispatch"] = dispatch_res
            if dispatch_res.get("ok") and dispatch_res.get("task"):
                result["task"] = dispatch_res["task"]
        return JSONResponse(result, status_code=201)

    async def api_get_task(request: Request):
        task_id = int(request.path_params["task_id"])
        task = _get_store().get_task(task_id)
        if not task:
            return JSONResponse({"ok": False, "error": f"Task #{task_id} not found."}, status_code=404)
        return JSONResponse({"ok": True, "task": task})

    async def api_patch_task(request: Request):
        task_id = int(request.path_params["task_id"])
        body = await _safe_json(request)
        store = _get_store()
        model_update: dict[str, str] | None = None
        if "model" in body or "model_requested" in body or "thinking_level" in body:
            cur_t = store.get_task(task_id)
            if not cur_t:
                return JSONResponse({"ok": False, "error": f"Task #{task_id} not found."}, status_code=404)
            req_m = str(body.get("model", body.get("model_requested", cur_t.get("model_requested") or "")) or "").strip()
            req_tl = str(body.get("thinking_level", cur_t.get("thinking_level") or "") or "").strip().lower()
            if (req_m and req_m.lower() not in ("auto", "default")) or req_tl:
                m_check = runtime.agy_capabilities.resolve_model(req_m or "auto", req_tl)
                if not m_check.get("ok"):
                    return JSONResponse(
                        _error_body(
                            str(m_check.get("error") or "unprocessable_entity"),
                            str(m_check.get("message") or "Model/thinking_level tidak valid."),
                        ),
                        status_code=422,
                    )
                model_update = {
                    "req": req_m,
                    "res": str(m_check.get("model_resolved") or ""),
                    "tl": str(m_check.get("thinking_level") or req_tl),
                }
            else:
                model_update = {"req": "", "res": "", "tl": ""}

        res = store.update_meta(
            task_id,
            feature_tag=body["feature_tag"] if "feature_tag" in body else None,
            story_points=body["story_points"] if "story_points" in body else None,
            assigned_agent=normalize_role(body["assigned_agent"]) if "assigned_agent" in body else None,
            priority=body["priority"] if "priority" in body else None,
            title=body["title"] if "title" in body else None,
            instructions=body["instructions"] if "instructions" in body else None,
            workspace_path=body["workspace_path"] if "workspace_path" in body else None,
            acceptance_criteria=body["acceptance_criteria"] if "acceptance_criteria" in body else None,
            board_id=body["board_id"] if "board_id" in body else None,
            notes_md=body["notes_md"] if "notes_md" in body else None,
            depends_on=body["depends_on"] if "depends_on" in body else None,
            deal_status=body["deal_status"] if "deal_status" in body else None,
            executor=body["executor"] if "executor" in body else None,
        )
        if res.get("ok") and model_update is not None:
            store.update_task_model_fields(
                task_id,
                model_requested=model_update["req"],
                model_resolved=model_update["res"],
                thinking_level=model_update["tl"],
                executor_actual=str((res.get("task") or {}).get("executor_actual") or ""),
            )
            res["task"] = store.get_task(task_id) or res.get("task")
        if res.get("ok"):
            t = res.get("task") or {}
            _publish_board_event("task_updated", task_id=task_id, board_id=t.get("board_id"))
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def api_list_references(request: Request):
        task_id = int(request.path_params["task_id"])
        store = _get_store()
        if not store.get_task(task_id):
            return JSONResponse(_error_body("not_found", f"Task #{task_id} not found."), status_code=404)
        return JSONResponse({"references": store.list_references(task_id)})

    async def api_add_reference(request: Request):
        task_id = int(request.path_params["task_id"])
        store = _get_store()
        task = store.get_task(task_id)
        if not task:
            return JSONResponse(_error_body("not_found", f"Task #{task_id} not found."), status_code=404)
        body = await _safe_json(request)
        ok, check = _validate_ref_or_artifact(body, verify_image_file=True)
        if not ok or not isinstance(check, dict):
            return JSONResponse(
                _error_body(
                    "unprocessable_entity",
                    str(check),
                    invalid_references=[{"index": 0, "name": str(body.get("name") or ""), "reason": str(check)}],
                ),
                status_code=422,
            )
        try:
            created = store.add_reference(
                task_id, check["kind"], check["name"], check["location"], check.get("description", "")
            )
        except ValueError as exc:
            return JSONResponse(_error_body("unprocessable_entity", str(exc)), status_code=422)
        ref_obj = store.get_reference(created["id"])
        _publish_board_event("task_updated", task_id=task_id, board_id=task.get("board_id"), meta={"action": "add_reference"})
        return JSONResponse({"ok": True, "reference": ref_obj}, status_code=201)

    async def api_delete_reference(request: Request):
        ref_id = int(request.path_params["ref_id"])
        store = _get_store()
        ref = store.get_reference(ref_id)
        if not ref:
            return JSONResponse(_error_body("not_found", f"Reference #{ref_id} not found."), status_code=404)
        store.remove_reference(ref_id)
        _publish_board_event("task_updated", task_id=ref["task_id"], meta={"action": "remove_reference"})
        return Response(status_code=204)

    async def api_reference_thumbnail(request: Request):
        ref_id = int(request.path_params["ref_id"])
        size_raw = request.query_params.get("size", "128").strip()
        if size_raw not in ("128", "256", "512"):
            return JSONResponse(_error_body("unprocessable_entity", "size harus 128, 256, atau 512."), status_code=422)
        size = int(size_raw)
        ref = _get_store().get_reference(ref_id)
        if not ref:
            return JSONResponse(_error_body("not_found", f"Reference #{ref_id} not found."), status_code=404)
        if ref.get("kind") != "image":
            return JSONResponse(_error_body("unsupported_media_type", "Thumbnail hanya tersedia untuk referensi image."), status_code=415)
        resolved_img, _img_err = validate_path_in_roots(ref.get("location", ""), _allowed_workspace_roots())
        if resolved_img is None:
            return JSONResponse(_error_body("not_found", "File referensi tidak dapat diakses."), status_code=404)
        img_path = Path(resolved_img)
        if not img_path.is_file():
            return JSONResponse(_error_body("not_found", "File gambar tidak ditemukan."), status_code=404)
        if img_path.stat().st_size > MAX_IMAGE_BYTES:
            return JSONResponse(_error_body("unsupported_media_type", "Ukuran gambar melebihi 10 MB."), status_code=415)
        try:
            from PIL import Image

            Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
            with Image.open(img_path) as im:
                im = im.convert("RGBA")
                im.thumbnail((size, size))
                buf = BytesIO()
                im.save(buf, format="PNG")
                png_bytes = buf.getvalue()
        except Exception:
            return JSONResponse(_error_body("unsupported_media_type", "Gagal memproses thumbnail gambar."), status_code=415)
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=60", "X-Content-Type-Options": "nosniff"},
        )

    async def api_agy_refresh(_: Request):
        svc = runtime.agy_capabilities
        allowed, wait_s = svc.check_manual_rate_limit(10.0)
        if not allowed:
            return JSONResponse(
                _error_body(
                    "too_many_requests",
                    f"Terlalu cepat. Coba lagi dalam {round(wait_s, 1)} detik.",
                    retry_after=round(wait_s, 1),
                ),
                status_code=429,
                headers={"Retry-After": str(max(1, int(wait_s + 0.99)))},
            )
        asyncio.create_task(svc.refresh(("quota", "models"), reason="manual_api"))
        return JSONResponse(
            {"ok": True, "queued": True, "snapshot": svc.snapshot_view()},
            status_code=200,
        )

    async def api_sidebar_summary(_: Request):
        store = _get_store()
        return JSONResponse(
            {
                "updated_at": _now(),
                "projects": store.list_projects(),
                "boards": store.list_boards(include_archived=False),
                "tasks": get_task_counts(),
                "agy_capabilities": runtime.agy_capabilities.snapshot_view(),
                "quota_guard_last": runtime.quota_guard_last or runtime.agy_capabilities.evaluate_guard(),
            }
        )

    async def api_move_task(request: Request):
        task_id = int(request.path_params["task_id"])
        body = await _safe_json(request)
        column = str(body.get("column", body.get("column_key", "")))
        force = bool(body.get("force", False))
        res = _get_store().move_task(task_id, column=column, force=force)
        if not res.get("ok"):
            status_code = 404 if "not found" in str(res.get("error", "")).lower() else 409
            return JSONResponse(res, status_code=status_code)
        t = res.get("task") or {}
        _publish_board_event("task_moved", task_id=task_id, board_id=t.get("board_id"))
        return JSONResponse(res)

    async def api_add_subtasks(request: Request):
        task_id = int(request.path_params["task_id"])
        body = await _safe_json(request)
        items = body.get("subtasks")
        if items is None and "title" in body:
            items = [str(body["title"])]
        res = _get_store().add_subtasks(task_id, subtasks=items or [])
        if res.get("ok"):
            t = res.get("task") or {}
            _publish_board_event("subtask_added", task_id=task_id, board_id=t.get("board_id"))
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def api_patch_subtask(request: Request):
        subtask_id = int(request.path_params["subtask_id"])
        body = await _safe_json(request)
        done = body["done"] if "done" in body else None
        title = body["title"] if "title" in body else None
        status = body["status"] if "status" in body else None
        res = _get_store().toggle_subtask(subtask_id, done=done, title=title, status=status)
        if res.get("ok"):
            t = res.get("task") or {}
            _publish_board_event("subtask_updated", task_id=t.get("id"), board_id=t.get("board_id"))
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def api_delete_subtask(request: Request):
        subtask_id = int(request.path_params["subtask_id"])
        res = _get_store().delete_subtask(subtask_id)
        if res.get("ok"):
            t = res.get("task") or {}
            _publish_board_event("subtask_deleted", task_id=t.get("id"), board_id=t.get("board_id"))
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def api_review_task(request: Request):
        task_id = int(request.path_params["task_id"])
        body = await _safe_json(request)
        verdict = str(body.get("verdict", "")).strip().lower()
        feedback = str(body.get("feedback", ""))
        rev_subtasks = body.get("revision_subtasks")
        if isinstance(rev_subtasks, str):
            rev_subtasks = [line.strip() for line in rev_subtasks.splitlines() if line.strip()]
        elif not isinstance(rev_subtasks, list):
            rev_subtasks = None
        auto_redispatch = bool(body.get("auto_redispatch", False))

        res = _get_store().submit_review(
            task_id=task_id,
            verdict=verdict,
            feedback=feedback,
            force=bool(body.get("force", False)),
            revision_subtasks=rev_subtasks,
        )
        if not res.get("ok"):
            status_code = 404 if "not found" in str(res.get("error", "")).lower() else 409
            return JSONResponse(res, status_code=status_code)
        t = res.get("task") or {}
        _publish_board_event("review_submitted", task_id=task_id, board_id=t.get("board_id"))
        if verdict == "changes_requested" and auto_redispatch:
            redispatch = await asyncio.to_thread(
                _dispatch_task_internal,
                task_id,
                str(body.get("model", "pro")),
                "",
                bool(body.get("use_swarm", False)),
                "",
                feedback,
                int(res.get("review_round") or t.get("review_round") or 2),
            )
            res["redispatch"] = redispatch
            if redispatch.get("ok") and redispatch.get("task"):
                res["task"] = redispatch["task"]
        return JSONResponse(res)

    async def api_post_message(request: Request):
        task_id = int(request.path_params["task_id"])
        body = await _safe_json(request)
        sender = str(body.get("sender", "gemini")).strip().lower()
        if sender not in ("gemini", "antigravity"):
            sender = "gemini"
        content = str(body.get("content", "")).strip()
        if not content:
            return JSONResponse({"ok": False, "error": "Message content is required."}, status_code=400)
        res = _get_store().post_message(task_id=task_id, sender=sender, content=content)
        if res.get("ok"):
            _publish_board_event("message_posted", task_id=task_id, meta={"sender": sender})
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def api_dispatch_task(request: Request):
        task_id = int(request.path_params["task_id"])
        body = await _safe_json(request)
        res = await asyncio.to_thread(
            _dispatch_task_internal,
            task_id,
            str(body.get("model", "auto")),
            str(body.get("workspace_path", "")),
            bool(body.get("use_swarm", False)),
            normalize_role(str(body.get("role", ""))),
            str(body.get("review_feedback", "")),
            0,
            str(body.get("executor", "")),
            str(body.get("thinking_level", "")),
        )
        status_code = 200 if res.get("ok") else (422 if res.get("error_code") else 502)
        return JSONResponse(res, status_code=status_code)

    async def api_delete_task(request: Request):
        task_id = int(request.path_params["task_id"])
        deleted = _get_store().delete_task(task_id)
        if not deleted:
            return JSONResponse(_error_body("not_found", f"Task #{task_id} not found."), status_code=404)
        _publish_board_event("task_deleted", task_id=task_id)
        return JSONResponse({"ok": True, "counts": get_task_counts()})

    async def api_agy_register_bridge(request: Request):
        body = await _safe_json(request)
        ls_address = str(body.get("ls_address", "")).strip()
        csrf_token = str(body.get("csrf_token", "")).strip()
        project_id = str(body.get("project_id", "")).strip()
        if not ls_address or not csrf_token:
            return JSONResponse(
                {"ok": False, "error": "ls_address and csrf_token are required."},
                status_code=400,
            )
        res = await asyncio.to_thread(runtime.agy_bridge.register, ls_address, csrf_token, project_id)
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)

    async def api_agy_bridge_status(request: Request):
        verify = request.query_params.get("verify", "").strip().lower() in ("1", "true", "yes")
        status = await asyncio.to_thread(runtime.agy_bridge.status, verify=verify)
        return JSONResponse(status)

    async def api_agy_install_automation(_: Request):
        res = await asyncio.to_thread(runtime.agy_bridge.install_automation, runtime.port)
        return JSONResponse({**res, "state": runtime.state_payload()})

    async def api_agy_uninstall_automation(_: Request):
        res = await asyncio.to_thread(runtime.agy_bridge.uninstall_automation)
        return JSONResponse({**res, "state": runtime.state_payload()})

    async def api_agy_projects(_: Request):
        bridge = _get_bridge()
        if hasattr(bridge, "list_projects"):
            res = await asyncio.to_thread(bridge.list_projects)
            return JSONResponse(res, status_code=200 if res.get("ok") else 502)
        return JSONResponse({"ok": False, "projects": [], "error": "list_projects unavailable"}, status_code=502)

    async def api_settings(request: Request):
        body = await request.json()
        changed_tunnel = False
        if "theme" in body and body["theme"] in ("light", "dark"):
            runtime.config["theme"] = body["theme"]
        if "default_executor" in body and str(body["default_executor"]).strip().lower() in ALL_EXECUTOR_MODES:
            runtime.config["default_executor"] = str(body["default_executor"]).strip().lower()
        if "agy_quota_pct" in body:
            try:
                runtime.config["agy_quota_pct"] = max(0, min(100, int(body["agy_quota_pct"])))
            except (TypeError, ValueError):
                pass
        if "agy_quota_threshold" in body:
            try:
                runtime.config["agy_quota_threshold"] = max(0, min(50, int(body["agy_quota_threshold"])))
            except (TypeError, ValueError):
                pass
        if "auto_model_routing" in body:
            runtime.config["auto_model_routing"] = bool(body["auto_model_routing"])
        if "opencode_fallback_models" in body:
            raw_fb = body["opencode_fallback_models"]
            if not isinstance(raw_fb, list) or len(raw_fb) > 10:
                return JSONResponse(
                    _error_body("unprocessable_entity", "opencode_fallback_models harus list string (maks 10 item)."),
                    status_code=422,
                )
            cleaned_fb: list[str] = []
            seen_fb: set[str] = set()
            for item in raw_fb:
                if not isinstance(item, str):
                    return JSONResponse(
                        _error_body("unprocessable_entity", "Setiap item opencode_fallback_models harus string."),
                        status_code=422,
                    )
                s = item.strip()
                if not s:
                    continue
                if len(s) > 120:
                    return JSONResponse(
                        _error_body("unprocessable_entity", "Nama model fallback maksimal 120 karakter."),
                        status_code=422,
                    )
                if s not in seen_fb:
                    seen_fb.add(s)
                    cleaned_fb.append(s)
            runtime.config["opencode_fallback_models"] = cleaned_fb
        if "opencode_auto_fallback_executor" in body:
            if not isinstance(body["opencode_auto_fallback_executor"], bool):
                return JSONResponse(
                    _error_body("unprocessable_entity", "opencode_auto_fallback_executor harus boolean."),
                    status_code=422,
                )
            runtime.config["opencode_auto_fallback_executor"] = body["opencode_auto_fallback_executor"]
        if "opencode_free_only" in body:
            if not isinstance(body["opencode_free_only"], bool):
                return JSONResponse(
                    _error_body("unprocessable_entity", "opencode_free_only harus boolean."),
                    status_code=422,
                )
            runtime.config["opencode_free_only"] = body["opencode_free_only"]
        if "allowed_workspaces" in body:
            raw_ws = body["allowed_workspaces"]
            if isinstance(raw_ws, list):
                runtime.config["allowed_workspaces"] = [str(x).strip() for x in raw_ws if str(x).strip()]
            elif isinstance(raw_ws, str):
                runtime.config["allowed_workspaces"] = [line.strip() for line in raw_ws.splitlines() if line.strip()]
        if "agy_cli_path" in body:
            runtime.config["agy_cli_path"] = str(body["agy_cli_path"] or "").strip()
        if "agy_quota_refresh_on_dispatch" in body:
            runtime.config["agy_quota_refresh_on_dispatch"] = bool(body["agy_quota_refresh_on_dispatch"])
        int_bounds = {
            "agy_quota_refresh_seconds": (60, 3600),
            "agy_models_refresh_seconds": (300, 86400),
            "agy_quota_stale_seconds": (60, 3600),
            "agy_quota_dispatch_cooldown_seconds": (0, 600),
        }
        for key, (lo, hi) in int_bounds.items():
            if key in body:
                raw_v = body[key]
                if isinstance(raw_v, bool):
                    return JSONResponse(_error_body("unprocessable_entity", f"{key} harus integer ({lo}..{hi})."), status_code=422)
                try:
                    val_int = int(raw_v)
                except (TypeError, ValueError):
                    return JSONResponse(_error_body("unprocessable_entity", f"{key} harus integer ({lo}..{hi})."), status_code=422)
                if val_int < lo or val_int > hi:
                    return JSONResponse(_error_body("unprocessable_entity", f"{key} harus dalam rentang {lo}..{hi}."), status_code=422)
                runtime.config[key] = val_int
        if "tunnel_provider" in body:
            raw_prov = str(body["tunnel_provider"] or "").strip().lower()
            if raw_prov not in VALID_TUNNEL_PROVIDERS:
                return JSONResponse(
                    _error_body(
                        "unprocessable_entity",
                        f"tunnel_provider harus salah satu dari: {', '.join(VALID_TUNNEL_PROVIDERS)}.",
                    ),
                    status_code=422,
                )
            if raw_prov != str(runtime.config.get("tunnel_provider", "auto")):
                runtime.config["tunnel_provider"] = raw_prov
                changed_tunnel = True
        if "named_tunnel_hostname" in body:
            val = str(body["named_tunnel_hostname"]).strip()
            if val != runtime.config.get("named_tunnel_hostname", ""):
                runtime.config["named_tunnel_hostname"] = val
                changed_tunnel = True
        if "named_tunnel_token" in body:
            val = str(body["named_tunnel_token"]).strip()
            if val != "__KEEP__":
                if val != runtime.config.get("named_tunnel_token", ""):
                    runtime.config["named_tunnel_token"] = val
                    changed_tunnel = True
        if "startup_enabled" in body:
            try:
                set_startup_enabled(bool(body["startup_enabled"]))
            except Exception as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        save_config(runtime.config)
        if changed_tunnel:
            runtime.start_tunnel()
        return JSONResponse({"ok": True, "state": runtime.state_payload()})

    async def api_open_folder(_: Request):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(DATA_DIR))
        return JSONResponse({"ok": True})

    async def ws_board(websocket: WebSocket):
        if not _is_direct_localhost(websocket):
            await websocket.close(code=1008)
            return
        origin = websocket.headers.get("origin", "").strip()
        if origin and not _is_localhost_origin(origin):
            await websocket.close(code=1008)
            return

        await websocket.accept()
        runtime.event_bus.add_client(websocket)
        try:
            await websocket.send_json({"type": "connected", "timestamp": _now()})
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"type": "pong", "timestamp": _now()})
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            runtime.event_bus.remove_client(websocket)

    extra_routes = [
        Route("/", index, methods=["GET"]),
        Route("/favicon.ico", favicon, methods=["GET", "HEAD"]),
        Route("/icon.png", public_icon_png, methods=["GET", "HEAD"]),
        Route("/apple-touch-icon.png", public_icon_png, methods=["GET", "HEAD"]),
        Route("/api/state", api_state, methods=["GET"]),
        Route("/api/roles", api_roles, methods=["GET"]),
        Route("/api/skills", api_skills, methods=["GET"]),
        Route("/api/skills/refresh", api_skills_refresh, methods=["POST"]),
        Route("/api/gem-prompt", api_gem_prompt, methods=["GET"]),
        Route("/api/tunnel/restart", api_tunnel_restart, methods=["POST"]),
        Route("/api/tunnel/stop", api_tunnel_stop, methods=["POST"]),
        Route("/api/tunnel/diagnose", api_tunnel_diagnose, methods=["POST"]),
        Route("/api/tunnel/open-action", api_tunnel_open_action, methods=["POST"]),
        Route("/api/opencode/sessions", api_opencode_sessions, methods=["GET"]),
        Route("/api/opencode/sessions/{task_id:int}/log", api_opencode_session_log, methods=["GET"]),
        Route("/api/opencode/sessions/{task_id:int}/stop", api_opencode_session_stop, methods=["POST"]),
        Route("/api/opencode/models", api_opencode_models, methods=["GET"]),
        Route("/api/gemini/quota", api_gemini_quota, methods=["GET"]),
        Route("/api/gemini/quota", api_gemini_quota_update, methods=["POST"]),
        Route("/api/update/check", api_update_check, methods=["GET"]),
        Route("/api/deps/status", api_deps_status, methods=["GET"]),
        Route("/api/deps/install-cloudflared", api_deps_install_cloudflared, methods=["POST"]),
        Route("/api/deps/configure-opencode", api_deps_configure_opencode, methods=["POST"]),
        Route("/api/swarm/runs", api_swarm_runs, methods=["GET"]),
        Route("/api/swarm/runs/{swarm_id}", api_swarm_get, methods=["GET"]),
        Route("/api/swarm/spawn", api_swarm_spawn, methods=["POST"]),
        Route("/api/swarm/stop/{swarm_id}", api_swarm_stop, methods=["POST"]),
        Route("/api/swarm/review", api_swarm_review, methods=["POST"]),
        Route("/api/token/regenerate", api_token_regenerate, methods=["POST"]),
        Route("/api/antigravity/install", api_antigravity_install, methods=["POST"]),
        Route("/api/antigravity/uninstall", api_antigravity_uninstall, methods=["POST"]),
        Route("/api/probe", api_probe, methods=["POST"]),
        Route("/api/window/show", api_window_show, methods=["POST"]),
        Route("/api/projects", api_projects, methods=["GET"]),
        Route("/api/projects", api_create_project, methods=["POST"]),
        Route("/api/projects/{project_id:int}", api_update_project, methods=["PATCH"]),
        Route("/api/projects/{project_id:int}", api_delete_project, methods=["DELETE"]),
        Route("/api/boards", api_boards, methods=["GET"]),
        Route("/api/boards", api_create_board, methods=["POST"]),
        Route("/api/boards/{board_id:int}", api_get_board, methods=["GET"]),
        Route("/api/boards/{board_id:int}", api_update_board, methods=["PATCH"]),
        Route("/api/boards/{board_id:int}", api_delete_board, methods=["DELETE"]),
        Route("/api/boards/{board_id:int}/export-obsidian", api_export_obsidian, methods=["POST"]),
        Route("/api/boards/{board_id:int}/regroup", api_regroup_board, methods=["POST"]),
        Route("/api/tasks", api_tasks, methods=["GET"]),
        Route("/api/tasks", api_create_task, methods=["POST"]),
        Route("/api/tasks/{task_id:int}", api_get_task, methods=["GET"]),
        Route("/api/tasks/{task_id:int}", api_patch_task, methods=["PATCH"]),
        Route("/api/tasks/{task_id:int}", api_delete_task, methods=["DELETE"]),
        Route("/api/tasks/{task_id:int}/move", api_move_task, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/subtasks", api_add_subtasks, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/references", api_list_references, methods=["GET"]),
        Route("/api/tasks/{task_id:int}/references", api_add_reference, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/review", api_review_task, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/messages", api_post_message, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/dispatch", api_dispatch_task, methods=["POST"]),
        Route("/api/references/{ref_id:int}", api_delete_reference, methods=["DELETE"]),
        Route("/api/references/{ref_id:int}/thumbnail", api_reference_thumbnail, methods=["GET"]),
        Route("/api/subtasks/{subtask_id:int}", api_patch_subtask, methods=["PATCH"]),
        Route("/api/subtasks/{subtask_id:int}", api_delete_subtask, methods=["DELETE"]),
        Route("/api/agy/refresh", api_agy_refresh, methods=["POST"]),
        Route("/api/sidebar-summary", api_sidebar_summary, methods=["GET"]),
        Route("/api/antigravity/register-bridge", api_agy_register_bridge, methods=["POST"]),
        Route("/api/antigravity/bridge-status", api_agy_bridge_status, methods=["GET"]),
        Route("/api/antigravity/install-automation", api_agy_install_automation, methods=["POST"]),
        Route("/api/antigravity/uninstall-automation", api_agy_uninstall_automation, methods=["POST"]),
        Route("/api/antigravity/projects", api_agy_projects, methods=["GET"]),
        Route("/api/settings", api_settings, methods=["POST"]),
        Route("/api/open-folder", api_open_folder, methods=["POST"]),
        WebSocketRoute("/ws/board", ws_board),
        Mount("/ui", app=StaticFiles(directory=str(UI_DIR)), name="ui"),
        Mount("/assets", app=StaticFiles(directory=str(ASSETS_DIR)), name="assets"),
    ]
    app.router.routes.extend(extra_routes)

    # Wrap MCP's existing Starlette lifespan so we attach the event loop & run the live agy_run_state poller.
    orig_lifespan = app.router.lifespan_context

    async def _poll_running_agy_tasks() -> None:
        while True:
            try:
                await asyncio.sleep(3.0)
                if not runtime.agy_bridge.status(verify=False).get("connected"):
                    continue
                store = _get_store()
                tasks = await asyncio.to_thread(store.list_tasks, "in_progress", None, "", "", 50, False)
                for t in tasks:
                    if not str(t.get("agy_conversation_id") or "").strip():
                        continue
                    cur_state = str(t.get("agy_run_state") or "")
                    if cur_state and cur_state != "RUN_STATE_RUNNING":
                        continue
                    await asyncio.to_thread(_sync_run_state, t)
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def _poll_agy_capabilities() -> None:
        # Initial non-blocking discovery shortly after startup, then periodic refresh
        try:
            await asyncio.sleep(1.5)
            await runtime.agy_capabilities.refresh(("quota", "models"), reason="startup")
        except asyncio.CancelledError:
            return
        except Exception:
            pass
        while True:
            try:
                q_int = _bounded_int(runtime.config.get("agy_quota_refresh_seconds", 300), 300, 60, 3600)
                m_int = _bounded_int(runtime.config.get("agy_models_refresh_seconds", 1800), 1800, 300, 86400)
                await asyncio.sleep(min(q_int, m_int))
                await runtime.agy_capabilities.refresh(("quota", "models"), reason="periodic")
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def _auto_check_updates() -> None:
        if os.environ.get("RELAY_DISABLE_AUTO_UPDATE") == "1":
            return
        last_tunnel_state = ""
        try:
            await asyncio.sleep(3.0)
            res = await asyncio.to_thread(runtime.update_checker.check_if_needed, "startup")
            runtime.event_bus.broadcast_raw({"type": "update_status", "update_status": res})
        except asyncio.CancelledError:
            return
        except Exception:
            pass
        elapsed_since_periodic = 0.0
        while True:
            try:
                await asyncio.sleep(15.0)
                elapsed_since_periodic += 15.0
                # Reconnect trigger: tunnel transitioned to connected while cached update status is unchecked/offline
                t_state = str(runtime.tunnel.snapshot().get("state") or "")
                if t_state == "connected" and last_tunnel_state != "connected":
                    cached = runtime.update_checker.get_cached_view()
                    if not cached.get("checked_at") or cached.get("source") == "offline":
                        res = await asyncio.to_thread(runtime.update_checker.check_if_needed, "reconnect")
                        runtime.event_bus.broadcast_raw({"type": "update_status", "update_status": res})
                        elapsed_since_periodic = 0.0
                last_tunnel_state = t_state
                if elapsed_since_periodic >= 21600.0:
                    res = await asyncio.to_thread(runtime.update_checker.check_if_needed, "periodic")
                    runtime.event_bus.broadcast_raw({"type": "update_status", "update_status": res})
                    elapsed_since_periodic = 0.0
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def _auto_verify_tunnel_probe() -> None:
        """Automatically verify remote POST /mcp once whenever a fresh tunnel URL becomes DNS-ready."""
        if os.environ.get("RELAY_DISABLE_AUTO_UPDATE") == "1" or os.environ.get("RELAY_DISABLE_AUTO_PROBE") == "1":
            return
        last_probed_url = ""
        while True:
            try:
                await asyncio.sleep(2.0)
                t_snap = runtime.tunnel.snapshot()
                eff = str(t_snap.get("effective_state") or "")
                pub = str(t_snap.get("public_url") or "").strip()
                if not pub:
                    last_probed_url = ""
                    continue
                if eff == "connected" and pub != last_probed_url:
                    last_probed_url = pub
                    await asyncio.sleep(1.5)
                    urls = runtime.get_gemini_urls()
                    if not urls.get("with_token"):
                        continue
                    local_res = await _probe_mcp_endpoint(runtime.local_mcp_url)
                    remote_res = await _probe_mcp_endpoint(
                        urls["with_token"],
                        tunnel_dns_status=str(t_snap.get("dns_status", "")),
                    )
                    runtime.probe_last = {
                        "local": local_res,
                        "remote": remote_res,
                        "tested_at": _now(),
                        "auto": True,
                    }
                    runtime.event_bus.broadcast_raw({"type": "tunnel_status", "effective_state": eff})
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    @asynccontextmanager
    async def _combined_lifespan(starlette_app):
        runtime.event_bus.attach_loop(asyncio.get_running_loop())
        poller = asyncio.create_task(_poll_running_agy_tasks())
        cap_poller = asyncio.create_task(_poll_agy_capabilities())
        upd_poller = asyncio.create_task(_auto_check_updates())
        probe_poller = asyncio.create_task(_auto_verify_tunnel_probe())
        try:
            async with orig_lifespan(starlette_app) as state:
                yield state
        finally:
            poller.cancel()
            cap_poller.cancel()
            upd_poller.cancel()
            probe_poller.cancel()
            for task_bg in (poller, cap_poller, upd_poller, probe_poller):
                try:
                    await task_bg
                except asyncio.CancelledError:
                    pass
            try:
                runtime.swarm_orchestrator.shutdown(wait=False)
            except Exception:
                pass

    app.router.lifespan_context = _combined_lifespan
    app.add_middleware(RelaySecurityMiddleware, runtime=runtime)
    return app
