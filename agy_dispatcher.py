"""Bridge between Relay and the running Antigravity Desktop ConversationService.

Enables Relay to automatically spawn and monitor live conversations inside
Antigravity Desktop (with all built-in skills, rules, and subagents) over local
Connect HTTP+JSON without CLI wrappers or API keys.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from context_envelope import (
    envelope_from_legacy_task,
    render_agy_prompt,
    render_with_budget,
    vision_gaps,
)

try:
    from roles_registry import get_role, normalize_role
except Exception:
    get_role = lambda _r: None  # type: ignore[assignment]
    normalize_role = lambda r: str(r or "").strip()  # type: ignore[assignment]


def _slug(text: str, max_len: int = 36) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return (s[:max_len].strip("-")) or "board"


def board_group_id(board: dict[str, Any] | None) -> str:
    """Stable Antigravity conversation group id for a Relay board (one group per project)."""
    if not board:
        return "relay-inbox"
    return f"relay-board-{int(board.get('id') or 1)}-{_slug(str(board.get('name') or ''))}"

DEFAULT_APP_DIR = Path(__file__).resolve().parent
HOOK_KEY = "relay-bridge"
SKILL_NAME = "relay-executor"
DEFAULT_HUB_PORT = 8765
VALID_MODEL_ALIASES = {"flash_lite", "flash", "pro"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


_LOOPBACK_ADDR_RE = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\]):(\d{1,5})$", re.IGNORECASE)
_MAX_RPC_BYTES = 2 * 1024 * 1024


def _normalize_ls_address(raw: str) -> str:
    addr = (raw or "").strip()
    if addr.startswith("http://"):
        addr = addr[len("http://") :]
    elif addr.startswith("https://"):
        addr = addr[len("https://") :]
    addr = addr.strip().rstrip("/")
    m = _LOOPBACK_ADDR_RE.match(addr)
    if not m:
        return ""
    port = int(m.group(2))
    if port < 1 or port > 65535:
        return ""
    return addr


def _hook_script_source(hub_port: int) -> str:
    return f'''"""Antigravity SessionStart hook that registers the live language server bridge with Relay.

Must stay fast (<100ms), fail open silently, always print `{{}}` to stdout, and exit 0.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

