"""Persistent SQLite Kanban Store with TaskFlow gates, Swarm metadata, and Obsidian export."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from roles_registry import evaluate_report_gate
from workspace_fs import _is_sensitive

COLUMNS: tuple[str, ...] = ("backlog", "planned", "in_progress", "review", "done")
COLUMN_LABELS: dict[str, str] = {
    "backlog": "Backlog",
    "planned": "Planned",
    "in_progress": "In Progress",
    "review": "Review",
    "done": "Done",
}
COLUMN_TO_STATUS: dict[str, str] = {
    "backlog": "pending",
    "planned": "pending",
    "in_progress": "in_progress",
    "review": "needs_review",
    "done": "done",
}
LEGACY_STATUS_TO_COLUMN: dict[str, str] = {
    "pending": "planned",
    "in_progress": "in_progress",
    "needs_review": "review",
    "changes_requested": "in_progress",
    "done": "done",
}
PRIORITIES: tuple[str, ...] = ("critical", "high", "normal", "low")
PRIORITY_ORDER: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "normal": 2,
    "low": 3,
}

_NEW_TASK_COLUMNS: dict[str, str] = {
    "board_id": "INTEGER DEFAULT 1",
    "column_key": "TEXT DEFAULT 'planned'",
    "feature_tag": "TEXT DEFAULT ''",
    "story_points": "INTEGER DEFAULT 0",
    "assigned_agent": "TEXT DEFAULT ''",
    "depends_on": "TEXT DEFAULT '[]'",
    "notes_md": "TEXT DEFAULT ''",
    "agy_conversation_id": "TEXT DEFAULT ''",
    "agy_run_state": "TEXT DEFAULT ''",
    "review_round": "INTEGER DEFAULT 0",
    "deal_status": "TEXT DEFAULT 'open'",
    "self_check": "TEXT DEFAULT ''",
    "review_focus": "TEXT DEFAULT ''",
    "active_subtask_title": "TEXT DEFAULT ''",
    "executor": "TEXT DEFAULT 'auto'",
    "board_seq": "INTEGER DEFAULT 0",
    "model_tier": "TEXT DEFAULT ''",
    "model_requested": "TEXT DEFAULT ''",
    "model_resolved": "TEXT DEFAULT ''",
    "thinking_level": "TEXT DEFAULT ''",
    "executor_actual": "TEXT DEFAULT ''",
}

SUBTASK_STATUSES: tuple[str, ...] = ("pending", "in_progress", "done")
DEAL_STATUSES: tuple[str, ...] = ("open", "executing", "awaiting_review", "revising", "final_deal")
EXECUTORS: tuple[str, ...] = ("auto", "antigravity", "gemini", "opencode")

# Bounds & enums for task_references / task_artifacts (ARCHITECTURE §5.1).
REFERENCE_KINDS: tuple[str, ...] = ("image", "document", "url")
ARTIFACT_KINDS: tuple[str, ...] = ("image", "document", "url")
MAX_NAME_LEN = 200
MAX_DESCRIPTION_LEN = 500
MAX_LOCATION_PATH_LEN = 1000
MAX_LOCATION_URL_LEN = 2000
MAX_REFERENCES_PER_TASK = 20
MAX_ARTIFACTS_PER_TASK = 50
THINKING_LEVELS: tuple[str, ...] = ("", "low", "medium", "high", "xhigh")
EXECUTOR_ACTUALS: tuple[str, ...] = ("", "antigravity", "opencode", "gemini")


def _normalize_executor(value: Any) -> str:
    raw = str(value or "auto").strip().lower()
    if raw in ("agy", "antigravity-desktop"):
        raw = "antigravity"
    if raw in ("opencode-cli", "open-code"):
        raw = "opencode"
    return raw if raw in EXECUTORS else "auto"


def _normalize_subtask_status(value: Any, fallback_done: bool = False) -> str:
    raw = str(value or "").strip().lower()
    if raw in SUBTASK_STATUSES:
        return raw
    return "done" if fallback_done else "pending"


def _normalize_deal_status(value: Any) -> str:
    raw = str(value or "open").strip().lower()
    return raw if raw in DEAL_STATUSES else "open"


def _validate_kind(kind: Any, allowed: tuple[str, ...]) -> str:
    raw = str(kind or "").strip()
    if raw not in allowed:
        raise ValueError(f"Invalid kind '{kind}'. Must be one of: {', '.join(allowed)}.")
    return raw


def _validate_name(name: Any) -> str:
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("name is required.")
    if len(raw) > MAX_NAME_LEN:
        raise ValueError(f"name exceeds {MAX_NAME_LEN} characters.")
    return raw


def _validate_description(description: Any, kind: str) -> str:
    raw = str(description or "")
    if len(raw) > MAX_DESCRIPTION_LEN:
        raise ValueError(f"description exceeds {MAX_DESCRIPTION_LEN} characters.")
    if kind == "image" and not raw.strip():
        raise ValueError("description is required for kind='image'.")
    return raw


def _validate_location(kind: str, location: Any) -> str:
    raw = str(location or "").strip()
    if not raw:
        raise ValueError("location is required.")
    if kind == "url":
        if not (raw.startswith("http://") or raw.startswith("https://")):
            raise ValueError("URL location must use http:// or https:// scheme.")
        if len(raw) > MAX_LOCATION_URL_LEN:
            raise ValueError(f"URL location exceeds {MAX_LOCATION_URL_LEN} characters.")
    else:
        if len(raw) > MAX_LOCATION_PATH_LEN:
            raise ValueError(f"path location exceeds {MAX_LOCATION_PATH_LEN} characters.")
        if _is_sensitive(Path(raw)):
            raise ValueError(f"Sensitive path rejected: '{raw}'.")
    return raw


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    if not s:
        s = "untitled"
    return s[:max_len].strip("-") or "untitled"


def _clamp_story_points(value: Any) -> int:
    try:
        sp = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(sp, 21))


def _normalize_priority(value: Any) -> str:
    p = str(value or "normal").strip().lower()
    return p if p in PRIORITIES else "normal"


def _normalize_column(value: Any) -> str:
    c = str(value or "planned").strip().lower()
    if c in COLUMNS:
        return c
    if c in LEGACY_STATUS_TO_COLUMN:
        return LEGACY_STATUS_TO_COLUMN[c]
    return "planned"


def _parse_int_list(raw: Any) -> list[int]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw_s = raw.strip()
        if not raw_s:
            return []
        try:
            loaded = json.loads(raw_s)
        except json.JSONDecodeError:
            parts = [p.strip().lstrip("#") for p in raw_s.split(",")]
            loaded = parts
    elif isinstance(raw, (list, tuple, set)):
        loaded = list(raw)
    else:
        return []
    out: list[int] = []
    seen: set[int] = set()
    for item in loaded:
        try:
            val = int(str(item).strip().lstrip("#"))
        except (TypeError, ValueError):
            continue
        if val > 0 and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _parse_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(loaded, list):
            return []
        return [str(x) for x in loaded]
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw]
    return []


def _yaml_escape(value: Any) -> str:
    text = str(value if value is not None else "")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{escaped}"'


class KanbanStore:
    """Thread-safe SQLite-backed Kanban + TaskFlow + Obsidian store."""

    def __init__(self, db_path: Path | str, app_dir: Path | str | None = None) -> None:
        self.db_path = Path(db_path)
        self.app_dir = Path(app_dir) if app_dir is not None else self.db_path.parent

    @contextmanager
    def connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        now = _now()
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS boards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    goal TEXT DEFAULT '',
                    workspace_path TEXT DEFAULT '',
                    wip_in_progress INTEGER DEFAULT 3,
                    wip_review INTEGER DEFAULT 3,
                    pinned INTEGER DEFAULT 0,
                    archived INTEGER DEFAULT 0,
                    default_executor TEXT DEFAULT 'auto',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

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
                    updated_at TEXT NOT NULL,
                    board_id INTEGER DEFAULT 1,
                    column_key TEXT DEFAULT 'planned',
                    feature_tag TEXT DEFAULT '',
                    story_points INTEGER DEFAULT 0,
                    assigned_agent TEXT DEFAULT '',
                    depends_on TEXT DEFAULT '[]',
                    notes_md TEXT DEFAULT '',
                    agy_conversation_id TEXT DEFAULT '',
                    agy_run_state TEXT DEFAULT '',
                    review_round INTEGER DEFAULT 0,
                    deal_status TEXT DEFAULT 'open',
                    self_check TEXT DEFAULT '',
                    review_focus TEXT DEFAULT '',
                    active_subtask_title TEXT DEFAULT '',
                    executor TEXT DEFAULT 'auto'
                );

                CREATE TABLE IF NOT EXISTS subtasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    done INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'pending',
                    position INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL,
                    sender TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    board_id INTEGER DEFAULT 1,
                    task_id INTEGER,
                    kind TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    acked INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_pending ON events (acked, board_id);

                CREATE TABLE IF NOT EXISTS projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_references (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL CHECK (kind IN ('image','document','url')),
                    name TEXT NOT NULL,
                    location TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_task_references_task ON task_references(task_id);

                CREATE TABLE IF NOT EXISTS task_artifacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL CHECK (kind IN ('image','document','url')),
                    name TEXT NOT NULL,
                    location TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    added_in_round INTEGER NOT NULL DEFAULT 0,
                    valid INTEGER NOT NULL DEFAULT 1,
                    validation_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_task_artifacts_task ON task_artifacts(task_id);

                CREATE TABLE IF NOT EXISTS app_cache (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS comm_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    action TEXT NOT NULL,
                    task_id INTEGER,
                    board_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'ok',
                    detail TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_comm_logs_id ON comm_logs (id DESC);
                """
            )

            # Ensure Default Board #1 exists.
            board_count = conn.execute("SELECT COUNT(*) FROM boards").fetchone()[0]
            if board_count == 0:
                conn.execute(
                    """
                    INSERT INTO boards (id, name, goal, workspace_path, wip_in_progress, wip_review, created_at, updated_at)
                    VALUES (1, 'Main Board', 'Coordinate Gemini orchestration and Antigravity execution.', '', 3, 3, ?, ?)
                    """,
                    (now, now),
                )

            # Non-destructive migration for boards.pinned & boards.archived.
            board_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(boards)").fetchall()
            }
            if "pinned" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN pinned INTEGER DEFAULT 0")
            if "archived" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN archived INTEGER DEFAULT 0")
            conn.execute("UPDATE boards SET pinned = 0 WHERE pinned IS NULL")
            conn.execute("UPDATE boards SET archived = 0 WHERE archived IS NULL")
            if "default_executor" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN default_executor TEXT DEFAULT 'auto'")
            conn.execute(
                "UPDATE boards SET default_executor = 'auto' WHERE default_executor IS NULL OR default_executor = ''"
            )
            if "agy_project_id" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN agy_project_id TEXT DEFAULT ''")
            conn.execute("UPDATE boards SET agy_project_id = '' WHERE agy_project_id IS NULL")
            if "project_id" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN project_id INTEGER")
            if "phase_label" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN phase_label TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE boards SET phase_label = '' WHERE phase_label IS NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_boards_project ON boards(project_id)")

            # Non-destructive migration for legacy hub.db task schemas.
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
            }
            added_column_key = False
            for col_name, col_def in _NEW_TASK_COLUMNS.items():
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {col_name} {col_def}")
                    if col_name == "column_key":
                        added_column_key = True

            # Normalize NULL/empty fields and backfill column_key from legacy status.
            conn.execute("UPDATE tasks SET board_id = 1 WHERE board_id IS NULL OR board_id <= 0")
            conn.execute("UPDATE tasks SET depends_on = '[]' WHERE depends_on IS NULL OR depends_on = ''")
            conn.execute("UPDATE tasks SET story_points = 0 WHERE story_points IS NULL")
            conn.execute("UPDATE tasks SET feature_tag = '' WHERE feature_tag IS NULL")
            conn.execute("UPDATE tasks SET assigned_agent = '' WHERE assigned_agent IS NULL")
            conn.execute("UPDATE tasks SET notes_md = '' WHERE notes_md IS NULL")
            conn.execute("UPDATE tasks SET agy_conversation_id = '' WHERE agy_conversation_id IS NULL")
            conn.execute("UPDATE tasks SET agy_run_state = '' WHERE agy_run_state IS NULL")
            conn.execute("UPDATE tasks SET review_round = 0 WHERE review_round IS NULL")
            conn.execute("UPDATE tasks SET deal_status = 'open' WHERE deal_status IS NULL OR deal_status = ''")
            conn.execute("UPDATE tasks SET self_check = '' WHERE self_check IS NULL")
            conn.execute("UPDATE tasks SET review_focus = '' WHERE review_focus IS NULL")
            conn.execute("UPDATE tasks SET active_subtask_title = '' WHERE active_subtask_title IS NULL")
            conn.execute("UPDATE tasks SET executor = 'auto' WHERE executor IS NULL OR executor = ''")
            conn.execute("UPDATE tasks SET model_tier = '' WHERE model_tier IS NULL")
            # Backfill per-board ticket numbers (#01, #02, ...) in creation order.
            missing_seq = conn.execute(
                "SELECT DISTINCT board_id FROM tasks WHERE board_seq IS NULL OR board_seq <= 0"
            ).fetchall()
            for br in missing_seq:
                b_id = int(br[0] or 1)
                next_seq = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(board_seq), 0) FROM tasks WHERE board_id = ?", (b_id,)
                    ).fetchone()[0]
                )
                for tr in conn.execute(
                    "SELECT id FROM tasks WHERE board_id = ? AND (board_seq IS NULL OR board_seq <= 0) ORDER BY id ASC",
                    (b_id,),
                ).fetchall():
                    next_seq += 1
                    conn.execute("UPDATE tasks SET board_seq = ? WHERE id = ?", (next_seq, int(tr[0])))

            # Non-destructive migration for subtasks.status (pending | in_progress | done).
            st_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(subtasks)").fetchall()
            }
            if "status" not in st_cols:
                conn.execute("ALTER TABLE subtasks ADD COLUMN status TEXT DEFAULT 'pending'")
            conn.execute(
                """
                UPDATE subtasks
                SET status = CASE WHEN done = 1 THEN 'done' ELSE 'pending' END
                WHERE status IS NULL OR status = ''
                """
            )

            if added_column_key:
                rows = conn.execute("SELECT id, status FROM tasks").fetchall()
                for r in rows:
                    mapped_col = LEGACY_STATUS_TO_COLUMN.get(r["status"], "planned")
                    conn.execute(
                        "UPDATE tasks SET column_key = ? WHERE id = ?",
                        (mapped_col, r["id"]),
                    )
            else:
                rows = conn.execute(
                    "SELECT id, status FROM tasks WHERE column_key IS NULL OR column_key = ''"
                ).fetchall()
                for r in rows:
                    mapped_col = LEGACY_STATUS_TO_COLUMN.get(r["status"], "planned")
                    conn.execute(
                        "UPDATE tasks SET column_key = ? WHERE id = ?",
                        (mapped_col, r["id"]),
                    )

            # C-09: normalize run state for tasks already in the done column.
            conn.execute(
                "UPDATE tasks SET agy_run_state = '', active_subtask_title = '' "
                "WHERE column_key = 'done' AND (agy_run_state <> '' OR active_subtask_title <> '')"
            )

            # Performance indexes for multi-board recency, sorting, and filtering.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_board_col ON tasks(board_id, column_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_subtasks_task ON subtasks(task_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id)")

            # Idempotent recency backfill so boards & projects reflect real child activity.
            conn.execute(
                """
                UPDATE boards
                SET updated_at = COALESCE(
                    (
                        SELECT MAX(t.updated_at)
                        FROM tasks t
                        WHERE t.board_id = boards.id AND t.updated_at > boards.updated_at
                    ),
                    boards.updated_at
                )
                """
            )
            conn.execute(
                """
                UPDATE projects
                SET updated_at = COALESCE(
                    (
                        SELECT MAX(b.updated_at)
                        FROM boards b
                        WHERE b.project_id = projects.id AND b.updated_at > projects.updated_at
                    ),
                    projects.updated_at
                )
                """
            )

    def _touch_project(self, conn: sqlite3.Connection, project_id: int | None, now: str | None = None) -> None:
        if project_id is None:
            return
        ts = now or _now()
        conn.execute(
            "UPDATE projects SET updated_at = ? WHERE id = ?",
            (ts, int(project_id)),
        )

    def _touch_board_and_project(self, conn: sqlite3.Connection, board_id: int | None, now: str | None = None) -> None:
        if board_id is None:
            return
        ts = now or _now()
        bid = int(board_id)
        row = conn.execute("SELECT project_id FROM boards WHERE id = ?", (bid,)).fetchone()
        conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (ts, bid))
        if row is not None and row["project_id"] is not None:
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (ts, int(row["project_id"])))

    def _touch_task_chain(self, conn: sqlite3.Connection, task_id: int, now: str | None = None) -> None:
        ts = now or _now()
        row = conn.execute("SELECT board_id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
        if row is None:
            return
        self._touch_board_and_project(conn, int(row["board_id"] or 1), ts)

    # ------------------------------------------------------------------
    # Internal Serialization & Gate Helpers
    # ------------------------------------------------------------------

    def _get_subtasks_for(self, conn: sqlite3.Connection, task_id: int) -> list[dict]:
        rows = conn.execute(
            """
            SELECT id, task_id, title, done, status, position, created_at, updated_at
            FROM subtasks
            WHERE task_id = ?
            ORDER BY position ASC, id ASC
            """,
            (task_id,),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            is_done = bool(r["done"])
            st = _normalize_subtask_status(r["status"], fallback_done=is_done)
            if is_done and st != "done":
                st = "done"
            out.append(
                {
                    "id": int(r["id"]),
                    "task_id": int(r["task_id"]),
                    "title": r["title"],
                    "done": st == "done",
                    "status": st,
                    "position": int(r["position"] or 0),
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def _get_blocking_dependencies_conn(
        self, conn: sqlite3.Connection, task_id: int, depends_on: list[int] | None = None
    ) -> list[dict]:
        if depends_on is None:
            row = conn.execute("SELECT depends_on FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return []
            dep_ids = _parse_int_list(row["depends_on"])
        else:
            dep_ids = depends_on
        if not dep_ids:
            return []
        placeholders = ",".join("?" for _ in dep_ids)
        rows = conn.execute(
            f"SELECT id, title, column_key, status FROM tasks WHERE id IN ({placeholders})",
            tuple(dep_ids),
        ).fetchall()
        by_id = {int(r["id"]): r for r in rows}
        blockers: list[dict] = []
        for dep_id in dep_ids:
            r = by_id.get(dep_id)
            if not r:
                continue
            if r["column_key"] != "done" and r["status"] != "done":
                blockers.append(
                    {
                        "id": int(r["id"]),
                        "title": r["title"],
                        "column_key": r["column_key"],
                        "status": r["status"],
                    }
                )
        return blockers

    def get_blocking_dependencies(self, task_id: int) -> list[dict]:
        with self.connect() as conn:
            return self._get_blocking_dependencies_conn(conn, task_id)

    def _serialize_task_conn(
        self, conn: sqlite3.Connection, row: sqlite3.Row, include_messages: bool = False
    ) -> dict:
        data = dict(row)
        data["id"] = int(data["id"])
        data["board_id"] = int(data.get("board_id") or 1)
        data["story_points"] = _clamp_story_points(data.get("story_points"))
        data["column_key"] = _normalize_column(data.get("column_key") or data.get("status"))
        data["priority"] = _normalize_priority(data.get("priority"))
        data["files_changed"] = _parse_str_list(data.get("files_changed"))
        dep_ids = _parse_int_list(data.get("depends_on"))
        data["depends_on"] = dep_ids
        subtasks = self._get_subtasks_for(conn, data["id"])
        data["subtasks"] = subtasks
        data["subtask_total"] = len(subtasks)
        data["subtask_done"] = sum(1 for s in subtasks if s["done"])
        data["subtask_in_progress"] = sum(1 for s in subtasks if s["status"] == "in_progress")
        data["review_round"] = int(data.get("review_round") or 0)
        data["deal_status"] = _normalize_deal_status(data.get("deal_status"))
        data["self_check"] = str(data.get("self_check") or "")
        data["review_focus"] = str(data.get("review_focus") or "")
        data["executor"] = _normalize_executor(data.get("executor"))
        data["board_seq"] = int(data.get("board_seq") or 0)
        data["ticket_key"] = f"#{data['board_seq']:02d}" if data["board_seq"] else f"#{data['id']}"
        data["model_tier"] = str(data.get("model_tier") or "")
        data["model_requested"] = str(data.get("model_requested") or "")
        data["model_resolved"] = str(data.get("model_resolved") or "")
        data["thinking_level"] = str(data.get("thinking_level") or "")
        data["executor_actual"] = str(data.get("executor_actual") or "")
        data["agy_run_state"] = str(data.get("agy_run_state") or "")
        active_title = str(data.get("active_subtask_title") or "")
        if not active_title:
            in_prog = next((s["title"] for s in subtasks if s["status"] == "in_progress"), "")
            active_title = in_prog
        data["active_subtask_title"] = active_title
        # References & artifacts (A-02) + project info via board (C-04).
        data["references"] = self._get_task_references(conn, data["id"])
        data["artifacts"] = self._get_task_artifacts(conn, data["id"])
        board_info = self._task_board_context(conn, data["board_id"])
        data["board_name"] = board_info["board_name"]
        data["board_phase"] = board_info["board_phase"]
        data["project_id"] = board_info["project_id"]
        data["project_name"] = board_info["project_name"]
        data["project"] = board_info["project"]
        # Done tasks never show a running spinner (C-09).
        if data["column_key"] == "done":
            data["agy_run_state"] = ""
            data["active_subtask_title"] = ""
        data["blocked_by"] = self._get_blocking_dependencies_conn(conn, data["id"], dep_ids)
        if include_messages:
            msgs = conn.execute(
                "SELECT id, sender, content, created_at FROM messages WHERE task_id = ? ORDER BY id ASC",
                (data["id"],),
            ).fetchall()
            data["messages"] = [dict(m) for m in msgs]
        return data

    def _board_summary_conn(self, conn: sqlite3.Connection, board_row: sqlite3.Row) -> dict:
        board = dict(board_row)
        board_id = int(board["id"])
        board["id"] = board_id
        board["wip_in_progress"] = int(board.get("wip_in_progress") if board.get("wip_in_progress") is not None else 3)
        board["wip_review"] = int(board.get("wip_review") if board.get("wip_review") is not None else 3)
        board["pinned"] = bool(board.get("pinned"))
        board["archived"] = bool(board.get("archived"))
        board["default_executor"] = _normalize_executor(board.get("default_executor"))
        board["agy_project_id"] = str(board.get("agy_project_id") or "")
        # Project relation (C-04): project_id, phase_label, project info.
        project_id = board.get("project_id")
        project = None
        if project_id is not None:
            prow = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (int(project_id),)
            ).fetchone()
            if prow is not None:
                project = {
                    "id": int(prow["id"]),
                    "name": str(prow["name"]),
                    "description": str(prow["description"] or ""),
                }
        board["project_id"] = int(project_id) if project_id is not None else None
        board["phase_label"] = str(board.get("phase_label") or "")
        board["project"] = project
        board["inbox_pending"] = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM events e JOIN tasks t ON t.id = e.task_id
                WHERE e.board_id = ? AND e.acked = 0
                """,
                (board_id,),
            ).fetchone()[0]
        )

        col_counts = {c: 0 for c in COLUMNS}
        col_sp = {c: 0 for c in COLUMNS}
        role_map: dict[str, dict[str, Any]] = {}
        total_sp = 0
        done_sp = 0
        total_tasks = 0

        rows = conn.execute(
            "SELECT column_key, status, story_points, assigned_agent, agy_run_state, updated_at FROM tasks WHERE board_id = ?",
            (board_id,),
        ).fetchall()
        max_task_updated = ""
        running_count = 0
        for r in rows:
            col = _normalize_column(r["column_key"] or r["status"])
            sp = _clamp_story_points(r["story_points"])
            role_key = str(r["assigned_agent"] or "").strip()
            col_counts[col] += 1
            col_sp[col] += sp
            total_sp += sp
            if col == "done":
                done_sp += sp
            elif str(r["agy_run_state"] or "").strip().upper() == "RUN_STATE_RUNNING":
                running_count += 1
            tu = str(r["updated_at"] or "")
            if tu > max_task_updated:
                max_task_updated = tu
            total_tasks += 1

            entry = role_map.setdefault(
                role_key,
                {"role": role_key, "total": 0, "done": 0, "in_progress": 0, "sp_total": 0, "sp_done": 0},
            )
            entry["total"] += 1
            entry["sp_total"] += sp
            if col == "done":
                entry["done"] += 1
                entry["sp_done"] += sp
            elif col == "in_progress":
                entry["in_progress"] += 1

        done_count = col_counts["done"]
        open_task_count = max(0, total_tasks - done_count)
        board_updated = str(board.get("updated_at") or "")
        last_activity_at = max(board_updated, max_task_updated) if (board_updated or max_task_updated) else ""
        is_archived = bool(board["archived"])
        is_completed = (not is_archived) and total_tasks > 0 and done_count == total_tasks
        lifecycle_state = "archived" if is_archived else ("completed" if is_completed else "active")

        role_breakdown = sorted(
            role_map.values(),
            key=lambda x: (-x["total"], x["role"] == "", x["role"]),
        )

        board.update(
            {
                "task_count": total_tasks,
                "done_count": done_count,
                "open_task_count": open_task_count,
                "running_count": running_count,
                "last_activity_at": last_activity_at,
                "is_completed": is_completed,
                "lifecycle_state": lifecycle_state,
                "story_points_total": total_sp,
                "story_points_done": done_sp,
                "column_counts": col_counts,
                "column_sp": col_sp,
                "role_breakdown": role_breakdown,
            }
        )
        return board

    def _has_dependency_cycle(
        self, conn: sqlite3.Connection, task_id: int, new_deps: list[int]
    ) -> bool:
        if task_id in new_deps:
            return True
        # Walk upstream from new_deps; if we ever reach task_id, there is a cycle.
        visited: set[int] = set()
        stack = list(new_deps)
        while stack:
            cur = stack.pop()
            if cur == task_id:
                return True
            if cur in visited:
                continue
            visited.add(cur)
            row = conn.execute("SELECT depends_on FROM tasks WHERE id = ?", (cur,)).fetchone()
            if row:
                for nxt in _parse_int_list(row["depends_on"]):
                    if nxt not in visited:
                        stack.append(nxt)
        return False

    # ------------------------------------------------------------------
    # Board Operations
    # ------------------------------------------------------------------

    def list_boards(
        self, include_archived: bool = True, project_id: int | str | None = None
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("COALESCE(archived, 0) = 0")
        if project_id is not None:
            if isinstance(project_id, str) and project_id.strip().lower() == "none":
                clauses.append("project_id IS NULL")
            else:
                clauses.append("project_id = ?")
                params.append(int(project_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM boards {where}",
                tuple(params),
            ).fetchall()
            boards = [self._board_summary_conn(conn, r) for r in rows]
        lifecycle_rank = {"active": 0, "completed": 1, "archived": 2}
        # Canonical recency sort: active before completed before archived, pinned first, newest activity first.
        boards.sort(
            key=lambda b: (
                1 if b["archived"] else 0,
                0 if b["pinned"] else 1,
                lifecycle_rank.get(b["lifecycle_state"], 2),
                "" if not b["last_activity_at"] else b["last_activity_at"],
            )
        )
        # Sort last_activity_at and id DESC within each (archived, pinned, lifecycle) bucket
        boards.sort(key=lambda b: (str(b.get("last_activity_at") or ""), int(b["id"])), reverse=True)
        boards.sort(
            key=lambda b: (
                1 if b["archived"] else 0,
                0 if b["pinned"] else 1,
                lifecycle_rank.get(b["lifecycle_state"], 2),
            )
        )
        return boards

    def get_default_board_id(self) -> int:
        boards = self.list_boards(include_archived=False)
        if not boards:
            return 1
        # Prefer most recently active non-empty active board; then any active board (excluding empty #1 if others exist); then newest board.
        non_empty_active = [b for b in boards if b["lifecycle_state"] == "active" and b["task_count"] > 0]
        if non_empty_active:
            return int(non_empty_active[0]["id"])
        active_other = [b for b in boards if b["lifecycle_state"] == "active" and int(b["id"]) != 1]
        if active_other:
            return int(active_other[0]["id"])
        return int(boards[0]["id"])

    def get_boards_summary(self) -> list[dict]:
        return self.list_boards(include_archived=True)

    def get_board(self, board_id: int, include_tasks: bool = True, sort: str = "updated") -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            if not row:
                return None
            board = self._board_summary_conn(conn, row)
            if include_tasks:
                order_sql = self._task_order_sql(sort)
                t_rows = conn.execute(
                    f"SELECT * FROM tasks WHERE board_id = ? {order_sql}",
                    (board_id,),
                ).fetchall()
                board["tasks"] = [
                    self._serialize_task_conn(conn, tr, include_messages=False) for tr in t_rows
                ]
            return board

    def create_board(
        self,
        name: str,
        goal: str = "",
        workspace_path: str = "",
        wip_in_progress: int = 3,
        wip_review: int = 3,
        default_executor: str = "auto",
        project_id: int | None = None,
        phase_label: str = "",
    ) -> dict:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Board name is required.")
        clean_phase = str(phase_label or "").strip()[:100]
        now = _now()
        wip_ip = max(0, int(wip_in_progress if wip_in_progress is not None else 3))
        wip_rev = max(0, int(wip_review if wip_review is not None else 3))
        pid = int(project_id) if project_id is not None else None
        with self.connect() as conn:
            if pid is not None:
                p_row = conn.execute("SELECT id FROM projects WHERE id = ?", (pid,)).fetchone()
                if not p_row:
                    raise ValueError(f"Project #{pid} not found.")
            cur = conn.execute(
                """
                INSERT INTO boards (name, goal, workspace_path, wip_in_progress, wip_review, default_executor, project_id, phase_label, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_name,
                    goal.strip(),
                    workspace_path.strip(),
                    wip_ip,
                    wip_rev,
                    _normalize_executor(default_executor),
                    pid,
                    clean_phase,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM boards WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._board_summary_conn(conn, row)

    def find_or_create_board(
        self,
        name: str,
        goal: str = "",
        workspace_path: str = "",
        wip_in_progress: int = 3,
        wip_review: int = 3,
    ) -> tuple[dict, bool]:
        """Find a board by name (case-insensitive, active first) or create it. Unarchives if matched board was archived."""
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Board name is required.")
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM boards
                WHERE LOWER(TRIM(name)) = LOWER(?)
                ORDER BY COALESCE(archived, 0) ASC, id ASC
                LIMIT 1
                """,
                (clean_name,),
            ).fetchone()
            if row:
                updates: dict[str, Any] = {}
                if bool(row["archived"]):
                    updates["archived"] = 0
                if (goal or "").strip() and not str(row["goal"] or "").strip():
                    updates["goal"] = goal.strip()
                if (workspace_path or "").strip() and not str(row["workspace_path"] or "").strip():
                    updates["workspace_path"] = workspace_path.strip()
                if updates:
                    updates["updated_at"] = _now()
                    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
                    conn.execute(
                        f"UPDATE boards SET {set_clause} WHERE id = ?",
                        tuple(list(updates.values()) + [int(row["id"])]),
                    )
                    row = conn.execute("SELECT * FROM boards WHERE id = ?", (int(row["id"]),)).fetchone()
                return self._board_summary_conn(conn, row), False
        created = self.create_board(
            name=clean_name,
            goal=goal,
            workspace_path=workspace_path,
            wip_in_progress=wip_in_progress,
            wip_review=wip_review,
        )
        return created, True

    def update_board(
        self,
        board_id: int,
        name: str | None = None,
        goal: str | None = None,
        workspace_path: str | None = None,
        wip_in_progress: int | None = None,
        wip_review: int | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        default_executor: str | None = None,
        agy_project_id: str | None = None,
        project_id: Any = ...,
        phase_label: str | None = None,
    ) -> dict:
        bid = int(board_id)
        if archived is True and bid == 1:
            return {"ok": False, "error": "Cannot archive default Main Board (#1)."}

        updates: dict[str, Any] = {}
        if name is not None:
            clean_name = str(name).strip()
            if not clean_name:
                return {"ok": False, "error": "Board name cannot be empty."}
            updates["name"] = clean_name
        if goal is not None:
            updates["goal"] = str(goal).strip()
        if workspace_path is not None:
            updates["workspace_path"] = str(workspace_path).strip()
        if wip_in_progress is not None:
            updates["wip_in_progress"] = max(0, int(wip_in_progress))
        if wip_review is not None:
            updates["wip_review"] = max(0, int(wip_review))
        if default_executor is not None:
            updates["default_executor"] = _normalize_executor(default_executor)
        if agy_project_id is not None:
            updates["agy_project_id"] = str(agy_project_id).strip()
        if phase_label is not None:
            updates["phase_label"] = str(phase_label).strip()[:100]
        if project_id is not ...:
            if project_id is None or project_id == "" or str(project_id).strip().lower() == "none":
                updates["project_id"] = None
            else:
                updates["project_id"] = int(project_id)
        if pinned is not None:
            updates["pinned"] = 1 if bool(pinned) else 0
        if archived is not None:
            updates["archived"] = 1 if bool(archived) else 0
            if bool(archived):
                updates["pinned"] = 0

        with self.connect() as conn:
            row = conn.execute("SELECT * FROM boards WHERE id = ?", (bid,)).fetchone()
            if not row:
                return {"ok": False, "error": f"Board #{bid} not found."}
            if "project_id" in updates and updates["project_id"] is not None:
                p_row = conn.execute("SELECT id FROM projects WHERE id = ?", (updates["project_id"],)).fetchone()
                if not p_row:
                    return {"ok": False, "error": f"Project #{updates['project_id']} not found."}
            if updates:
                updates["updated_at"] = _now()
                set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
                conn.execute(
                    f"UPDATE boards SET {set_clause} WHERE id = ?",
                    tuple(list(updates.values()) + [bid]),
                )
                self._touch_project(conn, int(row["project_id"]) if row["project_id"] is not None else None, updates["updated_at"])
                if "project_id" in updates and updates["project_id"] is not None:
                    self._touch_project(conn, int(updates["project_id"]), updates["updated_at"])
            updated = conn.execute("SELECT * FROM boards WHERE id = ?", (bid,)).fetchone()
            return {"ok": True, "board": self._board_summary_conn(conn, updated)}

    def delete_board(self, board_id: int, force: bool = False) -> dict:
        bid = int(board_id)
        if bid == 1:
            return {"ok": False, "error": "Cannot delete default Main Board (#1)."}
        with self.connect() as conn:
            row = conn.execute("SELECT id, name FROM boards WHERE id = ?", (bid,)).fetchone()
            if not row:
                return {"ok": False, "error": f"Board #{bid} not found."}
            task_cnt = conn.execute("SELECT COUNT(*) FROM tasks WHERE board_id = ?", (bid,)).fetchone()[0]
            if task_cnt > 0 and not force:
                return {
                    "ok": False,
                    "error": (
                        f"Board '{row['name']}' still has {task_cnt} task(s). "
                        f"Remove them first or pass force=True."
                    ),
                    "task_count": int(task_cnt),
                }
            if task_cnt > 0 and force:
                conn.execute("DELETE FROM tasks WHERE board_id = ?", (bid,))
            conn.execute("DELETE FROM boards WHERE id = ?", (bid,))
            return {"ok": True, "deleted_board_id": bid, "deleted_tasks": int(task_cnt) if force else 0}

    # ------------------------------------------------------------------
    # Task Operations
    # ------------------------------------------------------------------

    def get_task_counts(self, board_id: int | None = None) -> dict[str, int]:
        counts = {
            "pending": 0,
            "in_progress": 0,
            "needs_review": 0,
            "changes_requested": 0,
            "done": 0,
            "total": 0,
        }
        with self.connect() as conn:
            if board_id is not None:
                rows = conn.execute(
                    "SELECT status, COUNT(*) as cnt FROM tasks WHERE board_id = ? GROUP BY status",
                    (int(board_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT status, COUNT(*) as cnt FROM tasks GROUP BY status"
                ).fetchall()
        for r in rows:
            if r["status"] in counts:
                counts[r["status"]] = int(r["cnt"])
            counts["total"] += int(r["cnt"])
        return counts

    def create_task(
        self,
        title: str,
        instructions: str,
        workspace_path: str = "",
        acceptance_criteria: str = "",
        priority: str = "normal",
        board_id: int = 1,
        column: str = "planned",
        feature_tag: str = "",
        story_points: int = 0,
        assigned_agent: str = "",
        subtasks: list[str] | list[dict] | None = None,
        depends_on: list[int] | None = None,
        notes_md: str = "",
        board_name: str = "",
        board_goal: str = "",
        executor: str = "auto",
    ) -> dict:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Task title is required.")
        col = _normalize_column(column)
        status = COLUMN_TO_STATUS[col]
        prio = _normalize_priority(priority)
        sp = _clamp_story_points(story_points)
        deps = _parse_int_list(depends_on)
        now = _now()
        bid = int(board_id or 1)
        clean_board_name = (board_name or "").strip()
        if clean_board_name and bid == 1:
            resolved_board, _created = self.find_or_create_board(
                name=clean_board_name,
                goal=board_goal,
                workspace_path=workspace_path,
            )
            bid = int(resolved_board["id"])

        with self.connect() as conn:
            b_row = conn.execute("SELECT id FROM boards WHERE id = ?", (bid,)).fetchone()
            if not b_row:
                raise ValueError(f"Board #{bid} not found.")
            cur = conn.execute(
                """
                INSERT INTO tasks (
                    title, instructions, workspace_path, acceptance_criteria,
                    priority, status, board_id, column_key, feature_tag,
                    story_points, assigned_agent, depends_on, notes_md,
                    executor, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_title,
                    instructions or "",
                    workspace_path or "",
                    acceptance_criteria or "",
                    prio,
                    status,
                    bid,
                    col,
                    (feature_tag or "").strip(),
                    sp,
                    (assigned_agent or "").strip(),
                    json.dumps(deps),
                    notes_md or "",
                    _normalize_executor(executor),
                    now,
                    now,
                ),
            )
            task_id = int(cur.lastrowid)
            seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(board_seq), 0) FROM tasks WHERE board_id = ?", (bid,)
                ).fetchone()[0]
            ) + 1
            conn.execute("UPDATE tasks SET board_seq = ? WHERE id = ?", (seq, task_id))
            if subtasks:
                for idx, item in enumerate(subtasks):
                    if isinstance(item, dict):
                        st_title = str(item.get("title", "")).strip()
                        st_status = _normalize_subtask_status(
                            item.get("status"), fallback_done=bool(item.get("done"))
                        )
                        st_done = 1 if st_status == "done" else 0
                    else:
                        st_title = str(item).strip()
                        st_done = 0
                        st_status = "pending"
                    if st_title:
                        conn.execute(
                            """
                            INSERT INTO subtasks (task_id, title, done, status, position, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (task_id, st_title, st_done, st_status, idx, now, now),
                        )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            self._touch_board_and_project(conn, int(row["board_id"] or 1), now)
            return self._serialize_task_conn(conn, row, include_messages=True)

    def _task_order_sql(self, sort: str = "updated", prefix: str = "") -> str:
        s = str(sort or "updated").strip().lower()
        p = f"{prefix}." if prefix else ""
        if s == "priority":
            return (
                f"ORDER BY CASE LOWER({p}priority) "
                "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END ASC, "
                f"{p}updated_at DESC, {p}id DESC"
            )
        if s == "id":
            return f"ORDER BY {p}id DESC"
        return f"ORDER BY {p}updated_at DESC, {p}id DESC"

    def count_tasks(
        self,
        status: str = "all",
        board_id: int | None = None,
        feature_tag: str = "",
        priority: str = "",
        project_id: int | None = None,
    ) -> int:
        clauses: list[str] = []
        params: list[Any] = []
        st = (status or "all").strip().lower()
        if st != "all":
            if st in COLUMNS:
                clauses.append("t.column_key = ?")
                params.append(st)
            else:
                clauses.append("t.status = ?")
                params.append(st)
        if board_id is not None:
            clauses.append("t.board_id = ?")
            params.append(int(board_id))
        if project_id is not None:
            clauses.append("b.project_id = ?")
            params.append(int(project_id))
        if (feature_tag or "").strip():
            clauses.append("LOWER(t.feature_tag) = LOWER(?)")
            params.append(feature_tag.strip())
        if (priority or "").strip():
            clauses.append("LOWER(t.priority) = LOWER(?)")
            params.append(priority.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            return int(
                conn.execute(
                    f"SELECT COUNT(*) FROM tasks t LEFT JOIN boards b ON b.id = t.board_id {where}",
                    tuple(params),
                ).fetchone()[0]
            )

    def list_tasks(
        self,
        status: str = "all",
        board_id: int | None = None,
        feature_tag: str = "",
        priority: str = "",
        limit: int = 30,
        include_messages: bool = False,
        project_id: int | None = None,
        sort: str = "updated",
    ) -> list[dict]:
        limit = max(1, min(int(limit or 30), 200))
        clauses: list[str] = []
        params: list[Any] = []

        st = (status or "all").strip().lower()
        if st != "all":
            if st in COLUMNS:
                clauses.append("t.column_key = ?")
                params.append(st)
            else:
                clauses.append("t.status = ?")
                params.append(st)
        if board_id is not None:
            clauses.append("t.board_id = ?")
            params.append(int(board_id))
        if project_id is not None:
            clauses.append("b.project_id = ?")
            params.append(int(project_id))
        if (feature_tag or "").strip():
            clauses.append("LOWER(t.feature_tag) = LOWER(?)")
            params.append(feature_tag.strip())
        if (priority or "").strip():
            clauses.append("LOWER(t.priority) = LOWER(?)")
            params.append(priority.strip())

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = self._task_order_sql(sort, prefix="t")
        sql = f"SELECT t.* FROM tasks t LEFT JOIN boards b ON b.id = t.board_id {where} {order_sql} LIMIT ?"
        params.append(limit)

        with self.connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [
                self._serialize_task_conn(conn, r, include_messages=include_messages)
                for r in rows
            ]

    def get_task(self, task_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return None
            return self._serialize_task_conn(conn, row, include_messages=True)

    def delete_task(self, task_id: int) -> bool:
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT board_id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (int(task_id),))
            if cur.rowcount > 0 and row is not None:
                self._touch_board_and_project(conn, int(row["board_id"] or 1), now)
            return cur.rowcount > 0

    def claim_next_task(
        self, board_id: int | None = None, assigned_agent: str = ""
    ) -> dict | None:
        now = _now()
        agent = (assigned_agent or "").strip()
        with self.connect() as conn:
            clauses = [
                "status IN ('changes_requested', 'pending')",
                "column_key != 'backlog'",
            ]
            params: list[Any] = []
            if board_id is not None:
                clauses.append("board_id = ?")
                params.append(int(board_id))
            if agent:
                clauses.append("(assigned_agent = ? OR assigned_agent = '')")
                params.append(agent)

            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE {' AND '.join(clauses)}
                ORDER BY
                    CASE status WHEN 'changes_requested' THEN 0 ELSE 1 END,
                    CASE WHEN assigned_agent = ? AND ? != '' THEN 0 ELSE 1 END,
                    CASE priority
                        WHEN 'critical' THEN 0
                        WHEN 'high' THEN 1
                        WHEN 'normal' THEN 2
                        ELSE 3
                    END,
                    id ASC
                """,
                tuple(params + [agent, agent]),
            ).fetchall()

            chosen = None
            for r in rows:
                blockers = self._get_blocking_dependencies_conn(conn, int(r["id"]))
                if not blockers:
                    chosen = r
                    break

            if not chosen:
                return None

            task_id = int(chosen["id"])
            if agent and not (chosen["assigned_agent"] or "").strip():
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'in_progress', column_key = 'in_progress',
                        assigned_agent = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (agent, now, task_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'in_progress', column_key = 'in_progress', updated_at = ?
                    WHERE id = ?
                    """,
                    (now, task_id),
                )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._serialize_task_conn(conn, updated, include_messages=True)

    def move_task(self, task_id: int, column: str, force: bool = False) -> dict:
        target = str(column or "").strip().lower()
        if target not in COLUMNS:
            return {
                "ok": False,
                "error": f"Invalid column '{column}'. Must be one of: {', '.join(COLUMNS)}.",
            }
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}

            current_col = _normalize_column(row["column_key"] or row["status"])
            board_id = int(row["board_id"] or 1)
            board = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()

            if target != current_col:
                # Gate 1: dependency check when starting/reviewing/finishing.
                if target in ("in_progress", "review", "done") and not force:
                    blockers = self._get_blocking_dependencies_conn(conn, int(task_id))
                    if blockers:
                        blocker_desc = ", ".join(
                            f"#{b['id']} ({b['title']})" for b in blockers
                        )
                        return {
                            "ok": False,
                            "error": (
                                f"Task #{task_id} is blocked by incomplete dependencies: "
                                f"{blocker_desc}. Complete them first or pass force=True."
                            ),
                            "blocked_by": blockers,
                        }

                # Gate 2: subtask completion gate on moving to done.
                if target == "done" and not force:
                    subtasks = self._get_subtasks_for(conn, int(task_id))
                    if subtasks:
                        done_cnt = sum(1 for s in subtasks if s["done"])
                        if done_cnt < len(subtasks):
                            remaining = len(subtasks) - done_cnt
                            return {
                                "ok": False,
                                "error": (
                                    f"Cannot move Task #{task_id} to done: "
                                    f"{remaining} incomplete subtask(s) remain "
                                    f"({done_cnt}/{len(subtasks)} done). Complete them or pass force=True."
                                ),
                                "subtask_done": done_cnt,
                                "subtask_total": len(subtasks),
                            }

                # Gate 3: WIP limit check for in_progress and review.
                if board and not force:
                    if target == "in_progress":
                        wip_limit = int(board["wip_in_progress"] or 0)
                        if wip_limit > 0:
                            cur_cnt = conn.execute(
                                "SELECT COUNT(*) FROM tasks WHERE board_id = ? AND column_key = 'in_progress' AND id != ?",
                                (board_id, int(task_id)),
                            ).fetchone()[0]
                            if cur_cnt >= wip_limit:
                                return {
                                    "ok": False,
                                    "error": (
                                        f"WIP limit reached for 'in_progress' ({cur_cnt}/{wip_limit}) "
                                        f"on board '{board['name']}'. Finish or move an item, or pass force=True."
                                    ),
                                    "wip_limit": wip_limit,
                                    "wip_current": int(cur_cnt),
                                }
                    elif target == "review":
                        wip_limit = int(board["wip_review"] or 0)
                        if wip_limit > 0:
                            cur_cnt = conn.execute(
                                "SELECT COUNT(*) FROM tasks WHERE board_id = ? AND column_key = 'review' AND id != ?",
                                (board_id, int(task_id)),
                            ).fetchone()[0]
                            if cur_cnt >= wip_limit:
                                return {
                                    "ok": False,
                                    "error": (
                                        f"WIP limit reached for 'review' ({cur_cnt}/{wip_limit}) "
                                        f"on board '{board['name']}'. Review an item, or pass force=True."
                                    ),
                                    "wip_limit": wip_limit,
                                    "wip_current": int(cur_cnt),
                                }

            new_status = COLUMN_TO_STATUS[target]
            if target == "done":
                conn.execute(
                    "UPDATE tasks SET column_key = ?, status = ?, agy_run_state = '', active_subtask_title = '', updated_at = ? WHERE id = ?",
                    (target, new_status, now, int(task_id)),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET column_key = ?, status = ?, updated_at = ? WHERE id = ?",
                    (target, new_status, now, int(task_id)),
                )
            self._touch_task_chain(conn, int(task_id), now)
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {"ok": True, "task": self._serialize_task_conn(conn, updated, include_messages=True)}

    def add_subtasks(self, task_id: int, subtasks: list[str] | list[dict]) -> dict:
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            max_pos = conn.execute(
                "SELECT COALESCE(MAX(position), -1) FROM subtasks WHERE task_id = ?",
                (int(task_id),),
            ).fetchone()[0]
            pos = int(max_pos) + 1
            added = 0
            for item in subtasks or []:
                if isinstance(item, dict):
                    st_title = str(item.get("title", "")).strip()
                    st_status = _normalize_subtask_status(
                        item.get("status"), fallback_done=bool(item.get("done"))
                    )
                    st_done = 1 if st_status == "done" else 0
                else:
                    st_title = str(item).strip()
                    st_done = 0
                    st_status = "pending"
                if not st_title:
                    continue
                conn.execute(
                    """
                    INSERT INTO subtasks (task_id, title, done, status, position, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (int(task_id), st_title, st_done, st_status, pos, now, now),
                )
                pos += 1
                added += 1
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now, int(task_id)))
            self._touch_task_chain(conn, int(task_id), now)
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {
                "ok": True,
                "added": added,
                "task": self._serialize_task_conn(conn, updated, include_messages=True),
            }

    def toggle_subtask(
        self,
        subtask_id: int,
        done: bool | None = None,
        title: str | None = None,
        status: str | None = None,
    ) -> dict:
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM subtasks WHERE id = ?", (int(subtask_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Subtask #{subtask_id} not found."}

            if status is not None and str(status).strip():
                new_status = _normalize_subtask_status(status, fallback_done=bool(row["done"]))
            elif done is not None:
                new_status = "done" if done else "pending"
            else:
                new_status = "pending" if row["done"] else "done"

            new_done = 1 if new_status == "done" else 0
            new_title = row["title"] if title is None else (str(title).strip() or row["title"])
            conn.execute(
                "UPDATE subtasks SET done = ?, status = ?, title = ?, updated_at = ? WHERE id = ?",
                (new_done, new_status, new_title, now, int(subtask_id)),
            )
            task_id = int(row["task_id"])

            # Keep parent task's active_subtask_title synced to live in_progress work.
            if new_status == "in_progress":
                active_title = new_title
            else:
                active_row = conn.execute(
                    "SELECT title FROM subtasks WHERE task_id = ? AND status = 'in_progress' ORDER BY updated_at DESC, id DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                active_title = str(active_row["title"]) if active_row else ""

            conn.execute(
                "UPDATE tasks SET active_subtask_title = ?, updated_at = ? WHERE id = ?",
                (active_title, now, task_id),
            )
            self._touch_board_and_project(conn, int(conn.execute("SELECT board_id FROM tasks WHERE id = ?", (task_id,)).fetchone()[0] or 1), now)
            st_row = conn.execute("SELECT * FROM subtasks WHERE id = ?", (int(subtask_id),)).fetchone()
            t_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return {
                "ok": True,
                "subtask": {
                    "id": int(st_row["id"]),
                    "task_id": task_id,
                    "title": st_row["title"],
                    "done": bool(st_row["done"]),
                    "status": _normalize_subtask_status(st_row["status"], fallback_done=bool(st_row["done"])),
                    "position": int(st_row["position"] or 0),
                    "created_at": st_row["created_at"],
                    "updated_at": st_row["updated_at"],
                },
                "task": self._serialize_task_conn(conn, t_row, include_messages=True),
            }

    def delete_subtask(self, subtask_id: int) -> dict:
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT task_id FROM subtasks WHERE id = ?", (int(subtask_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Subtask #{subtask_id} not found."}
            task_id = int(row["task_id"])
            conn.execute("DELETE FROM subtasks WHERE id = ?", (int(subtask_id),))
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now, task_id))
            self._touch_task_chain(conn, task_id, now)
            t_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return {
                "ok": True,
                "task_id": task_id,
                "task": self._serialize_task_conn(conn, t_row, include_messages=True) if t_row else None,
            }

    def set_dependencies(self, task_id: int, depends_on: list[int] | str) -> dict:
        deps = _parse_int_list(depends_on)
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            if self._has_dependency_cycle(conn, int(task_id), deps):
                return {
                    "ok": False,
                    "error": f"Dependency cycle detected for Task #{task_id} with {deps}.",
                }
            conn.execute(
                "UPDATE tasks SET depends_on = ?, updated_at = ? WHERE id = ?",
                (json.dumps(deps), now, int(task_id)),
            )
            self._touch_task_chain(conn, int(task_id), now)
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {"ok": True, "task": self._serialize_task_conn(conn, updated, include_messages=True)}

    def update_notes(self, task_id: int, notes_md: str) -> dict:
        return self.update_meta(task_id, notes_md=notes_md or "")

    def update_meta(
        self,
        task_id: int,
        *,
        feature_tag: str | None = None,
        story_points: int | None = None,
        assigned_agent: str | None = None,
        priority: str | None = None,
        title: str | None = None,
        instructions: str | None = None,
        workspace_path: str | None = None,
        acceptance_criteria: str | None = None,
        board_id: int | None = None,
        notes_md: str | None = None,
        depends_on: list[int] | str | None = None,
        agy_conversation_id: str | None = None,
        agy_run_state: str | None = None,
        review_round: int | None = None,
        deal_status: str | None = None,
        self_check: str | None = None,
        review_focus: str | None = None,
        active_subtask_title: str | None = None,
        executor: str | None = None,
        model_tier: str | None = None,
    ) -> dict:
        updates: dict[str, Any] = {}
        if feature_tag is not None:
            updates["feature_tag"] = str(feature_tag).strip()
        if story_points is not None:
            updates["story_points"] = _clamp_story_points(story_points)
        if assigned_agent is not None:
            updates["assigned_agent"] = str(assigned_agent).strip()
        if priority is not None:
            updates["priority"] = _normalize_priority(priority)
        if title is not None and str(title).strip():
            updates["title"] = str(title).strip()
        if instructions is not None:
            updates["instructions"] = str(instructions)
        if workspace_path is not None:
            updates["workspace_path"] = str(workspace_path).strip()
        if acceptance_criteria is not None:
            updates["acceptance_criteria"] = str(acceptance_criteria)
        if board_id is not None:
            updates["board_id"] = int(board_id)
        if notes_md is not None:
            updates["notes_md"] = str(notes_md)
        if agy_conversation_id is not None:
            updates["agy_conversation_id"] = str(agy_conversation_id).strip()
        if agy_run_state is not None:
            updates["agy_run_state"] = str(agy_run_state).strip()
        if review_round is not None:
            updates["review_round"] = max(0, int(review_round))
        if deal_status is not None:
            updates["deal_status"] = _normalize_deal_status(deal_status)
        if self_check is not None:
            updates["self_check"] = str(self_check)
        if review_focus is not None:
            updates["review_focus"] = str(review_focus)
        if active_subtask_title is not None:
            updates["active_subtask_title"] = str(active_subtask_title)
        if executor is not None:
            updates["executor"] = _normalize_executor(executor)
        if model_tier is not None:
            updates["model_tier"] = str(model_tier).strip()

        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT id, board_id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            if "board_id" in updates and int(updates["board_id"]) != int(row["board_id"] or 1):
                if conn.execute("SELECT 1 FROM boards WHERE id = ?", (int(updates["board_id"]),)).fetchone() is None:
                    return {"ok": False, "error": f"Board #{updates['board_id']} not found."}
                updates["board_seq"] = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(board_seq), 0) FROM tasks WHERE board_id = ?",
                        (int(updates["board_id"]),),
                    ).fetchone()[0]
                ) + 1
            if depends_on is not None:
                deps = _parse_int_list(depends_on)
                if self._has_dependency_cycle(conn, int(task_id), deps):
                    return {
                        "ok": False,
                        "error": f"Dependency cycle detected for Task #{task_id} with {deps}.",
                    }
                updates["depends_on"] = json.dumps(deps)

            if updates:
                updates["updated_at"] = now
                set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
                params = list(updates.values()) + [int(task_id)]
                conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = ?", tuple(params))
                old_bid = int(row["board_id"] or 1)
                new_bid = int(updates.get("board_id", old_bid))
                self._touch_board_and_project(conn, old_bid, now)
                if new_bid != old_bid:
                    self._touch_board_and_project(conn, new_bid, now)

            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {"ok": True, "task": self._serialize_task_conn(conn, updated, include_messages=True)}

    def submit_report(
        self,
        task_id: int,
        summary: str,
        files_changed: list[str] | None = None,
        verification_result: str = "",
        diff_snippet: str = "",
        questions: str = "",
        self_check: str = "",
        review_focus: str = "",
    ) -> dict:
        now = _now()
        bounded_diff = (diff_snippet or "")[:6000]
        clean_self_check = (self_check or "").strip()
        clean_review_focus = (review_focus or "").strip()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, review_round FROM tasks WHERE id = ?", (int(task_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            next_round = max(int(row["review_round"] or 0), 1)
            meta = conn.execute(
                "SELECT assigned_agent, notes_md, executor, board_id, title FROM tasks WHERE id = ?",
                (int(task_id),),
            ).fetchone()
            missing = evaluate_report_gate(
                meta["assigned_agent"],
                summary=summary,
                verification_result=verification_result,
                files_changed=files_changed,
                self_check=clean_self_check,
                notes_md=str(meta["notes_md"] or ""),
            )
            if missing:
                return {
                    "ok": False,
                    "error": (
                        f"Evidence gate: laporan Task #{task_id} belum memenuhi syarat bukti. "
                        "Lengkapi lalu panggil submit_report lagi."
                    ),
                    "missing": missing,
                }
            conn.execute(
                """
                UPDATE tasks
                SET status = 'needs_review',
                    column_key = 'review',
                    summary = ?,
                    files_changed = ?,
                    verification_result = ?,
                    diff_snippet = ?,
                    self_check = ?,
                    review_focus = ?,
                    deal_status = 'awaiting_review',
                    review_round = ?,
                    active_subtask_title = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    summary,
                    json.dumps(files_changed or []),
                    verification_result,
                    bounded_diff,
                    clean_self_check,
                    clean_review_focus,
                    next_round,
                    now,
                    int(task_id),
                ),
            )
            msg_parts = []
            if clean_self_check:
                msg_parts.append(f"Self-check: {clean_self_check}")
            if clean_review_focus:
                msg_parts.append(f"Fokus review: {clean_review_focus}")
            if (questions or "").strip():
                msg_parts.append(questions.strip())
            if msg_parts:
                conn.execute(
                    "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, 'antigravity', ?, ?)",
                    (int(task_id), "\n".join(msg_parts), now),
                )
            if _normalize_executor(meta["executor"]) != "gemini":
                role_label = (meta["assigned_agent"] or "umum").strip() or "umum"
                self._add_event_conn(
                    conn,
                    "report_submitted",
                    int(task_id),
                    int(meta["board_id"] or 1),
                    f"Task #{task_id} [{role_label}] '{meta['title']}' menunggu review Gemini (ronde {next_round}).",
                )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {"ok": True, "task": self._serialize_task_conn(conn, updated, include_messages=True)}

    def submit_review(
        self,
        task_id: int,
        verdict: str,
        feedback: str = "",
        force: bool = False,
        revision_subtasks: list[str] | None = None,
        sender: str = "gemini",
    ) -> dict:
        clean_verdict = (verdict or "").strip().lower()
        if clean_verdict not in ("approved", "changes_requested"):
            return {"ok": False, "error": "Verdict must be 'approved' or 'changes_requested'."}
        now = _now()
        new_status = "done" if clean_verdict == "approved" else "changes_requested"
        new_col = "done" if clean_verdict == "approved" else "in_progress"
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, review_round FROM tasks WHERE id = ?", (int(task_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}

            if clean_verdict == "approved" and not force:
                subtasks = self._get_subtasks_for(conn, int(task_id))
                if subtasks:
                    done_cnt = sum(1 for s in subtasks if s["done"])
                    if done_cnt < len(subtasks):
                        remaining = len(subtasks) - done_cnt
                        return {
                            "ok": False,
                            "error": (
                                f"Cannot approve Task #{task_id} to done: "
                                f"{remaining} incomplete subtask(s) remain ({done_cnt}/{len(subtasks)} done). "
                                f"Complete subtasks or pass force=True."
                            ),
                            "subtask_done": done_cnt,
                            "subtask_total": len(subtasks),
                        }

            if clean_verdict == "approved" and not force:
                has_report = conn.execute(
                    "SELECT summary FROM tasks WHERE id = ?", (int(task_id),)
                ).fetchone()[0]
                if not str(has_report or "").strip():
                    return {
                        "ok": False,
                        "error": (
                            f"Cannot approve Task #{task_id}: belum ada laporan eksekutor (submit_report). "
                            "Tunggu laporan, atau pindahkan manual ke Done, atau pass force=True."
                        ),
                    }

            cur_round = int(row["review_round"] or 0)
            if clean_verdict == "changes_requested":
                next_round = cur_round + 1
                new_deal = "revising"
                added_revisions = 0
                if revision_subtasks:
                    max_pos = conn.execute(
                        "SELECT COALESCE(MAX(position), -1) FROM subtasks WHERE task_id = ?",
                        (int(task_id),),
                    ).fetchone()[0]
                    pos = int(max_pos) + 1
                    prefix = f"[R{next_round}] "
                    for item in revision_subtasks:
                        st_title = str(item).strip()
                        if not st_title:
                            continue
                        if not re.match(r"^\[R\d+\]\s*", st_title, re.IGNORECASE):
                            st_title = prefix + st_title
                        conn.execute(
                            """
                            INSERT INTO subtasks (task_id, title, done, status, position, created_at, updated_at)
                            VALUES (?, ?, 0, 'pending', ?, ?, ?)
                            """,
                            (int(task_id), st_title, pos, now, now),
                        )
                        pos += 1
                        added_revisions += 1
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?,
                        column_key = ?,
                        review_feedback = ?,
                        review_round = ?,
                        deal_status = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (new_status, new_col, feedback or "", next_round, new_deal, now, int(task_id)),
                )
            else:
                next_round = max(cur_round, 1)
                new_deal = "final_deal"
                added_revisions = 0
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?,
                        column_key = ?,
                        review_feedback = ?,
                        review_round = ?,
                        deal_status = ?,
                        agy_run_state = '',
                        active_subtask_title = '',
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (new_status, new_col, feedback or "", next_round, new_deal, now, int(task_id)),
                )

            if (feedback or "").strip():
                clean_sender = str(sender or "gemini").strip().lower() or "gemini"
                tag = f"[FINAL DEAL / APPROVED]" if clean_verdict == "approved" else f"[CHANGES REQUESTED R{next_round}]"
                conn.execute(
                    "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, ?, ?, ?)",
                    (int(task_id), clean_sender, f"{tag} {feedback.strip()}", now),
                )
            self._touch_task_chain(conn, int(task_id), now)
            conn.execute("UPDATE events SET acked = 1 WHERE task_id = ? AND acked = 0", (int(task_id),))
            if clean_verdict == "approved":
                b_id = int(conn.execute("SELECT board_id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()[0] or 1)
                remaining = conn.execute(
                    "SELECT COUNT(*) FROM tasks WHERE board_id = ? AND column_key != 'done'", (b_id,)
                ).fetchone()[0]
                if int(remaining) == 0:
                    self._add_event_conn(
                        conn,
                        "board_complete",
                        int(task_id),
                        b_id,
                        "Semua task di board ini sudah Final Deal. Susun laporan akhir untuk pengguna.",
                    )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {
                "ok": True,
                "review_round": next_round,
                "deal_status": new_deal,
                "revision_subtasks_added": added_revisions,
                "task": self._serialize_task_conn(conn, updated, include_messages=True),
            }

    def confirm_final_deal(self, task_id: int, actor: str = "antigravity", note: str = "") -> dict:
        now = _now()
        clean_actor = str(actor or "antigravity").strip().lower()
        if clean_actor not in ("gemini", "antigravity"):
            clean_actor = "antigravity"
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            conn.execute(
                """
                UPDATE tasks
                SET deal_status = 'final_deal',
                    agy_run_state = '',
                    active_subtask_title = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (now, int(task_id)),
            )
            msg = f"[FINAL DEAL CONFIRMED] {(note or 'Seluruh kriteria sudah disepakati dan selesai.').strip()}"
            conn.execute(
                "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, ?, ?, ?)",
                (int(task_id), clean_actor, msg, now),
            )
            self._touch_task_chain(conn, int(task_id), now)
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return {"ok": True, "task": self._serialize_task_conn(conn, updated, include_messages=True)}

    def post_message(self, task_id: int, sender: str, content: str) -> dict:
        now = _now()
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"Task #{task_id} not found."}
            conn.execute(
                "INSERT INTO messages (task_id, sender, content, created_at) VALUES (?, ?, ?, ?)",
                (int(task_id), sender, (content or "").strip(), now),
            )
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now, int(task_id)))
            self._touch_task_chain(conn, int(task_id), now)
            t_meta = conn.execute(
                "SELECT board_id, title, assigned_agent FROM tasks WHERE id = ?", (int(task_id),)
            ).fetchone()
            if str(sender).strip().lower() == "antigravity":
                snippet = (content or "").strip().replace("\n", " ")[:160]
                self._add_event_conn(
                    conn,
                    "executor_message",
                    int(task_id),
                    int(t_meta["board_id"] or 1),
                    f"Task #{task_id} '{t_meta['title']}': eksekutor berkata: {snippet}",
                )
            elif str(sender).strip().lower() == "gemini":
                conn.execute(
                    "UPDATE events SET acked = 1 WHERE task_id = ? AND acked = 0 AND kind = 'executor_message'",
                    (int(task_id),),
                )
        return {"ok": True, "task_id": int(task_id), "sender": sender, "created_at": now}

    # ------------------------------------------------------------------
    # Orchestrator Inbox (events the executor produced that Gemini must act on)
    # ------------------------------------------------------------------

    def _add_event_conn(
        self, conn: sqlite3.Connection, kind: str, task_id: int, board_id: int, summary: str
    ) -> None:
        dup = conn.execute(
            "SELECT 1 FROM events WHERE task_id = ? AND kind = ? AND acked = 0 AND summary = ? LIMIT 1",
            (int(task_id), kind, summary),
        ).fetchone()
        if dup:
            return
        conn.execute(
            "INSERT INTO events (board_id, task_id, kind, summary, acked, created_at) VALUES (?, ?, ?, ?, 0, ?)",
            (int(board_id or 1), int(task_id), kind, summary, _now()),
        )

    def add_event(self, kind: str, task_id: int, summary: str, board_id: int | None = None) -> None:
        with self.connect() as conn:
            if board_id is None:
                row = conn.execute("SELECT board_id FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
                if not row:
                    return
                board_id = int(row[0] or 1)
            self._add_event_conn(conn, kind, int(task_id), int(board_id), summary)

    def pending_events(self, board_id: int | None = None, limit: int = 8) -> dict:
        clauses = ["e.acked = 0"]
        params: list[Any] = []
        if board_id is not None:
            clauses.append("e.board_id = ?")
            params.append(int(board_id))
        where = " AND ".join(clauses)
        with self.connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM events e JOIN tasks t ON t.id = e.task_id WHERE {where}",
                tuple(params),
            ).fetchone()[0]
            rows = conn.execute(
                f"""
                SELECT e.id, e.task_id, e.board_id, e.kind, e.summary, e.created_at,
                       t.title, t.assigned_agent, t.column_key
                FROM events e JOIN tasks t ON t.id = e.task_id
                WHERE {where}
                ORDER BY e.id ASC LIMIT ?
                """,
                tuple(params + [max(1, min(int(limit), 30))]),
            ).fetchall()
        return {"count": int(total), "items": [dict(r) for r in rows]}

    def ack_events(self, task_id: int | None = None, board_id: int | None = None) -> int:
        clauses = ["acked = 0"]
        params: list[Any] = []
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(int(task_id))
        if board_id is not None:
            clauses.append("board_id = ?")
            params.append(int(board_id))
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE events SET acked = 1 WHERE {' AND '.join(clauses)}", tuple(params))
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Communication & MCP Activity Logs (Gemini <-> Relay <-> AGY)
    # ------------------------------------------------------------------

    def log_comm(
        self,
        source: str,
        action: str,
        *,
        status: str = "ok",
        detail: str = "",
        task_id: int | None = None,
        board_id: int | None = None,
    ) -> None:
        clean_src = str(source or "relay").strip().lower()
        clean_st = str(status or "ok").strip().lower()
        if clean_st not in ("ok", "error", "rejected", "warn"):
            clean_st = "ok"
        now = _now()
        try:
            with self.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO comm_logs (source, action, task_id, board_id, status, detail, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_src[:32],
                        str(action or "")[:64],
                        int(task_id) if task_id else None,
                        int(board_id) if board_id else None,
                        clean_st,
                        str(detail or "")[:400],
                        now,
                    ),
                )
                conn.execute(
                    "DELETE FROM comm_logs WHERE id NOT IN (SELECT id FROM comm_logs ORDER BY id DESC LIMIT 300)"
                )
        except Exception:
            pass

    def list_comm_logs(self, limit: int = 80, source: str = "all") -> list[dict]:
        lim = max(1, min(int(limit or 80), 300))
        src = str(source or "all").strip().lower()
        clauses: list[str] = []
        params: list[Any] = []
        if src == "error":
            clauses.append("status IN ('error', 'rejected')")
        elif src and src not in ("all", "mcp"):
            clauses.append("source = ?")
            params.append(src)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, source, action, task_id, board_id, status, detail, created_at
                FROM comm_logs {where}
                ORDER BY id DESC LIMIT ?
                """,
                tuple(params + [lim]),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Obsidian Vault Export
    # ------------------------------------------------------------------

    def export_to_obsidian(self, board_id: int, export_dir: Path | str | None = None) -> dict:
        board = self.get_board(int(board_id), include_tasks=True)
        if not board:
            return {"ok": False, "error": f"Board #{board_id} not found."}

        board_slug = slugify(board["name"])
        if export_dir is not None and str(export_dir).strip():
            out_dir = Path(export_dir)
        else:
            out_dir = self.app_dir / "obsidian_vault" / board_slug
        out_dir.mkdir(parents=True, exist_ok=True)

        tasks: list[dict] = board.get("tasks", [])
        note_name_by_id: dict[int, str] = {
            t["id"]: f"T-{t['id']}-{slugify(t['title'])}" for t in tasks
        }

        def _rewrite_refs(text: str) -> str:
            if not text:
                return ""
            return re.sub(
                r"\[\[#(\d+)\]\]",
                lambda m: f"[[{note_name_by_id.get(int(m.group(1)), 'T-' + m.group(1))}]]",
                text,
            )

        files_written: list[str] = []

        # Write individual task Markdown files.
        for t in tasks:
            stem = note_name_by_id[t["id"]]
            file_path = out_dir / f"{stem}.md"
            dep_links = [f"[[{note_name_by_id.get(d, 'T-' + str(d))}]]" for d in t["depends_on"]]
            dep_yaml = "[" + ", ".join(str(d) for d in t["depends_on"]) + "]"

            frontmatter = "\n".join(
                [
                    "---",
                    f"id: {t['id']}",
                    f"title: {_yaml_escape(t['title'])}",
                    f"board: {_yaml_escape(board['name'])}",
                    f"column: {t['column_key']}",
                    f"priority: {t['priority']}",
                    f"feature: {_yaml_escape(t['feature_tag'])}",
                    f"story_points: {t['story_points']}",
                    f"assigned_agent: {_yaml_escape(t['assigned_agent'])}",
                    f"status: {t['status']}",
                    f"depends_on: {dep_yaml}",
                    "---",
                ]
            )

            parts = [
                frontmatter,
                "",
                f"# T-{t['id']}: {t['title']}",
                "",
                f"- **Board:** [[_Board-Overview|{board['name']}]]",
                f"- **Column:** `{t['column_key']}` | **Status:** `{t['status']}` | **Priority:** `{t['priority']}` | **SP:** `{t['story_points']}`",
            ]
            if t["feature_tag"]:
                parts.append(f"- **Feature:** `{t['feature_tag']}`")
            if t["assigned_agent"]:
                parts.append(f"- **Assigned:** `{t['assigned_agent']}`")
            if t["workspace_path"]:
                parts.append(f"- **Workspace:** `{t['workspace_path']}`")
            if t["agy_conversation_id"]:
                parts.append(f"- **Antigravity Conversation:** `{t['agy_conversation_id']}` ({t['agy_run_state'] or 'unknown'})")

            parts.extend(["", "## Instructions", "", _rewrite_refs(t["instructions"] or "_None_")])

            if t["acceptance_criteria"]:
                parts.extend(["", "## Acceptance Criteria", "", _rewrite_refs(t["acceptance_criteria"])])

            if dep_links:
                parts.extend(["", "## Dependencies", ""] + [f"- {lk}" for lk in dep_links])

            if t["subtasks"]:
                parts.extend(["", "## Subtasks", ""])
                for s in t["subtasks"]:
                    box = "x" if s["done"] else " "
                    parts.append(f"- [{box}] {s['title']}")

            if t["notes_md"]:
                parts.extend(["", "## Notes", "", _rewrite_refs(t["notes_md"])])

            if t["summary"] or t["verification_result"]:
                parts.extend(["", "## Execution Report", ""])
                if t["summary"]:
                    parts.append(t["summary"])
                if t["verification_result"]:
                    parts.extend(["", f"**Verification:** {t['verification_result']}"])
                if t["files_changed"]:
                    parts.extend(["", "**Files changed:**"] + [f"- `{f}`" for f in t["files_changed"]])

            file_path.write_text("\n".join(parts) + "\n", encoding="utf-8")
            files_written.append(str(file_path))

        # Write _Board-Overview.md index.
        overview_path = out_dir / "_Board-Overview.md"
        ov_lines = [
            "---",
            f"board_id: {board['id']}",
            f"board: {_yaml_escape(board['name'])}",
            f"wip_in_progress: {board['wip_in_progress']}",
            f"wip_review: {board['wip_review']}",
            f"story_points_total: {board['story_points_total']}",
            f"story_points_done: {board['story_points_done']}",
            f"task_count: {board['task_count']}",
            f"exported_at: {_yaml_escape(_now())}",
            "---",
            "",
            f"# {board['name']}",
            "",
        ]
        if board["goal"]:
            ov_lines.extend([f"> {board['goal']}", ""])
        ov_lines.extend(
            [
                f"**Progress:** {board['story_points_done']} / {board['story_points_total']} SP | **Tasks:** {board['task_count']} | **WIP Limits:** In Progress `{board['wip_in_progress']}`, Review `{board['wip_review']}`",
                "",
            ]
        )

        for col in COLUMNS:
            col_tasks = [t for t in tasks if t["column_key"] == col]
            sp_sum = board["column_sp"].get(col, 0)
            ov_lines.append(f"## {COLUMN_LABELS[col]} ({len(col_tasks)} | {sp_sum} SP)")
            ov_lines.append("")
            if not col_tasks:
                ov_lines.append("_Empty_")
            else:
                for t in col_tasks:
                    stem = note_name_by_id[t["id"]]
                    badge = f"[{t['priority']}]"
                    sp_tag = f" `{t['story_points']}sp`" if t["story_points"] else ""
                    sub_tag = (
                        f" ({t['subtask_done']}/{t['subtask_total']} subtasks)"
                        if t["subtask_total"]
                        else ""
                    )
                    ov_lines.append(f"- [[{stem}|T-{t['id']}: {t['title']}]] {badge}{sp_tag}{sub_tag}")
            ov_lines.append("")

        overview_path.write_text("\n".join(ov_lines) + "\n", encoding="utf-8")
        files_written.insert(0, str(overview_path))

        return {
            "ok": True,
            "board_id": int(board_id),
            "board_name": board["name"],
            "export_dir": str(out_dir),
            "file_count": len(files_written),
            "files_written": files_written,
        }

    # ------------------------------------------------------------------
    # Projects, References, Artifacts, Cache, Task Model Fields
    # ------------------------------------------------------------------

    def _get_task_references(self, conn: sqlite3.Connection, task_id: int) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM task_references WHERE task_id = ? ORDER BY id ASC",
            (task_id,),
        ).fetchall()
        return [self._reference_to_dict(r) for r in rows]

    def _get_task_artifacts(self, conn: sqlite3.Connection, task_id: int) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM task_artifacts WHERE task_id = ? ORDER BY id ASC",
            (task_id,),
        ).fetchall()
        return [self._artifact_to_dict(r) for r in rows]

    def _reference_to_dict(self, row: sqlite3.Row) -> dict:
        return {
            "id": int(row["id"]),
            "task_id": int(row["task_id"]),
            "kind": str(row["kind"]),
            "name": str(row["name"]),
            "location": str(row["location"]),
            "description": str(row["description"] or ""),
            "created_at": str(row["created_at"]),
        }

    def _artifact_to_dict(self, row: sqlite3.Row) -> dict:
        return {
            "id": int(row["id"]),
            "task_id": int(row["task_id"]),
            "kind": str(row["kind"]),
            "name": str(row["name"]),
            "location": str(row["location"]),
            "description": str(row["description"] or ""),
            "added_in_round": int(row["added_in_round"] or 0),
            "valid": bool(row["valid"]),
            "validation_error": str(row["validation_error"] or ""),
            "created_at": str(row["created_at"]),
        }

    def _task_board_context(self, conn: sqlite3.Connection, board_id: int) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT b.name AS board_name, b.phase_label AS board_phase, b.project_id,
                   p.name AS project_name, p.description AS project_description
            FROM boards b
            LEFT JOIN projects p ON p.id = b.project_id
            WHERE b.id = ?
            """,
            (int(board_id),),
        ).fetchone()
        if row is None:
            return {
                "board_name": "",
                "board_phase": "",
                "project_id": None,
                "project_name": "",
                "project": None,
            }
        pid = int(row["project_id"]) if row["project_id"] is not None else None
        pname = str(row["project_name"] or "")
        proj = None
        if pid is not None and pname:
            proj = {
                "id": pid,
                "name": pname,
                "description": str(row["project_description"] or ""),
            }
        return {
            "board_name": str(row["board_name"] or ""),
            "board_phase": str(row["board_phase"] or ""),
            "project_id": pid,
            "project_name": pname,
            "project": proj,
        }

    def _task_project_info(self, conn: sqlite3.Connection, board_id: int) -> tuple[int | None, dict | None]:
        ctx = self._task_board_context(conn, board_id)
        return ctx["project_id"], ctx["project"]

    def _serialize_project_conn(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
        pid = int(row["id"])
        b_rows = conn.execute("SELECT * FROM boards WHERE project_id = ?", (pid,)).fetchall()
        board_count = len(b_rows)
        active_board_count = 0
        completed_board_count = 0
        archived_board_count = 0
        total_tasks = 0
        done_task_count = 0
        running_task_count = 0
        last_activity_at = str(row["updated_at"] or "")
        for br in b_rows:
            bs = self._board_summary_conn(conn, br)
            ls = bs["lifecycle_state"]
            if ls == "archived":
                archived_board_count += 1
            elif ls == "completed":
                completed_board_count += 1
            else:
                active_board_count += 1
            total_tasks += bs["task_count"]
            done_task_count += bs["done_count"]
            running_task_count += bs["running_count"]
            if bs["last_activity_at"] and bs["last_activity_at"] > last_activity_at:
                last_activity_at = bs["last_activity_at"]
        unarchived = active_board_count + completed_board_count
        is_completed = unarchived > 0 and active_board_count == 0 and completed_board_count > 0
        lifecycle_state = "archived" if (board_count > 0 and unarchived == 0) else ("completed" if is_completed else "active")
        return {
            "id": pid,
            "name": str(row["name"]),
            "description": str(row["description"] or ""),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "last_activity_at": last_activity_at,
            "board_count": board_count,
            "active_board_count": active_board_count,
            "completed_board_count": completed_board_count,
            "archived_board_count": archived_board_count,
            "task_count": total_tasks,
            "done_task_count": done_task_count,
            "running_task_count": running_task_count,
            "is_completed": is_completed,
            "lifecycle_state": lifecycle_state,
        }

    def create_project(self, name: Any, description: Any = "") -> dict:
        clean_name = _validate_name(name)
        clean_desc = str(description or "")
        if len(clean_desc) > MAX_DESCRIPTION_LEN:
            raise ValueError(f"description exceeds {MAX_DESCRIPTION_LEN} characters.")
        now = _now()
        with self.connect() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO projects (name, description, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (clean_name, clean_desc, now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Project '{clean_name}' already exists.") from exc
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            proj = self._serialize_project_conn(conn, row)
            return {"ok": True, **proj, "project": proj}

    def get_project(self, project_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (int(project_id),)
            ).fetchone()
            if row is None:
                return None
            return self._serialize_project_conn(conn, row)

    def list_projects(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM projects").fetchall()
            projects = [self._serialize_project_conn(conn, r) for r in rows]
        lifecycle_rank = {"active": 0, "completed": 1, "archived": 2}
        projects.sort(key=lambda p: str(p.get("name") or "").lower())
        projects.sort(key=lambda p: str(p.get("last_activity_at") or ""), reverse=True)
        projects.sort(key=lambda p: lifecycle_rank.get(p["lifecycle_state"], 2))
        return projects

    def update_project(self, project_id: int, name: Any = None, description: Any = None) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (int(project_id),)
            ).fetchone()
            if row is None:
                return None
            updates: dict[str, Any] = {}
            if name is not None:
                updates["name"] = _validate_name(name)
            if description is not None:
                clean_desc = str(description)
                if len(clean_desc) > MAX_DESCRIPTION_LEN:
                    raise ValueError(f"description exceeds {MAX_DESCRIPTION_LEN} characters.")
                updates["description"] = clean_desc
            if updates:
                updates["updated_at"] = _now()
                sets = ", ".join(f"{k} = ?" for k in updates)
                params = list(updates.values()) + [int(project_id)]
                try:
                    conn.execute(f"UPDATE projects SET {sets} WHERE id = ?", params)
                except sqlite3.IntegrityError as exc:
                    raise ValueError("Project name already exists.") from exc
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (int(project_id),)
            ).fetchone()
            return self._serialize_project_conn(conn, row)

    def delete_project(self, project_id: int, force: bool = False) -> dict:
        with self.connect() as conn:
            pid = int(project_id)
            exists = conn.execute("SELECT id FROM projects WHERE id = ?", (pid,)).fetchone()
            if exists is None:
                return {"ok": False, "error": f"Project #{pid} not found."}
            board_count = int(
                conn.execute("SELECT COUNT(*) FROM boards WHERE project_id = ?", (pid,)).fetchone()[0]
            )
            if board_count > 0 and not force:
                raise ValueError(f"Project #{pid} still has {board_count} board(s). Use force=True.")
            if board_count > 0:
                conn.execute("UPDATE boards SET project_id = NULL, updated_at = ? WHERE project_id = ?", (_now(), pid))
            conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
            return {"ok": True, "id": pid, "deleted": True, "detached_boards": board_count}

    def move_board(self, board_id: int, project_id: int | None) -> dict:
        now = _now()
        with self.connect() as conn:
            bid = int(board_id)
            row = conn.execute("SELECT id, project_id FROM boards WHERE id = ?", (bid,)).fetchone()
            if row is None:
                raise ValueError(f"Board #{bid} not found.")
            if project_id is not None:
                pid = int(project_id)
                if conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone() is None:
                    raise ValueError(f"Project #{pid} not found.")
            conn.execute("UPDATE boards SET project_id = ?, updated_at = ? WHERE id = ?", (project_id, now, bid))
            self._touch_project(conn, int(row["project_id"]) if row["project_id"] is not None else None, now)
            self._touch_project(conn, int(project_id) if project_id is not None else None, now)
            return {"ok": True, "board_id": bid, "project_id": project_id}

    def set_phase_label(self, board_id: int, phase_label: Any) -> dict:
        clean = str(phase_label or "")
        now = _now()
        with self.connect() as conn:
            bid = int(board_id)
            exists = conn.execute("SELECT id FROM boards WHERE id = ?", (bid,)).fetchone()
            if exists is None:
                raise ValueError(f"Board #{bid} not found.")
            conn.execute("UPDATE boards SET phase_label = ?, updated_at = ? WHERE id = ?", (clean, now, bid))
            self._touch_board_and_project(conn, bid, now)
            return {"ok": True, "board_id": bid, "phase_label": clean}

    def add_reference(
        self,
        task_id: int,
        kind: Any,
        name: Any,
        location: Any,
        description: Any = "",
    ) -> dict:
        clean_kind = _validate_kind(kind, REFERENCE_KINDS)
        clean_name = _validate_name(name)
        clean_desc = _validate_description(description, clean_kind)
        clean_loc = _validate_location(clean_kind, location)
        with self.connect() as conn:
            task_exists = conn.execute("SELECT 1 FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if task_exists is None:
                raise ValueError(f"Task #{task_id} not found.")
            count = conn.execute(
                "SELECT COUNT(*) FROM task_references WHERE task_id = ?", (int(task_id),)
            ).fetchone()[0]
            if count >= MAX_REFERENCES_PER_TASK:
                raise ValueError(f"Too many references for task #{task_id} (max {MAX_REFERENCES_PER_TASK}).")
            now = _now()
            conn.execute(
                "INSERT INTO task_references (task_id, kind, name, location, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (int(task_id), clean_kind, clean_name, clean_loc, clean_desc, now),
            )
            return {"ok": True, "id": int(conn.execute("SELECT last_insert_rowid()").fetchone()[0]), "task_id": int(task_id)}

    def remove_reference(self, reference_id: int) -> dict:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM task_references WHERE id = ?", (int(reference_id),))
            if cur.rowcount == 0:
                raise ValueError(f"Reference #{reference_id} not found.")
            return {"ok": True, "id": int(reference_id)}

    def list_references(self, task_id: int | None = None) -> list[dict]:
        with self.connect() as conn:
            if task_id is not None:
                rows = conn.execute(
                    "SELECT * FROM task_references WHERE task_id = ? ORDER BY id ASC",
                    (int(task_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM task_references ORDER BY id ASC"
                ).fetchall()
            return [self._reference_to_dict(r) for r in rows]

    def get_reference(self, reference_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM task_references WHERE id = ?", (int(reference_id),)
            ).fetchone()
            if row is None:
                return None
            return self._reference_to_dict(row)

    def add_artifact(
        self,
        task_id: int,
        kind: Any,
        name: Any,
        location: Any,
        description: Any = "",
        added_in_round: int = 0,
        valid: bool = True,
        validation_error: Any = "",
    ) -> dict:
        clean_kind = _validate_kind(kind, ARTIFACT_KINDS)
        clean_name = _validate_name(name)
        clean_desc = _validate_description(description, clean_kind)
        clean_loc = _validate_location(clean_kind, location)
        with self.connect() as conn:
            task_exists = conn.execute("SELECT 1 FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if task_exists is None:
                raise ValueError(f"Task #{task_id} not found.")
            count = conn.execute(
                "SELECT COUNT(*) FROM task_artifacts WHERE task_id = ?", (int(task_id),)
            ).fetchone()[0]
            if count >= MAX_ARTIFACTS_PER_TASK:
                raise ValueError(f"Too many artifacts for task #{task_id} (max {MAX_ARTIFACTS_PER_TASK}).")
            now = _now()
            conn.execute(
                "INSERT INTO task_artifacts (task_id, kind, name, location, description, added_in_round, valid, validation_error, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(task_id),
                    clean_kind,
                    clean_name,
                    clean_loc,
                    clean_desc,
                    int(added_in_round or 0),
                    1 if valid else 0,
                    str(validation_error or "") if not valid else "",
                    now,
                ),
            )
            return {"ok": True, "id": int(conn.execute("SELECT last_insert_rowid()").fetchone()[0]), "task_id": int(task_id)}

    def remove_artifact(self, artifact_id: int) -> dict:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM task_artifacts WHERE id = ?", (int(artifact_id),))
            if cur.rowcount == 0:
                raise ValueError(f"Artifact #{artifact_id} not found.")
            return {"ok": True, "id": int(artifact_id)}

    def list_artifacts(self, task_id: int | None = None) -> list[dict]:
        with self.connect() as conn:
            if task_id is not None:
                rows = conn.execute(
                    "SELECT * FROM task_artifacts WHERE task_id = ? ORDER BY id ASC",
                    (int(task_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM task_artifacts ORDER BY id ASC"
                ).fetchall()
            return [self._artifact_to_dict(r) for r in rows]

    def get_artifact(self, artifact_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM task_artifacts WHERE id = ?", (int(artifact_id),)
            ).fetchone()
            if row is None:
                return None
            return self._artifact_to_dict(row)

    def get_cache(self, key: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_cache WHERE key = ?", (str(key),)
            ).fetchone()
            if row is None:
                return None
            try:
                return json.loads(row["value"])
            except json.JSONDecodeError:
                return {"raw": str(row["value"])}

    def set_cache(self, key: str, value: Any) -> dict:
        with self.connect() as conn:
            raw = value if isinstance(value, str) else json.dumps(value)
            now = _now()
            conn.execute(
                "INSERT INTO app_cache (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(key), raw, now),
            )
            return {"ok": True, "key": str(key)}

    def delete_cache(self, key: str) -> dict:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM app_cache WHERE key = ?", (str(key),))
            if cur.rowcount == 0:
                raise ValueError(f"Cache key #{key} not found.")
            return {"ok": True, "key": str(key)}

    def update_task_model_fields(
        self,
        task_id: int,
        model_requested: Any = "",
        model_resolved: Any = "",
        thinking_level: Any = "",
        executor_actual: Any = "",
    ) -> dict:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE tasks SET model_requested = ?, model_resolved = ?, thinking_level = ?, executor_actual = ? WHERE id = ?",
                (
                    str(model_requested or ""),
                    str(model_resolved or ""),
                    str(thinking_level or ""),
                    str(executor_actual or ""),
                    int(task_id),
                ),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Task #{task_id} not found.")
            return {"ok": True, "task_id": int(task_id)}

    def reset_task_run_state(self, task_id: int) -> dict:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE tasks SET agy_run_state = '', active_subtask_title = '' WHERE id = ?",
                (int(task_id),),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Task #{task_id} not found.")
            return {"ok": True, "task_id": int(task_id)}

