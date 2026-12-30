"""LEGACY - MCP surface lama; tidak diimpor app.py atau hub_core.py.

Jangan menambah tool baru di sini (semua fitur aktif ada di `hub_core.py`).
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

DB_PATH = Path(os.environ.get("HUB_DB_PATH", Path(__file__).parent / "hub.db"))
HOST = os.environ.get("HUB_HOST", "127.0.0.1")
PORT = int(os.environ.get("HUB_PORT", "8765"))
AUTH_TOKEN = os.environ.get("HUB_AUTH_TOKEN", "").strip()
ALLOW_LOCALHOST_NO_AUTH = os.environ.get("ALLOW_LOCALHOST_NO_AUTH", "1") == "1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                instructions TEXT NOT NULL,
                workspace_path TEXT DEFAULT '',
                acceptance_criteria TEXT DEFAULT '',
                priority TEXT DEFAULT 'normal',
                status TEXT NOT NULL DEFAULT 'pending',
                summary TEXT DEFAULT '',
                files_changed TEXT DEFAULT '[]',
                verification_result TEXT DEFAULT '',
                diff_snippet TEXT DEFAULT '',
                review_feedback TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                sender TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            );
            """
        )


def _row_to_task(row: sqlite3.Row, include_messages: bool = False) -> dict:
    data = dict(row)
    try:
        data["files_changed"] = json.loads(data.get("files_changed") or "[]")
    except json.JSONDecodeError:
        data["files_changed"] = []
    if include_messages:
        with _db() as conn:
            msgs = conn.execute(
                "SELECT id, sender, content, created_at FROM messages WHERE task_id = ? ORDER BY id ASC",
                (row["id"],),
            ).fetchall()
        data["messages"] = [dict(m) for m in msgs]
    return data


mcp = MCPServer(
    "gemini-agy-hub",
    instructions=(
        "Shared coordination hub between Gemini (Orchestrator/Reviewer) and "
        "Antigravity Desktop (Executor). Keep reports concise to save tokens."
    ),
)


@mcp.tool()
def create_task(
    title: str,
    instructions: str,
    workspace_path: str = "",
    acceptance_criteria: str = "",
    priority: Literal["low", "normal", "high"] = "normal",
) -> dict:
    """[Orchestrator / Gemini] Create a new execution task for Antigravity Desktop."""
    now = _now()
    with _db() as conn:
        cur = conn.execute(
            """
            INSERT INTO tasks (title, instructions, workspace_path, acceptance_criteria, priority, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (title, instructions, workspace_path, acceptance_criteria, priority, now, now),
        )
        task_id = cur.lastrowid
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return {"ok": True, "task": _row_to_task(row)}


@mcp.tool()
def list_tasks(
    status: Literal["all", "pending", "in_progress", "needs_review", "changes_requested", "done"] = "all",
    limit: int = 20,
) -> dict:
    """[Both] List tasks on the shared board (compact view to save tokens)."""
    limit = max(1, min(limit, 50))
    with _db() as conn:
        if status == "all":
            rows = conn.execute(
                "SELECT id, title, status, priority, workspace_path, updated_at FROM tasks ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, status, priority, workspace_path, updated_at FROM tasks WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
    return {"count": len(rows), "tasks": [dict(r) for r in rows]}


@mcp.tool()
def get_task(task_id: int) -> dict:
    """[Both] Get full details, execution report, diff snippet, and message thread of a task."""
    with _db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        return {"ok": False, "error": f"Task #{task_id} not found."}
    return {"ok": True, "task": _row_to_task(row, include_messages=True)}


@mcp.tool()
def claim_next_task() -> dict:
    """[Executor / Antigravity] Claim the highest-priority pending or changes_requested task."""
    now = _now()
    with _db() as conn:
        row = conn.execute(
            """
            SELECT * FROM tasks
            WHERE status IN ('changes_requested', 'pending')
            ORDER BY
                CASE status WHEN 'changes_requested' THEN 0 ELSE 1 END,
                CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
                id ASC
            LIMIT 1
            """
        ).fetchone()
        if not row:
            return {"ok": True, "task": None, "message": "No pending or changes_requested tasks."}
        conn.execute(
            "UPDATE tasks SET status = 'in_progress', updated_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["id"],)).fetchone()
    return {"ok": True, "task": _row_to_task(updated, include_messages=True)}


@mcp.tool()
def submit_report(
    task_id: int,
    summary: str,
    files_changed: list[str] | None = None,
    verification_result: str = "",
    diff_snippet: str = "",
    questions: str = "",
) -> dict:
    """[Executor / Antigravity] Submit a concise execution report and mark task as needs_review."""
    now = _now()
    # Keep diff_snippet bounded so orchestrator context stays lean.
    bounded_diff = (diff_snippet or "")[:6000]
    with _db() as conn:
        row = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"Task #{task_id} not found."}
        conn.execute(
            """
            UPDATE tasks
            SET status = 'needs_review',
                summary = ?,
                files_changed = ?,
                verification_result = ?,
                diff_snippet = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (summary, json.dumps(files_changed or []), verification_result, bounded_diff, now, task_id),
        )
        if questions.strip():
            conn.execute(
                "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, 'antigravity', ?, ?)",
                (task_id, questions.strip(), now),
            )
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return {"ok": True, "task": _row_to_task(updated, include_messages=True)}