DEFAULT_HUB_PORT = {int(hub_port)}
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
        {{
            "ls_address": ls_address,
            "csrf_token": csrf_token,
            "project_id": project_id,
        }}
    ).encode("utf-8")

    req = urllib.request.Request(
        url=f"http://127.0.0.1:{{hub_port}}/api/antigravity/register-bridge",
        data=payload,
        headers={{"Content-Type": "application/json"}},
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

    sys.stdout.write("{{}}\\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _skill_markdown(hub_port: int) -> str:
    return f"""---
name: relay-executor
description: >-
  Execute Relay Kanban tasks dispatched from the Relay MCP Hub (`gemini-agy-hub`)
  OR run AGY-Direct Orchestrator Mode inside Antigravity Desktop when Gemini is
  out of quota. Use when a conversation starts with a `[Relay #<id>]` title,
  asks to run/review a Relay task, says "continue Board X", "build app Y using
  Relay", or wants to orchestrate boards, skills, and OpenCode sessions directly.
---

# RelaySwitcher Executor & AGY-Direct Orchestrator (v5.1, v4.2, v4.0-compat: Satu Jiwa, Multi-Role Swarm, OpenCode Failover & QA Gate)

Jalankan task Relay di Antigravity Desktop dalam dua mode lewat `gemini-agy-hub` (`http://127.0.0.1:{int(hub_port)}/mcp`, tetap jalan meski Gemini habis kuota atau tunnel Cloudflare mati):
- **Mode 1 - Executor**: saat menerima sesi `[Relay #<id>]` yang di-dispatch oleh Gemini/Relay.
- **Mode 2 - AGY-Direct Orchestrator (Gemini Fallback)**: saat pengguna langsung di Antigravity Desktop meminta *"continue Board X"*, *"build app Y using Relay"*, atau saat kuota Gemini habis.

## Disiplin Wajib (hemat token, anti over-analysis)
- Setelah `get_task`, **langsung kerjakan**; jangan ulangi analisis atau menulis rencana panjang.
- Baca hanya file/bagian relevan; jangan scan repo penuh dan jangan baca ulang file yang sudah dibaca.
- Jangan muat banyak skill/subagent; pakai seminimal yang perlu.
- Verifikasi hanya bagian terdampak; **dilarang** menjalankan dev server/watcher long-running.
- Ringkas hasil akhir (<=150 kata): hasil, bukti, sisa risiko. Jika gagal 2x pada masalah sama, berhenti dan laporkan blocker via `post_message`.

## Mode 1: Executor (Task Ter-dispatch `[Relay #<id>]`)
1. `get_task(task_id=<id>)` **sekali** untuk membaca `upstream` (bangun hanya di atasnya, jangan mengarang data), `report_requirements`, instructions, role, workspace, acceptance criteria, subtasks, `blocked_by`, dan `review_feedback`.
2. Jika `blocked_by` tidak kosong, cek task penghalang dulu; jangan lewati kecuali diinstruksikan.
3. Jalankan peran sesuai `prompt_directive`; untuk non-coding gunakan pipeline `crawler` -> `researcher` -> `analyst` -> `fact-checker` -> `planner` -> `communicator` bila relevan, dan simpan temuan bersitasi di `notes_md` via `update_task_flow(action="update_notes")`.
4. Tandai subtask `in_progress` sebelum mulai dan `done` segera setelah selesai lewat `update_task_flow(task_id=<id>, action="toggle_subtask", subtask_id=..., subtask_status=...)`.
5. Ronde revisi (`changes_requested` / `[R2]`, `[R3]`, ...): cek tiap kritik terhadap kode/data nyata; perbaiki yang valid dan tick subtask `[R<n>]`, atau bantah dengan bukti via `post_message(task_id=<id>, sender="antigravity", content="...")`.
6. Verifikasi nyata minimal 2 kategori (happy, edge/kosong/batas, negative/error/anomali, regresi/DOM/browser) dengan perintah + output tercatat. `submit_report` ditolak bila bukti kurang (`missing`); lengkapi lalu panggil ulang, jangan mengisi klaim tanpa bukti.
7. `submit_report(task_id=<id>, summary=..., files_changed=..., verification_result=..., diff_snippet=..., self_check=..., review_focus=..., questions=...)` -> task pindah ke `review` untuk diperiksa Gemini (atau direview jujur di Mode 2 jika Gemini habis kuota). Konfirmasi final deal via `update_task_flow(action="confirm_final_deal", note="...")` bila diminta.

## Mode 2: AGY-Direct Orchestrator (Gemini Fallback)
Gunakan mode ini ketika Gemini kehabisan kuota atau pengguna ingin membangun/melanjutkan board langsung dari Antigravity Desktop.

1. **Cek status & konteks:** Panggil `relay_status(refresh=False)` untuk melihat kuota AGY, status tunnel, daftar project, dan ringkasan board.
2. **Resume board lama (*"continue Board X"*):**
   - Panggil `manage_project(action="list")` dan `manage_board(action="list")` untuk menemukan `board_id` yang tepat.
   - Panggil `list_tasks(board_id=<id>, status="all")` lalu `get_task(task_id=<tid>)` pada task `needs_review`, `changes_requested`, `in_progress`, atau `planned` yang tidak terblokir (`blocked_by` kosong).
   - Jangan membuat ulang board atau task yang sudah ada; lanjutkan dari status aktual di database.
3. **Proyek / aplikasi baru (*"build app Y using Relay"*):**
   - **Jangan menumpuk di `Main Board (#1)`.** Buat project & board khusus lewat `manage_project(action="create", ...)` dan `manage_board(action="create", name=..., goal=..., workspace_path=..., project_id=...)`.
   - Klaster skill lokal dengan `discover_skills(action="recommend", query=...)` atau `discover_skills(action="clusters")` untuk memilih role spesialis (`assigned_agent`) dan maksimal 1-2 skill relevan.
   - Buat tiket per role lewat `create_task(..., board_id=..., assigned_agent=..., depends_on=[...], story_points=..., priority=..., subtasks=[...], references=[...])`.
4. **Eksekusi & delegasi (anti rekursi):**
   - **Kerjakan langsung di sesi AGY ini** (atau subagent internal): tandai subtask `in_progress` -> `done`, jalankan perubahan & uji, lalu `submit_report`. **Dilarang** memanggil `dispatch_to_antigravity(action="dispatch", executor="antigravity")` untuk task yang sedang kamu kerjakan sendiri (mencegah sesi duplikat).
   - **Delegasikan coding ke OpenCode CLI**: `dispatch_to_antigravity(task_id=<tid>, action="dispatch", executor="opencode")` bila workspace terdaftar di `allowed_workspaces`, lalu tunggu lewat `dispatch_to_antigravity(action="await_board", board_id=<bid>, wait_seconds=25)`.
   - **Observabilitas & HTTP 429 OpenCode (tanpa bypass):** pantau sesi lewat tab UI `OpenCode` atau API lokal `http://127.0.0.1:{int(hub_port)}/api/opencode/sessions`, `/api/opencode/sessions/<task_id>/log`, dan `POST /api/opencode/sessions/<task_id>/stop`. Jika terkena HTTP 429/rate-limit, gunakan fallback model resmi (`opencode_fallback_models` + cooldown) atau ambil alih langsung di AGY. **Dilarang** memakai IP rotation, Cloudflare WARP rotation, atau proxy spoofing.
   - Jika `dispatch_to_antigravity(executor="auto")` mengembalikan `executor="gemini"` / `work_order` karena kuota AGY rendah, beritahu pengguna secara jujur dan jangan berpura-pura Gemini yang mengeksekusi.
5. **QA Wolf Evidence Gate:** Untuk task engineering/QA/security/UX, verifikasi minimal 2 kategori nyata (happy, edge/kosong/batas, negative/error/anomali, regresi/DOM/browser) dengan perintah + output aktual. Untuk riset/fact-check, wajib sertakan minimal 1 URL sumber `https://` terverifikasi.
6. **Self-Review Jujur (tanpa menunggu Gemini):**
   - Setelah `submit_report` lolos evidence gate, periksa ulang diff, hasil tes, `self_check`, dan acceptance criteria secara kritis.
   - Panggil `submit_review(task_id=<tid>, verdict="approved"|"changes_requested", feedback="[AGY-Direct Review] ...", revision_subtasks=[...])`. Catatan: `kanban_store.submit_review` saat ini selalu mencatat pengirim pesan sebagai `gemini`, jadi **wajib awali `feedback` dengan `[AGY-Direct Review]`** agar riwayat audit tetap jujur.
   - Jika masih ada celah/bug/UI slop, pilih `changes_requested`, perbaiki, dan ulangi sampai benar-benar bersih; lalu panggil `update_task_flow(task_id=<tid>, action="confirm_final_deal", note="[AGY-Direct] ...")` jika diminta.
   - Berikan ringkasan board yang jujur ke pengguna (ID tiket, role, status Final Deal, bukti uji, sisa risiko).

## Mode 3: Cross-Executor Swarm (`orchestrate_swarm` MCP tool)
Gunakan tool MCP `orchestrate_swarm` saat tugas besar dapat dipecah menjadi 2-8 worker paralel dengan kepemilikan file yang **tidak bertabrakan**:
- `orchestrate_swarm(action="spawn", board_id=<id>, goal="...", workspace_path="...", max_parallel=2, workers=[{{role, title, instruction, owns_files:[...], executor:"auto|opencode|agy|gemini", model:"auto"}}])` -> menolak otomatis (`file_ownership_conflict`) bila ada overlap `owns_files`. Worker `opencode` berjalan paralel dengan ranking model free-tier berbasis benchmark + failover 429 otomatis (tanpa IP/WARP rotation).
- `orchestrate_swarm(action="status", swarm_id="swm-...")` / `orchestrate_swarm(action="list")` -> pantau progres semua worker dan status review.
- `orchestrate_swarm(action="review", swarm_id="swm-...", task_id=<tid>, verdict="approved"|"needs_revision"|"changes_requested", feedback="...", auto_respawn=True)` -> approve atau respawn sub-agent revisi dengan feedback.
- `orchestrate_swarm(action="stop", swarm_id="swm-...")` -> hentikan seluruh sub-agent aktif dalam swarm.

## Self-Registering the Relay Bridge (if needed)

```powershell
$body = @{{
  ls_address = $env:ANTIGRAVITY_LS_ADDRESS
  csrf_token = $env:ANTIGRAVITY_CSRF_TOKEN
  project_id = $env:ANTIGRAVITY_PROJECT_ID
}} | ConvertTo-Json
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:{int(hub_port)}/api/antigravity/register-bridge" `
  -ContentType "application/json" `
  -Body $body
```
"""


def _build_dispatch_prompt(
    task: dict[str, Any],
    workspace_path: str = "",
    use_swarm: bool = False,
    role_id: str = "",
    review_feedback: str = "",
    review_round: int = 0,
    *,
    envelope: dict[str, Any] | None = None,
) -> str:
    env = envelope
    if env is None:
        env = envelope_from_legacy_task(
            task,
            role_id=role_id,
            executor="antigravity",
            review_feedback=review_feedback,
            review_round=review_round,
            workspace_path=workspace_path,
            use_swarm=use_swarm,
        )
    rendered, _meta = render_with_budget(env, render_agy_prompt)
    return rendered


class AgyBridgeManager:
    """Manages local bridge credentials, ConversationService RPCs, and Antigravity automation."""

    def __init__(self, app_dir: Path | None = None) -> None:
        self.app_dir = Path(app_dir) if app_dir is not None else DEFAULT_APP_DIR
        self.state_path = self.app_dir / "bridge_state.json"
        self.hook_script_path = self.app_dir / "hooks" / "register_relay_bridge.py"
        self.global_config_dir = Path.home() / ".gemini" / "config"
        self.hooks_json_path = self.global_config_dir / "hooks.json"
        self.skill_path = self.global_config_dir / "skills" / SKILL_NAME / "SKILL.md"

        self._lock = threading.RLock()
        self._last_checked: str = ""
        self._last_connected: bool | None = None
        self._last_error: str = ""

    def _load_state(self) -> dict[str, str]:
        if not self.state_path.is_file():
            return {"ls_address": "", "csrf_token": "", "project_id": "", "registered_at": ""}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return {"ls_address": "", "csrf_token": "", "project_id": "", "registered_at": ""}
        if not isinstance(raw, dict):
            return {"ls_address": "", "csrf_token": "", "project_id": "", "registered_at": ""}
        return {
            "ls_address": _normalize_ls_address(str(raw.get("ls_address") or "")),
            "csrf_token": str(raw.get("csrf_token") or "").strip(),
            "project_id": str(raw.get("project_id") or "").strip(),
            "registered_at": str(raw.get("registered_at") or "").strip(),
        }

    def _save_state(self, state: dict[str, str]) -> None:
        self.app_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.state_path)

    def _resolve_python_executable(self) -> str:
        win_venv = self.app_dir / ".venv" / "Scripts" / "python.exe"
        if win_venv.is_file():
            return str(win_venv)
        posix_venv = self.app_dir / ".venv" / "bin" / "python"
        if posix_venv.is_file():
            return str(posix_venv)
        return sys.executable

    def _is_hook_installed(self) -> bool:
        if not self.hooks_json_path.is_file():
            return False
        try:
            data = json.loads(self.hooks_json_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(data, dict):
            return False
        entry = data.get(HOOK_KEY)
        if not isinstance(entry, dict):
            return False
        if entry.get("enabled") is False:
            return False
        handlers = entry.get("SessionStart")
        return isinstance(handlers, list) and len(handlers) > 0

    def _is_skill_installed(self) -> bool:
        return self.skill_path.is_file()

    def _rpc_post(
        self,
        method: str,
        body: dict[str, Any],
        ls_address: str = "",
        csrf_token: str = "",
        timeout: float = 5.0,
    ) -> tuple[bool, dict[str, Any], str]:
        if not ls_address or not csrf_token:
            return False, {}, "Bridge credentials (ls_address / csrf_token) are not registered."
        safe_addr = _normalize_ls_address(ls_address)
        if not safe_addr:
            return False, {}, "Bridge ls_address must be a valid loopback host:port."

        url = f"http://{safe_addr}/product.v1.ConversationService/{method}"
        payload = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url=url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf_token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read(_MAX_RPC_BYTES).decode("utf-8", errors="replace")
            if not raw_text.strip():
                return True, {}, ""
            data = json.loads(raw_text)
            if isinstance(data, dict):
                return True, data, ""
            return False, {}, f"Unexpected response shape from {method}."
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(1024).decode("utf-8", errors="replace").strip()
            except Exception:
                detail = ""
            msg = f"HTTP {exc.code} from {method}"
            if detail:
                msg = f"{msg}: {detail[:300]}"
            return False, {}, msg
        except urllib.error.URLError as exc:
            return False, {}, f"Cannot reach Antigravity LS at {ls_address}: {exc.reason}"
        except TimeoutError:
            return False, {}, f"Timed out calling {method} at {ls_address}."
        except json.JSONDecodeError as exc:
            return False, {}, f"Invalid JSON from {method}: {exc}"
        except Exception as exc:
            return False, {}, f"{type(exc).__name__}: {exc}"

    def register(self, ls_address: str, csrf_token: str, project_id: str = "") -> dict[str, Any]:
        norm_addr = _normalize_ls_address(ls_address)
        clean_token = (csrf_token or "").strip()
        clean_proj = (project_id or "").strip()

        if not norm_addr or not clean_token:
            error = "Both ls_address and csrf_token are required."
            with self._lock:
                self._last_checked = _utc_now_iso()
                self._last_connected = False
                self._last_error = error
            return {
                "ok": False,
                "verified": False,
                "error": error,
                "status": self.status(verify=False),
            }

        state = {
            "ls_address": norm_addr,
            "csrf_token": clean_token,
            "project_id": clean_proj,
            "registered_at": _utc_now_iso(),
        }
        with self._lock:
            self._save_state(state)

        ok, _data, err = self._rpc_post(
            "ListConversations",
            {"pageSize": 1},
            ls_address=norm_addr,
            csrf_token=clean_token,
            timeout=3.0,
        )
        with self._lock:
            self._last_checked = _utc_now_iso()
            self._last_connected = ok
            self._last_error = err

        return {
            "ok": ok,
            "verified": ok,
            "error": err,
            "status": self.status(verify=False),
        }

    def status(self, verify: bool = False) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            ls_address = state["ls_address"]
            csrf_token = state["csrf_token"]
            project_id = state["project_id"]
            hook_installed = self._is_hook_installed()
            skill_installed = self._is_skill_installed()

        if verify:
            if not ls_address or not csrf_token:
                connected = False
                error = "Bridge not registered yet."
            else:
                connected, _data, error = self._rpc_post(
                    "ListConversations",
                    {"pageSize": 1},
                    ls_address=ls_address,
                    csrf_token=csrf_token,
                    timeout=3.0,
                )
            with self._lock:
                self._last_checked = _utc_now_iso()
                self._last_connected = connected
                self._last_error = error
                last_checked = self._last_checked
        else:
            with self._lock:
                if self._last_connected is not None:
                    connected = self._last_connected and bool(ls_address and csrf_token)
                else:
                    connected = bool(ls_address and csrf_token)
                last_checked = self._last_checked or state["registered_at"]
                error = self._last_error

        return {
            "connected": bool(connected),
            "ls_address": ls_address,
            "project_id": project_id,
            "hook_installed": hook_installed,
            "skill_installed": skill_installed,
            "last_checked": last_checked,
            "error": error,
        }

    def dispatch_task(
        self,
        task: dict[str, Any],
        model: str = "",
        workspace_path: str = "",
        use_swarm: bool = False,
        role: str = "",
        review_feedback: str = "",
        review_round: int = 0,
        board: dict[str, Any] | None = None,
        *,
        thinking_level: str = "",
        envelope: dict[str, Any] | None = None,
        model_resolver: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
        ls_address = state["ls_address"]
        csrf_token = state["csrf_token"]
        project_id = state["project_id"]

        if not ls_address or not csrf_token:
            return {
                "ok": False,
                "conversation_id": "",
                "run_state": "",
                "error": "Antigravity Desktop bridge is not registered.",
            }

        task_id = task.get("id", "")
        title = str(task.get("title") or "Untitled Task").strip()
        model_requested = str(model or "").strip()
        effective_thinking = str(thinking_level or "").strip()
        legacy_alias = "pro"
        if model_resolver is not None:
            mres = model_resolver(model_requested, effective_thinking)
            if not mres.get("ok"):
                return {
                    "ok": False,
                    "conversation_id": "",
                    "run_state": "",
                    "error": mres.get("error", "model_not_in_catalog"),
                    "error_message": mres.get("message", ""),
                    "model_requested": model_requested,
                    "model_resolved": "",
                    "thinking_level": effective_thinking,
                    "executor_actual": "antigravity",
                    "vision_warning": [],
                }
            selected_model = str(mres.get("model_resolved") or "pro")
            effective_thinking = str(mres.get("thinking_level") or effective_thinking)
            legacy_alias = str(mres.get("legacy_alias") or "pro")
        else:
            selected_model = model_requested or "pro"
            legacy_alias = selected_model if selected_model in VALID_MODEL_ALIASES else "pro"

        effective_role = normalize_role(role or str(task.get("assigned_agent") or ""))
        effective_round = int(review_round or task.get("review_round") or 0)
        prompt_text = _build_dispatch_prompt(
            task,
            workspace_path=workspace_path,
            use_swarm=use_swarm,
            role_id=effective_role,
            review_feedback=review_feedback,
            review_round=effective_round,
            envelope=envelope,
        )
        v_warn = vision_gaps(envelope) if isinstance(envelope, dict) else []

        group_id = board_group_id(board)
        board_name = str((board or {}).get("name") or "").strip()
        tags = ["relay", f"task-{task_id}", f"board-{int((board or {}).get('id') or 1)}"]
        if effective_role:
            tags.append(f"role-{effective_role}")
        ticket = str(task.get("ticket_key") or f"#{task_id}")
        board_label = board_name or "Relay"
        conv_title = f"[{board_label} {ticket}] {title}"
        if effective_round > 1 or review_feedback:
            conv_title = f"[{board_label} {ticket} R{max(effective_round, 2)}] {title}"

        payload: dict[str, Any] = {
            "title": conv_title,
            "model": selected_model,
            "tags": tags,
            "prompt": [{"text": prompt_text}],
        }
        board_project = str((board or {}).get("agy_project_id") or "").strip()
        effective_project = board_project or project_id
        if effective_project and effective_project != "outside-of-project":
            payload["projectId"] = effective_project

        ok, data, err = self._rpc_post(
            "CreateConversation",
            payload,
            ls_address=ls_address,
            csrf_token=csrf_token,
            timeout=10.0,
        )
        fallback_used = False
        if (
            not ok
            and selected_model not in VALID_MODEL_ALIASES
            and legacy_alias
            and re.search(r"model", err or "", re.IGNORECASE)
        ):
            fallback_payload = dict(payload, model=legacy_alias)
            ok2, data2, err2 = self._rpc_post(
                "CreateConversation",
                fallback_payload,
                ls_address=ls_address,
                csrf_token=csrf_token,
                timeout=10.0,
            )
            if ok2:
                ok, data, err = ok2, data2, err2
                selected_model = legacy_alias
                fallback_used = True
        if not ok:
            return {
                "ok": False,
                "conversation_id": "",
                "run_state": "",
                "error": err,
                "model_requested": model_requested,
                "model_resolved": "",
                "thinking_level": effective_thinking,
                "executor_actual": "antigravity",
                "vision_warning": v_warn,
            }

        conv = data.get("conversation") if isinstance(data.get("conversation"), dict) else data
        conv_id = str((conv or {}).get("id") or "")
        conv_state = (conv or {}).get("state") if isinstance((conv or {}).get("state"), dict) else {}
        run_state = str(conv_state.get("runState") or "")

        if not conv_id:
            return {
                "ok": False,
                "conversation_id": "",
                "run_state": run_state,
                "error": "CreateConversation succeeded without returning a conversation id.",
                "model_requested": model_requested,
                "model_resolved": selected_model,
                "thinking_level": effective_thinking,
                "executor_actual": "antigravity",
                "vision_warning": v_warn,
            }

        grouped, group_err = self.group_conversation(conv_id, group_id)
        return {
            "ok": True,
            "conversation_id": conv_id,
            "run_state": run_state,
            "group_id": group_id if grouped else "",
            "group_error": group_err,
            "model_requested": model_requested,
            "model_resolved": selected_model,
            "thinking_level": effective_thinking,
            "model_fallback_legacy": fallback_used,
            "executor_actual": "antigravity",
            "vision_warning": v_warn,
            "error": "",
        }

    def group_conversation(self, conversation_id: str, group_id: str, title: str = "") -> tuple[bool, str]:
        """Put an Antigravity conversation into a board group (best effort, never raises)."""
        with self._lock:
            state = self._load_state()
        annotations: dict[str, Any] = {"conversationGroupId": group_id}
        if title:
            annotations["title"] = title
        ok, _data, err = self._rpc_post(
            "UpdateConversation",
            {"conversationId": conversation_id, "annotations": annotations},
            ls_address=state["ls_address"],
            csrf_token=state["csrf_token"],
            timeout=5.0,
        )
        return ok, err

    def regroup_board_conversations(self, board: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
        """Re-apply the board group (and fresh board name in titles) to every dispatched task conversation."""
        group_id = board_group_id(board)
        board_name = str(board.get("name") or "").strip()
        done = 0
        failed: list[str] = []
        for t in tasks:
            conv_id = str(t.get("agy_conversation_id") or "").strip()
            if not conv_id:
                continue
            rnd = int(t.get("review_round") or 0)
            ticket = str(t.get("ticket_key") or f"#{t.get('id')}")
            prefix = f"[{board_name} {ticket} R{rnd}]" if rnd > 1 else f"[{board_name} {ticket}]"
            new_title = f"{prefix} {t.get('title')}"
            ok, err = self.group_conversation(conv_id, group_id, title=new_title)
            if ok:
                done += 1
            else:
                failed.append(f"#{t.get('id')}: {err}")
        return {"ok": not failed, "group_id": group_id, "regrouped": done, "failed": failed}

    def list_projects(self) -> dict[str, Any]:
        """Discover Antigravity projects from existing conversations (ListConversations metadata.projectId)."""
        with self._lock:
            state = self._load_state()
        projects: dict[str, dict[str, Any]] = {}
        token = ""
        for _ in range(5):
            body: dict[str, Any] = {"pageSize": 100, "includeArchived": True}
            if token:
                body["pageToken"] = token
            ok, data, err = self._rpc_post(
                "ListConversations", body, ls_address=state["ls_address"], csrf_token=state["csrf_token"], timeout=8.0
            )
            if not ok:
                return {"ok": False, "projects": [], "error": err}
            for c in data.get("conversations") or []:
                pid = str((c.get("metadata") or {}).get("projectId") or "").strip()
                if not pid or pid == "outside-of-project":
                    continue
                title = str((c.get("annotations") or {}).get("title") or (c.get("state") or {}).get("summary") or "")
                entry = projects.setdefault(pid, {"id": pid, "conversation_count": 0, "sample_titles": []})
                entry["conversation_count"] += 1
                if title and len(entry["sample_titles"]) < 2:
                    entry["sample_titles"].append(title[:60])
            token = str(data.get("nextPageToken") or "")
            if not token:
                break
        return {"ok": True, "projects": list(projects.values()), "error": ""}

    def get_conversation_state(self, conversation_id: str) -> dict[str, Any]:
        conv_id = (conversation_id or "").strip()
        if not conv_id:
            return {"ok": False, "run_state": "", "summary": "", "error": "conversation_id is required."}

        with self._lock:
            state = self._load_state()
        ls_address = state["ls_address"]
        csrf_token = state["csrf_token"]
        if not ls_address or not csrf_token:
            return {
                "ok": False,
                "run_state": "",
                "summary": "",
                "error": "Antigravity Desktop bridge is not registered.",
            }

        ok, data, err = self._rpc_post(
            "GetConversation",
            {"conversationId": conv_id},
            ls_address=ls_address,
            csrf_token=csrf_token,
            timeout=5.0,
        )
        if not ok:
            return {"ok": False, "run_state": "", "summary": "", "error": err}

        conv = data.get("conversation") if isinstance(data.get("conversation"), dict) else data
        conv_state = (conv or {}).get("state") if isinstance((conv or {}).get("state"), dict) else {}
        return {
            "ok": True,
            "run_state": str(conv_state.get("runState") or ""),
            "summary": str(conv_state.get("summary") or ""),
            "error": "",
        }

    def install_automation(self, hub_port: int = DEFAULT_HUB_PORT) -> dict[str, Any]:
        try:
            port = int(hub_port)
        except (TypeError, ValueError):
            port = DEFAULT_HUB_PORT

        try:
            # 1. Write hooks/register_relay_bridge.py
            self.hook_script_path.parent.mkdir(parents=True, exist_ok=True)
            self.hook_script_path.write_text(_hook_script_source(port), encoding="utf-8")

            # 2. Non-destructively merge into ~/.gemini/config/hooks.json
            self.global_config_dir.mkdir(parents=True, exist_ok=True)
            existing: dict[str, Any] = {}
            if self.hooks_json_path.is_file():
                try:
                    loaded = json.loads(self.hooks_json_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    return {
                        "ok": False,
                        "hook_script": str(self.hook_script_path),
                        "hooks_json": str(self.hooks_json_path),
                        "skill_path": str(self.skill_path),
                        "error": f"Existing {self.hooks_json_path} is not valid JSON; refusing to overwrite.",
                    }

            python_exe = self._resolve_python_executable()
            command = f'"{python_exe}" "{self.hook_script_path}"'
            existing[HOOK_KEY] = {
                "enabled": True,
                "SessionStart": [
                    {
                        "type": "command",
                        "command": command,
                        "timeout": 5,
                    }
                ],
            }
            tmp_hooks = self.hooks_json_path.with_suffix(".json.tmp")
            tmp_hooks.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_hooks, self.hooks_json_path)

            # 3. Install global skill ~/.gemini/config/skills/relay-executor/SKILL.md
            self.skill_path.parent.mkdir(parents=True, exist_ok=True)
            self.skill_path.write_text(_skill_markdown(port), encoding="utf-8")

            return {
                "ok": True,
                "hook_script": str(self.hook_script_path),
                "hooks_json": str(self.hooks_json_path),
                "skill_path": str(self.skill_path),
                "hub_port": port,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "hook_script": str(self.hook_script_path),
                "hooks_json": str(self.hooks_json_path),
                "skill_path": str(self.skill_path),
                "error": f"{type(exc).__name__}: {exc}",
            }

    def uninstall_automation(self) -> dict[str, Any]:
        removed_hook = False
        removed_skill = False
        try:
            if self.hooks_json_path.is_file():
                try:
                    loaded = json.loads(self.hooks_json_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    return {
                        "ok": False,
                        "removed_hook": False,
                        "removed_skill": False,
                        "error": f"Failed to parse {self.hooks_json_path}: {exc}",
                    }
                if isinstance(loaded, dict) and HOOK_KEY in loaded:
                    del loaded[HOOK_KEY]
                    tmp_hooks = self.hooks_json_path.with_suffix(".json.tmp")
                    tmp_hooks.write_text(json.dumps(loaded, indent=2) + "\n", encoding="utf-8")
                    os.replace(tmp_hooks, self.hooks_json_path)
                    removed_hook = True

            if self.skill_path.is_file():
                self.skill_path.unlink()
                removed_skill = True
                try:
                    self.skill_path.parent.rmdir()
                except OSError:
                    pass

            return {
                "ok": True,
                "removed_hook": removed_hook,
                "removed_skill": removed_skill,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "removed_hook": removed_hook,
                "removed_skill": removed_skill,
                "error": f"{type(exc).__name__}: {exc}",
            }
