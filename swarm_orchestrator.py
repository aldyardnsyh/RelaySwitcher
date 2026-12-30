"""Cross-executor Swarm & Sub-Agent Orchestrator for RelaySwitcher v5.1.

Enables Gemini, Antigravity Desktop (AGY), OR OpenCode to spawn coordinated,
file-ownership-isolated parallel specialist sub-agents through one shared
Kanban + MCP contract (`orchestrate_swarm`).

Key guarantees:
- Strict file-ownership conflict detection BEFORE spawning any worker.
- Bounded parallel OpenCode execution (`max_parallel` capped at 4).
- Benchmark-ranked free-tier model selection + legitimate per-model HTTP 429
  cooldown & failover (ZERO IP rotation, ZERO WARP rotation, ZERO proxy spoofing).
- Review-gate integration (`submit_report` -> `needs_review` -> `review_worker`
  with optional auto-respawn for revision rounds).
- Persistent swarm history in `kanban_store` cache key `swarm_runs`.
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from opencode_dispatcher import DEFAULT_AGENT as OPENCODE_DEFAULT_AGENT
    from opencode_dispatcher import parse_rate_limit, resolve_agent as resolve_opencode_agent
except Exception:
    OPENCODE_DEFAULT_AGENT = "agentic"
    resolve_opencode_agent = lambda _r: OPENCODE_DEFAULT_AGENT  # type: ignore[assignment]
    parse_rate_limit = lambda _t: {"rate_limited": False, "retry_after_seconds": 0, "reason": ""}  # type: ignore[assignment]

try:
    from roles_registry import get_role, normalize_role
except Exception:
    get_role = lambda _r: None  # type: ignore[assignment]
    normalize_role = lambda r: str(r or "").strip().lower()  # type: ignore[assignment]

try:
    from workspace_fs import validate_path_in_roots
except Exception:
    validate_path_in_roots = None  # type: ignore[assignment]

CACHE_KEY = "swarm_runs"
MAX_WORKERS = 8
MAX_PARALLEL_CAP = 4
MAX_STORED_RUNS = 50
DEFAULT_MAX_429_RETRIES = 2

_VALID_EXECUTORS = {"auto", "agy", "antigravity", "opencode", "gemini"}
_PRIORITY_MAP = {
    "critical": "critical",
    "high": "high",
    "medium": "normal",
    "normal": "normal",
    "low": "low",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _norm_executor(raw: Any, fallback: str = "auto") -> str:
    val = str(raw or fallback or "auto").strip().lower()
    if val in ("antigravity", "agy"):
        return "agy"
    if val in _VALID_EXECUTORS:
        return val
    return fallback if fallback in ("auto", "agy", "opencode", "gemini") else "auto"


def normalize_owned_path(raw: str) -> str:
    """Normalize a worker's claimed file or directory path for safe overlap checks."""
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return ""
    while text.startswith("./"):
        text = text[2:]
    text = re.sub(r"/{2,}", "/", text).strip("/")
    parts = [p for p in text.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError(f"Path owns_files tidak boleh mengandung '..': {raw!r}")
    return "/".join(parts).lower()


def _paths_overlap(path_a: str, path_b: str) -> bool:
    if not path_a or not path_b:
        return False
    if path_a == path_b:
        return True
    # Segment-boundary prefix match (so 'src/app' conflicts with 'src/app/a.py', NOT 'src/app2/a.py')
    if path_a.startswith(path_b + "/") or path_b.startswith(path_a + "/"):
        return True
    # Simple trailing wildcard support (e.g. 'ui/*' overlaps 'ui/app.js')
    a_dir = path_a[:-2] if path_a.endswith("/*") else (path_a[:-1] if path_a.endswith("*") else "")
    b_dir = path_b[:-2] if path_b.endswith("/*") else (path_b[:-1] if path_b.endswith("*") else "")
    if a_dir and (path_b == a_dir or path_b.startswith(a_dir + "/")):
        return True
    if b_dir and (path_a == b_dir or path_a.startswith(b_dir + "/")):
        return True
    return False


def detect_file_ownership_conflicts(workers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return every overlapping file-ownership claim across distinct workers."""
    conflicts: list[dict[str, Any]] = []
    for i in range(len(workers)):
        wa = workers[i]
        files_a = wa.get("_norm_files") or []
        for j in range(i + 1, len(workers)):
            wb = workers[j]
            files_b = wb.get("_norm_files") or []
            for pa in files_a:
                for pb in files_b:
                    if _paths_overlap(pa, pb):
                        conflicts.append(
                            {
                                "worker_a_index": i,
                                "worker_a_role": wa.get("role", ""),
                                "worker_a_title": wa.get("title", ""),
                                "path_a": pa,
                                "worker_b_index": j,
                                "worker_b_role": wb.get("role", ""),
                                "worker_b_title": wb.get("title", ""),
                                "path_b": pb,
                                "reason": "overlapping_owned_files",
                            }
                        )
    return conflicts


def _recompute_swarm_status(swarm: dict[str, Any]) -> str:
    workers = swarm.get("workers") or []
    if not workers:
        return "completed"
    statuses = [str(w.get("status") or "") for w in workers]
    if all(s == "cancelled" for s in statuses):
        return "cancelled"
    if any(s in ("queued", "running", "revising") for s in statuses):
        return "running"
    if any(s == "needs_review" for s in statuses):
        return "needs_review"
    if all(s in ("approved", "done", "completed") for s in statuses):
        return "completed"
    if any(s in ("failed", "rate_limited") for s in statuses):
        return "partial_failure" if any(s in ("approved", "done", "completed", "pending_gemini", "dispatched_agy") for s in statuses) else "failed"
    if any(s == "pending_gemini" for s in statuses):
        return "awaiting_gemini"
    if any(s == "dispatched_agy" for s in statuses):
        return "running"
    return "completed"


def _build_worker_prompt(
    swarm: dict[str, Any],
    worker: dict[str, Any],
    *,
    review_feedback: str = "",
    review_round: int = 0,
) -> str:
    role_id = str(worker.get("role") or "")
    role_info = get_role(role_id) if callable(get_role) else None
    directive = str((role_info or {}).get("prompt_directive") or f"Act as specialist role '{role_id}'.")
    owns = worker.get("owns_files") or []
    owns_text = ", ".join(owns) if owns else "(tidak dibatasi secara eksplisit; tetap ubah seminimal mungkin)"
    skills = worker.get("skills") or []
    skills_text = ", ".join(skills) if skills else "-"
    lines = [
        f"# RelaySwitcher Swarm Worker [{swarm.get('swarm_id')}]",
        f"Goal: {swarm.get('goal', '')}",
        f"Task #{worker.get('task_id')}: {worker.get('title', '')}",
        f"Role: {role_id}",
        f"Directive: {directive}",
        f"Recommended skills: {skills_text}",
        "",
        "## File Ownership (STRICT)",
        f"Owned files/paths: {owns_text}",
        "DILARANG mengedit file di luar daftar owned files di atas.",
        "",
        "## Instruction",
        str(worker.get("instruction") or ""),
    ]
    if review_feedback:
        lines.extend(
            [
                "",
                f"## Revision Feedback (Round {max(2, int(review_round or 2))})",
                review_feedback,
            ]
        )
    lines.extend(
        [
            "",
            "## Rules",
            "- Kerjakan minimal, tepat scope, tanpa refactor di luar tugas.",
            "- Verifikasi minimal 2 kategori uji nyata (happy, edge/kosong, negative/error, atau regresi).",
            "- Dilarang memakai IP rotation, WARP rotation, atau bypass rate limit.",
            "- Akhiri dengan ringkasan singkat (hasil, file berubah, bukti uji, sisa risiko).",
        ]
    )
    return "\n".join(lines)


class SwarmOrchestrator:
    """Thread-safe cross-executor Swarm & Sub-Agent orchestrator."""

    def __init__(
        self,
        store: Any,
        *,
        opencode_manager: Any = None,
        agy_bridge: Any = None,
        skill_catalog: Any = None,
        allowed_roots_getter: Callable[[], list[str]] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        max_stored_runs: int = MAX_STORED_RUNS,
        wait_poll_seconds: float = 0.5,
        max_429_retries: int = DEFAULT_MAX_429_RETRIES,
    ) -> None:
        self._store = store
        self._opencode = opencode_manager
        self._agy = agy_bridge
        self._skills = skill_catalog
        self._allowed_roots_getter = allowed_roots_getter
        self._on_event = on_event
        self._max_stored_runs = max(5, int(max_stored_runs))
        self._wait_poll_seconds = max(0.05, float(wait_poll_seconds))
        self._max_429_retries = max(0, min(int(max_429_retries), 4))

        self._lock = threading.RLock()
        self._runs: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._cancel_events: dict[str, threading.Event] = {}
        self._executors: dict[str, concurrent.futures.ThreadPoolExecutor] = {}
        self._futures: dict[str, list[concurrent.futures.Future[Any]]] = {}
        self._load_persisted()

    def _load_persisted(self) -> None:
        if self._store is None or not hasattr(self._store, "get_cache"):
            return
        try:
            raw = self._store.get_cache(CACHE_KEY)
        except Exception:
            return
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return
        items = raw.get("runs") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        if not isinstance(items, list):
            return
        with self._lock:
            reconciled = False
            now_iso = _now_iso()
            for item in items:
                if not isinstance(item, dict) or not item.get("swarm_id"):
                    continue
                sid = str(item["swarm_id"])
                run_copy = copy.deepcopy(item)
                run_dirty = False
                for w in run_copy.get("workers") or []:
                    if w.get("executor") == "opencode" and str(w.get("status") or "") in ("queued", "running", "revising"):
                        w["status"] = "failed"
                        w["error"] = "Sesi terputus saat RelaySwitcher dimulai ulang."
                        w["ended_at"] = w.get("ended_at") or now_iso
                        w["updated_at"] = now_iso
                        run_dirty = True
                        reconciled = True
                if run_dirty:
                    run_copy["status"] = _recompute_swarm_status(run_copy)
                    run_copy["updated_at"] = now_iso
                self._runs[sid] = run_copy
                self._order.append(sid)
            if reconciled:
                self._persist_locked()

    def _persist_locked(self) -> None:
        if self._store is None or not hasattr(self._store, "set_cache"):
            return
        trimmed_ids = self._order[-self._max_stored_runs :]
        self._order = list(trimmed_ids)
        keep_set = set(trimmed_ids)
        for old_id in list(self._runs.keys()):
            if old_id not in keep_set and old_id not in self._futures:
                self._runs.pop(old_id, None)
        runs_payload = [copy.deepcopy(self._runs[sid]) for sid in self._order if sid in self._runs]
        try:
            self._store.set_cache(CACHE_KEY, {"runs": runs_payload, "updated_at": _now_iso()})
        except Exception:
            pass

    def _emit(self, event_name: str, payload: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event_name, payload)
        except Exception:
            pass

    def _validate_workspace(self, workspace_path: str) -> tuple[bool, str]:
        raw = str(workspace_path or "").strip()
        if not raw:
            return True, ""
        roots = self._allowed_roots_getter() if self._allowed_roots_getter is not None else []
        if roots and validate_path_in_roots is not None:
            resolved, err = validate_path_in_roots(raw, roots)
            if resolved is None:
                return False, str(err or "Workspace di luar allowed_workspaces.")
            return True, str(resolved)
        p = Path(raw).expanduser()
        return True, str(p.resolve() if p.exists() else p)

    def _resolve_worker_skills(self, role_id: str, title: str, hints: list[str]) -> list[str]:
        seen: list[str] = []
        for h in hints:
            s = str(h or "").strip()
            if s and s not in seen:
                seen.append(s)
        if self._skills is not None and hasattr(self._skills, "recommend_skills_for_task"):
            try:
                rec = self._skills.recommend_skills_for_task(role_id=role_id, title=title, limit=4)
                for item in (rec.get("skills") or []):
                    sid = str(item.get("id") or "").strip()
                    if sid and sid not in seen:
                        seen.append(sid)
            except Exception:
                pass
        return seen[:6]

    def _pick_executor(self, requested: str, *, workspace_path: str) -> str:
        req = _norm_executor(requested, "auto")
        if req != "auto":
            return req
        if workspace_path and self._opencode is not None:
            return "opencode"
        if self._agy is not None:
            try:
                st = self._agy.status(verify=False)
                if isinstance(st, dict) and st.get("connected"):
                    return "agy"
            except Exception:
                pass
        return "gemini"

    def _update_worker(self, swarm_id: str, task_id: int, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            swarm = self._runs.get(swarm_id)
            if not swarm:
                return None
            for w in swarm.get("workers") or []:
                if int(w.get("task_id") or 0) == int(task_id):
                    w.update(fields)
                    w["updated_at"] = _now_iso()
                    break
            swarm["status"] = _recompute_swarm_status(swarm)
            swarm["updated_at"] = _now_iso()
            self._persist_locked()
            return copy.deepcopy(swarm)

    def _get_or_create_executor(self, swarm_id: str, max_parallel: int) -> concurrent.futures.ThreadPoolExecutor:
        with self._lock:
            ex = self._executors.get(swarm_id)
            if ex is None:
                ex = concurrent.futures.ThreadPoolExecutor(
                    max_workers=max(1, min(int(max_parallel), MAX_PARALLEL_CAP)),
                    thread_name_prefix=f"swarm-{swarm_id[:8]}",
                )
                self._executors[swarm_id] = ex
            return ex

    def _record_future(self, swarm_id: str, fut: concurrent.futures.Future[Any]) -> None:
        with self._lock:
            self._futures.setdefault(swarm_id, []).append(fut)

    def _run_opencode_worker(
        self,
        swarm_id: str,
        task_id: int,
        *,
        workspace_path: str,
        free_only: bool = True,
        review_feedback: str = "",
        review_round: int = 0,
    ) -> None:
        cancel_ev = self._cancel_events.get(swarm_id)
        if cancel_ev is not None and cancel_ev.is_set():
            self._update_worker(swarm_id, task_id, status="cancelled", error="Swarm dihentikan sebelum mulai.")
            return
        if self._opencode is None:
            self._update_worker(swarm_id, task_id, status="failed", error="OpenCode manager tidak tersedia.")
            return

        with self._lock:
            swarm = copy.deepcopy(self._runs.get(swarm_id) or {})
            worker = next((w for w in swarm.get("workers") or [] if int(w.get("task_id") or 0) == int(task_id)), None)
        if not swarm or worker is None:
            return

        role_id = str(worker.get("role") or "")
        agent = resolve_opencode_agent(role_id)
        preferred_model = str(worker.get("model_requested") or worker.get("model") or "auto").strip()
        prompt = _build_worker_prompt(swarm, worker, review_feedback=review_feedback, review_round=review_round)
        tried_models: list[str] = []
        last_error = ""
        last_log_path = ""
        attempts = 0
        max_attempts = 1 + self._max_429_retries

        while attempts < max_attempts:
            attempts += 1
            if cancel_ev is not None and cancel_ev.is_set():
                self._update_worker(swarm_id, task_id, status="cancelled", error="Dihentikan oleh pengguna/orchestrator.")
                return

            picked_model = self._opencode.pick_available_model(
                preferred_model if attempts == 1 else "auto",
                free_only=free_only,
            )
            if not picked_model:
                msg = (
                    "Semua model free-tier OpenCode sedang cooldown/habis. "
                    "Silakan alihkan ke AGY atau Gemini (tanpa IP/WARP rotation)."
                )
                self._update_worker(
                    swarm_id,
                    task_id,
                    status="rate_limited",
                    error=msg,
                    models_tried=tried_models,
                    ended_at=_now_iso(),
                )
                self._safe_post_message(task_id, "antigravity", f"[SWARM {swarm_id}] {msg}")
                self._emit("swarm_worker_rate_limited", {"swarm_id": swarm_id, "task_id": task_id, "error": msg})
                return

            tried_models.append(picked_model)
            done_ev = threading.Event()
            exit_info: dict[str, Any] = {"exit_code": None, "log_path": "", "timed_out": False, "elapsed": 0.0}

            def _on_exit(_tid: int, exit_code: int | None, log_path: str, timed_out: bool, elapsed: float) -> None:
                exit_info["exit_code"] = exit_code
                exit_info["log_path"] = log_path
                exit_info["timed_out"] = timed_out
                exit_info["elapsed"] = elapsed
                done_ev.set()

            self._update_worker(
                swarm_id,
                task_id,
                status="running",
                model=picked_model,
                agent=agent,
                attempt=attempts,
                models_tried=tried_models,
                started_at=worker.get("started_at") or _now_iso(),
            )
            start_res = self._opencode.start(
                task_id,
                prompt=prompt,
                workspace_path=workspace_path,
                agent=agent,
                model=picked_model,
                title=f"Swarm {swarm_id} {worker.get('title', '')}"[:95],
                on_exit=_on_exit,
            )
            if not start_res.get("ok"):
                last_error = str(start_res.get("error") or "Gagal menjalankan OpenCode.")
                self._update_worker(
                    swarm_id,
                    task_id,
                    status="failed",
                    error=last_error,
                    model=picked_model,
                    models_tried=tried_models,
                    ended_at=_now_iso(),
                )
                self._safe_post_message(task_id, "antigravity", f"[SWARM {swarm_id}] OpenCode gagal start: {last_error}")
                self._emit("swarm_worker_failed", {"swarm_id": swarm_id, "task_id": task_id, "error": last_error})
                return

            last_log_path = str(start_res.get("log_path") or "")
            self._update_worker(
                swarm_id,
                task_id,
                pid=start_res.get("pid"),
                log_path=last_log_path,
                model=picked_model,
            )

            while not done_ev.is_set():
                if cancel_ev is not None and cancel_ev.is_set():
                    try:
                        self._opencode.stop_session(task_id)
                    except Exception:
                        pass
                    self._update_worker(
                        swarm_id,
                        task_id,
                        status="cancelled",
                        log_path=last_log_path,
                        ended_at=_now_iso(),
                    )
                    return
                done_ev.wait(timeout=self._wait_poll_seconds)

            last_log_path = str(exit_info.get("log_path") or last_log_path)
            if cancel_ev is not None and cancel_ev.is_set():
                self._update_worker(swarm_id, task_id, status="cancelled", log_path=last_log_path, ended_at=_now_iso())
                return

            log_text = ""
            rl: dict[str, Any] = {"rate_limited": False, "retry_after_seconds": 0, "reason": ""}
            try:
                log_res = self._opencode.read_session_log(task_id, tail_lines=160)
                if isinstance(log_res, dict) and log_res.get("ok"):
                    log_text = str(log_res.get("text") or "")
                    rl = log_res.get("rate_limit") if isinstance(log_res.get("rate_limit"), dict) else parse_rate_limit(log_text)
            except Exception:
                pass

            if rl.get("rate_limited"):
                cooldown_s = int(rl.get("retry_after_seconds") or 300)
                try:
                    self._opencode.record_model_cooldown(
                        picked_model,
                        seconds=max(60, cooldown_s),
                        reason=str(rl.get("reason") or "HTTP 429 in swarm worker"),
                    )
                except Exception:
                    pass
                last_error = f"Model {picked_model} terkena HTTP 429/rate limit ({rl.get('reason') or 'rate_limited'})."
                self._safe_post_message(
                    task_id,
                    "antigravity",
                    f"[SWARM {swarm_id}] {last_error} Mencoba failover model free-tier berikutnya...",
                )
                if attempts < max_attempts:
                    continue
                self._update_worker(
                    swarm_id,
                    task_id,
                    status="rate_limited",
                    error=last_error,
                    log_path=last_log_path,
                    models_tried=tried_models,
                    exit_code=exit_info.get("exit_code"),
                    ended_at=_now_iso(),
                )
                self._emit("swarm_worker_rate_limited", {"swarm_id": swarm_id, "task_id": task_id, "error": last_error})
                return

            exit_code = exit_info.get("exit_code")
            timed_out = bool(exit_info.get("timed_out"))
            elapsed = float(exit_info.get("elapsed") or 0.0)
            if exit_code == 0 and not timed_out:
                summary = (
                    f"Swarm worker [{role_id}] menyelesaikan '{worker.get('title', '')}' "
                    f"dengan model {picked_model} dalam {elapsed:.1f}s."
                )
                rep_ok, rep_err = self._safe_submit_report(
                    task_id=task_id,
                    summary=summary,
                    files_changed=list(worker.get("owns_files") or []),
                    verification_result=(
                        f"happy: OpenCode exit code 0 ({elapsed:.1f}s), log={last_log_path or '-'}; "
                        f"edge/regression: cek diff file milik worker sebelum Final Deal."
                    ),
                    self_check="Laporan otomatis swarm runner; wajib direview terhadap diff aktual sebelum approve.",
                    review_focus="Periksa perubahan hanya di owned_files dan jalankan uji tambahan bila perlu.",
                )
                if not rep_ok:
                    gate_msg = f"Laporan otomatis ditolak evidence gate: {rep_err or 'bukti kurang'}."
                    self._safe_post_message(
                        task_id,
                        "antigravity",
                        f"[SWARM {swarm_id}] Exit 0 tetapi {gate_msg} Lengkapi laporan manual sebelum review.",
                    )
                    self._update_worker(
                        swarm_id,
                        task_id,
                        status="failed",
                        model=picked_model,
                        log_path=last_log_path,
                        exit_code=0,
                        elapsed_seconds=round(elapsed, 2),
                        models_tried=tried_models,
                        error=gate_msg,
                        ended_at=_now_iso(),
                    )
                    self._emit("swarm_worker_failed", {"swarm_id": swarm_id, "task_id": task_id, "error": gate_msg})
                    return
                self._safe_post_message(
                    task_id,
                    "antigravity",
                    f"[SWARM {swarm_id}] Selesai (exit=0, model={picked_model}, {elapsed:.1f}s). Siap review.",
                )
                self._update_worker(
                    swarm_id,
                    task_id,
                    status="needs_review",
                    model=picked_model,
                    log_path=last_log_path,
                    exit_code=0,
                    elapsed_seconds=round(elapsed, 2),
                    models_tried=tried_models,
                    error="",
                    ended_at=_now_iso(),
                )
                self._emit("swarm_worker_done", {"swarm_id": swarm_id, "task_id": task_id, "model": picked_model})
                return

            reason = f"timeout setelah {elapsed:.1f}s" if timed_out else f"exit code {exit_code}"
            last_error = f"OpenCode berhenti dengan {reason} (model={picked_model})."
            self._safe_post_message(task_id, "antigravity", f"[SWARM {swarm_id}] Gagal: {last_error} Log: {last_log_path}")
            self._update_worker(
                swarm_id,
                task_id,
                status="failed",
                model=picked_model,
                log_path=last_log_path,
                exit_code=exit_code,
                timed_out=timed_out,
                elapsed_seconds=round(elapsed, 2),
                models_tried=tried_models,
                error=last_error,
                ended_at=_now_iso(),
            )
            self._emit("swarm_worker_failed", {"swarm_id": swarm_id, "task_id": task_id, "error": last_error})
            return

    def _safe_post_message(self, task_id: int, sender: str, content: str) -> None:
        if self._store is None or not hasattr(self._store, "post_message"):
            return
        try:
            self._store.post_message(task_id=task_id, sender=sender, content=content)
        except Exception:
            pass

    def _safe_submit_report(
        self,
        *,
        task_id: int,
        summary: str,
        files_changed: list[str],
        verification_result: str,
        self_check: str,
        review_focus: str,
    ) -> tuple[bool, str]:
        if self._store is None or not hasattr(self._store, "submit_report"):
            return False, "store.submit_report tidak tersedia"
        try:
            res = self._store.submit_report(
                task_id=task_id,
                summary=summary,
                files_changed=files_changed,
                verification_result=verification_result,
                self_check=self_check,
                review_focus=review_focus,
            )
            if isinstance(res, dict) and res.get("ok"):
                return True, ""
            if isinstance(res, dict):
                missing = res.get("missing")
                if missing:
                    return False, ", ".join(str(m) for m in missing)
                return False, str(res.get("error") or "submit_report gagal")
            return bool(res), ""
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def plan_and_spawn(
        self,
        board_id: int,
        goal: str,
        workers: list[dict[str, Any]],
        *,
        workspace_path: str = "",
        max_parallel: int = 2,
        default_executor: str = "auto",
        require_review_gate: bool = True,
        created_by: str = "gemini",
        free_only: bool = True,
    ) -> dict[str, Any]:
        clean_goal = str(goal or "").strip()
        if not clean_goal:
            return {"ok": False, "error": "goal wajib diisi."}
        if not isinstance(workers, list) or not workers:
            return {"ok": False, "error": "workers harus array berisi 1..8 worker."}
        if len(workers) > MAX_WORKERS:
            return {"ok": False, "error": f"Maksimal {MAX_WORKERS} worker per swarm."}

        ws_ok, ws_val = self._validate_workspace(workspace_path)
        if not ws_ok:
            return {"ok": False, "error": ws_val}

        eff_parallel = max(1, min(int(max_parallel or 2), MAX_PARALLEL_CAP))
        eff_default_exec = _norm_executor(default_executor, "auto")
        normalized_workers: list[dict[str, Any]] = []
        for idx, raw in enumerate(workers):
            if not isinstance(raw, dict):
                return {"ok": False, "error": f"Worker #{idx} harus berupa objek."}
            title = str(raw.get("title") or "").strip()
            instruction = str(raw.get("instruction") or "").strip()
            if not title or not instruction:
                return {"ok": False, "error": f"Worker #{idx} wajib memiliki title dan instruction."}
            raw_files = raw.get("owns_files") or []
            if not isinstance(raw_files, list):
                return {"ok": False, "error": f"Worker #{idx} owns_files harus berupa array."}
            try:
                norm_files = [nf for f in raw_files if (nf := normalize_owned_path(str(f)))]
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            role_id = normalize_role(str(raw.get("role") or "backend")) or "backend"
            hints = [str(s).strip() for s in (raw.get("skill_hints") or []) if str(s).strip()]
            prio = _PRIORITY_MAP.get(str(raw.get("priority") or "medium").strip().lower(), "normal")
            normalized_workers.append(
                {
                    "role": role_id,
                    "title": title,
                    "instruction": instruction,
                    "owns_files": [str(f).strip() for f in raw_files if str(f).strip()],
                    "_norm_files": norm_files,
                    "executor": _norm_executor(raw.get("executor") or eff_default_exec, eff_default_exec),
                    "model_requested": str(raw.get("model") or "auto").strip() or "auto",
                    "skill_hints": hints,
                    "priority": prio,
                }
            )

        conflicts = detect_file_ownership_conflicts(normalized_workers)
        if conflicts:
            return {
                "ok": False,
                "error": "file_ownership_conflict",
                "message": "Dua atau lebih worker mengklaim file/path yang bertabrakan.",
                "conflicts": conflicts,
            }

        swarm_id = f"swm-{uuid.uuid4().hex[:8]}"
        bid = int(board_id or 1)
        now_iso = _now_iso()

        parent_task = self._store.create_task(
            title=f"[Swarm {swarm_id}] {clean_goal[:90]}",
            instructions=f"Coordinator epic untuk swarm {swarm_id} ({len(normalized_workers)} worker paralel).\nGoal: {clean_goal}",
            workspace_path=ws_val,
            priority="high",
            board_id=bid,
            column="in_progress",
            feature_tag=swarm_id,
            assigned_agent="planner",
            executor="gemini" if str(created_by).lower() == "gemini" else "antigravity",
            notes_md=f"swarm_id: {swarm_id}\ncreated_by: {created_by}\nworkers: {len(normalized_workers)}\n",
        )
        parent_id = int(parent_task["id"])

        board_info = self._store.get_board(bid, include_tasks=False) if hasattr(self._store, "get_board") else None
        worker_records: list[dict[str, Any]] = []
        for idx, nw in enumerate(normalized_workers):
            eff_exec = self._pick_executor(nw["executor"], workspace_path=ws_val)
            skills = self._resolve_worker_skills(nw["role"], nw["title"], nw["skill_hints"])
            owns_md = ", ".join(nw["owns_files"]) if nw["owns_files"] else "-"
            child_notes = (
                f"swarm_id: {swarm_id}\n"
                f"parent_task_id: {parent_id}\n"
                f"owns_files: {owns_md}\n"
                f"skills: {', '.join(skills) or '-'}\n"
            )
            child_task = self._store.create_task(
                title=nw["title"],
                instructions=nw["instruction"],
                workspace_path=ws_val,
                priority=nw["priority"],
                board_id=bid,
                column="planned" if eff_exec == "gemini" else "in_progress",
                feature_tag=swarm_id,
                assigned_agent=nw["role"],
                executor="antigravity" if eff_exec == "agy" else eff_exec,
                notes_md=child_notes,
            )
            worker_records.append(
                {
                    "index": idx,
                    "task_id": int(child_task["id"]),
                    "parent_task_id": parent_id,
                    "role": nw["role"],
                    "title": nw["title"],
                    "instruction": nw["instruction"],
                    "owns_files": nw["owns_files"],
                    "skills": skills,
                    "executor": eff_exec,
                    "model_requested": nw["model_requested"],
                    "model": "",
                    "agent": resolve_opencode_agent(nw["role"]) if eff_exec == "opencode" else nw["role"],
                    "status": "queued" if eff_exec == "opencode" else ("pending_gemini" if eff_exec == "gemini" else "queued"),
                    "pid": None,
                    "log_path": "",
                    "conversation_id": "",
                    "attempt": 0,
                    "models_tried": [],
                    "review_round": 0,
                    "error": "",
                    "started_at": "",
                    "ended_at": "",
                    "updated_at": now_iso,
                }
            )

        swarm_record: dict[str, Any] = {
            "swarm_id": swarm_id,
            "board_id": bid,
            "parent_task_id": parent_id,
            "goal": clean_goal,
            "workspace_path": ws_val,
            "max_parallel": eff_parallel,
            "default_executor": eff_default_exec,
            "require_review_gate": bool(require_review_gate),
            "free_only": bool(free_only),
            "created_by": str(created_by or "gemini"),
            "status": "running",
            "workers": worker_records,
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        cancel_ev = threading.Event()
        with self._lock:
            self._runs[swarm_id] = swarm_record
            self._order.append(swarm_id)
            self._cancel_events[swarm_id] = cancel_ev
            self._persist_locked()

        # Dispatch workers
        for wr in worker_records:
            eff_exec = wr["executor"]
            tid = int(wr["task_id"])
            if eff_exec == "opencode":
                if not ws_val:
                    self._update_worker(swarm_id, tid, status="failed", error="workspace_path wajib untuk worker OpenCode.")
                    continue
                pool = self._get_or_create_executor(swarm_id, eff_parallel)
                fut = pool.submit(self._run_opencode_worker, swarm_id, tid, workspace_path=ws_val, free_only=free_only)
                self._record_future(swarm_id, fut)
            elif eff_exec == "agy":
                if self._agy is None:
                    self._update_worker(swarm_id, tid, status="failed", error="Antigravity bridge tidak tersedia.")
                    continue
                prompt_text = _build_worker_prompt(swarm_record, wr)
                agy_res = self._agy.dispatch_task(
                    {
                        "id": tid,
                        "title": wr["title"],
                        "instructions": prompt_text,
                        "workspace_path": ws_val,
                        "assigned_agent": wr["role"],
                    },
                    model=wr["model_requested"],
                    workspace_path=ws_val,
                    use_swarm=True,
                    role=wr["role"],
                    board=board_info or {"id": bid, "name": "RelaySwitcher"},
                )
                if agy_res.get("ok"):
                    conv_id = str(agy_res.get("conversation_id") or "")
                    run_state = str(agy_res.get("run_state") or "RUN_STATE_RUNNING")
                    if conv_id and self._store is not None and hasattr(self._store, "update_meta"):
                        try:
                            self._store.update_meta(
                                tid,
                                agy_conversation_id=conv_id,
                                agy_run_state=run_state,
                                deal_status="executing",
                            )
                        except Exception:
                            pass
                    self._update_worker(
                        swarm_id,
                        tid,
                        status="dispatched_agy",
                        conversation_id=conv_id,
                        model=str(agy_res.get("model_resolved") or wr["model_requested"]),
                        started_at=_now_iso(),
                    )
                else:
                    self._update_worker(
                        swarm_id,
                        tid,
                        status="failed",
                        error=str(agy_res.get("error") or "AGY dispatch gagal."),
                        ended_at=_now_iso(),
                    )
            else:
                self._update_worker(swarm_id, tid, status="pending_gemini")

        self._emit("swarm_spawned", {"swarm_id": swarm_id, "board_id": bid, "worker_count": len(worker_records)})
        return {"ok": True, "swarm": self.get_swarm(swarm_id).get("swarm")}

    def get_swarm(self, swarm_id: str) -> dict[str, Any]:
        sid = str(swarm_id or "").strip()
        with self._lock:
            run = self._runs.get(sid)
            if not run:
                return {"ok": False, "error": f"Swarm '{sid}' tidak ditemukan."}
            return {"ok": True, "swarm": copy.deepcopy(run)}

    def list_swarms(self, limit: int = 20) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit or 20), 50))
        with self._lock:
            ids = list(reversed(self._order))[:cap]
            return [copy.deepcopy(self._runs[sid]) for sid in ids if sid in self._runs]

    def _shutdown_executor(self, swarm_id: str, *, wait: bool = False) -> None:
        with self._lock:
            ex = self._executors.pop(swarm_id, None)
            self._futures.pop(swarm_id, None)
        if ex is not None:
            try:
                ex.shutdown(wait=wait, cancel_futures=not wait)
            except Exception:
                pass

    def shutdown(self, wait: bool = False) -> None:
        """Cleanly shut down all active swarm ThreadPoolExecutors."""
        with self._lock:
            sids = list(self._executors.keys())
            for ev in self._cancel_events.values():
                ev.set()
        for sid in sids:
            self._shutdown_executor(sid, wait=wait)

    def join_swarm(self, swarm_id: str, timeout: float = 10.0) -> dict[str, Any]:
        """Wait for any background OpenCode futures belonging to `swarm_id` (useful for tests)."""
        with self._lock:
            futs = list(self._futures.get(swarm_id) or [])
        deadline = time.monotonic() + max(0.1, float(timeout))
        all_done = True
        for fut in futs:
            rem = max(0.0, deadline - time.monotonic())
            try:
                fut.result(timeout=rem)
            except Exception:
                all_done = False
        if all_done and futs:
            self._shutdown_executor(swarm_id, wait=True)
        return self.get_swarm(swarm_id)

    def review_worker(
        self,
        swarm_id: str,
        task_id: int,
        verdict: str,
        feedback: str = "",
        *,
        auto_respawn: bool = True,
        reviewer: str = "gemini",
    ) -> dict[str, Any]:
        sid = str(swarm_id or "").strip()
        tid = int(task_id)
        raw_verdict = str(verdict or "").strip().lower()
        if raw_verdict == "needs_revision":
            store_verdict = "changes_requested"
        elif raw_verdict in ("approved", "changes_requested"):
            store_verdict = raw_verdict
        else:
            return {"ok": False, "error": "verdict harus 'approved', 'needs_revision', atau 'changes_requested'."}

        with self._lock:
            swarm = self._runs.get(sid)
            if not swarm:
                return {"ok": False, "error": f"Swarm '{sid}' tidak ditemukan."}
            worker = next((w for w in swarm.get("workers") or [] if int(w.get("task_id") or 0) == tid), None)
            if worker is None:
                return {"ok": False, "error": f"Task #{tid} bukan anggota swarm '{sid}'."}
            ws_val = str(swarm.get("workspace_path") or "")
            eff_parallel = int(swarm.get("max_parallel") or 2)
            free_only = bool(swarm.get("free_only", True))
            worker_exec = str(worker.get("executor") or "")
            swarm_cancelled = str(swarm.get("status") or "") == "cancelled"

        tagged_feedback = f"[{reviewer}] {feedback.strip()}" if feedback.strip() else ""
        rev_res = self._store.submit_review(
            task_id=tid,
            verdict=store_verdict,
            feedback=tagged_feedback,
            force=False,
        )
        if not rev_res.get("ok"):
            return {"ok": False, "error": str(rev_res.get("error") or "submit_review gagal.")}

        next_round = int(rev_res.get("review_round") or 1)
        respawned = False
        if store_verdict == "approved":
            self._update_worker(sid, tid, status="approved", review_round=next_round, error="")
        else:
            self._update_worker(sid, tid, status="revising" if (auto_respawn and worker_exec == "opencode" and not swarm_cancelled) else "needs_revision", review_round=next_round)
            if auto_respawn and worker_exec == "opencode" and not swarm_cancelled and ws_val and self._opencode is not None:
                cancel_ev = self._cancel_events.setdefault(sid, threading.Event())
                cancel_ev.clear()
                pool = self._get_or_create_executor(sid, eff_parallel)
                fut = pool.submit(
                    self._run_opencode_worker,
                    sid,
                    tid,
                    workspace_path=ws_val,
                    free_only=free_only,
                    review_feedback=feedback,
                    review_round=next_round,
                )
                self._record_future(sid, fut)
                respawned = True

        self._emit("swarm_worker_reviewed", {"swarm_id": sid, "task_id": tid, "verdict": store_verdict, "respawned": respawned})
        return {
            "ok": True,
            "swarm_id": sid,
            "task_id": tid,
            "verdict": raw_verdict,
            "review_round": next_round,
            "respawned": respawned,
            "swarm": self.get_swarm(sid).get("swarm"),
        }

    def stop_swarm(self, swarm_id: str) -> dict[str, Any]:
        sid = str(swarm_id or "").strip()
        with self._lock:
            swarm = self._runs.get(sid)
            if not swarm:
                return {"ok": False, "error": f"Swarm '{sid}' tidak ditemukan."}
            cancel_ev = self._cancel_events.setdefault(sid, threading.Event())
            cancel_ev.set()
            workers = list(swarm.get("workers") or [])

        stopped_ids: list[int] = []
        cancelled_ids: list[int] = []
        for w in workers:
            tid = int(w.get("task_id") or 0)
            st = str(w.get("status") or "")
            if st in ("approved", "done", "completed", "cancelled"):
                continue
            if w.get("executor") == "opencode" and self._opencode is not None:
                try:
                    res = self._opencode.stop_session(tid)
                    if res.get("stopped"):
                        stopped_ids.append(tid)
                except Exception:
                    pass
            cancelled_ids.append(tid)
            self._update_worker(sid, tid, status="cancelled", ended_at=_now_iso())

        with self._lock:
            swarm["status"] = "cancelled"
            swarm["updated_at"] = _now_iso()
            self._persist_locked()
        self._shutdown_executor(sid, wait=False)

        self._emit("swarm_stopped", {"swarm_id": sid, "stopped_task_ids": stopped_ids, "cancelled_task_ids": cancelled_ids})
        return {
            "ok": True,
            "swarm_id": sid,
            "stopped_task_ids": stopped_ids,
            "cancelled_task_ids": cancelled_ids,
            "status": "cancelled",
        }