@mcp.tool()
def submit_review(
    task_id: int,
    verdict: Literal["approved", "changes_requested"],
    feedback: str = "",
) -> dict:
    """[Orchestrator / Gemini] Review Antigravity's report: approve (done) or request changes."""
    now = _now()
    new_status = "done" if verdict == "approved" else "changes_requested"
    with _db() as conn:
        row = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"Task #{task_id} not found."}
        conn.execute(
            """
            UPDATE tasks
            SET status = ?,
                review_feedback = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (new_status, feedback, now, task_id),
        )
        if feedback.strip():
            conn.execute(
                "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, 'gemini', ?, ?)",
                (task_id, f"[{verdict.upper()}] {feedback.strip()}", now),
            )
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return {"ok": True, "task": _row_to_task(updated, include_messages=True)}


@mcp.tool()
def post_message(
    task_id: int,
    sender: Literal["gemini", "antigravity"],
    content: str,
) -> dict:
    """[Both] Post a short message or question on a task thread."""
    now = _now()
    with _db() as conn:
        row = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"Task #{task_id} not found."}
        conn.execute(
            "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, ?, ?, ?)",
            (task_id, sender, content.strip(), now),
        )
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now, task_id))
    return {"ok": True, "task_id": task_id, "sender": sender, "created_at": now}


class TokenAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Allow direct local connections (Antigravity Desktop) when enabled
        client_host = request.client.host if request.client else ""
        has_forwarded = any(
            hdr in request.headers
            for hdr in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip", "forwarded")
        )
        if ALLOW_LOCALHOST_NO_AUTH and client_host in ("127.0.0.1", "::1") and not has_forwarded:
            return await call_next(request)

        # Fail-closed for remote requests when AUTH_TOKEN is unset.
        if not AUTH_TOKEN:
            return JSONResponse({"error": "Unauthorized"}, status_code=401)

        auth_header = request.headers.get("authorization", "").strip()
        bearer_ok = False
        if auth_header.lower().startswith("bearer "):
            bearer_ok = secrets.compare_digest(auth_header[7:].strip(), AUTH_TOKEN)
        q_tok = request.query_params.get("token", "").strip()
        query_ok = bool(q_tok) and secrets.compare_digest(q_tok, AUTH_TOKEN)
        if not (bearer_ok or query_ok):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)


def build_app():
    init_db()
    # stateless_http=True ensures remote clients (Gemini Web/Mobile) work reliably across reconnects.
    # Disable DNS rebinding check on Host header so HTTPS tunnels (Cloudflare/Tailscale) can forward traffic;
    # TokenAuthMiddleware protects all non-localhost requests.
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app.add_middleware(TokenAuthMiddleware)
    return app


if __name__ == "__main__":
    print(f"Starting Gemini <-> Antigravity MCP Hub at http://{HOST}:{PORT}/mcp")
    print(f"SQLite DB: {DB_PATH}")
    print(f"Remote Auth Token: {'ENABLED' if AUTH_TOKEN else 'DISABLED (set HUB_AUTH_TOKEN before exposing publicly!)'}")
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="info")
