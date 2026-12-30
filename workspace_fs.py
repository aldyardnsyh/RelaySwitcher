"""Sandboxed local workspace filesystem operations for pure-Gemini execution via Relay MCP.

Fail-closed by design:
- Only allows access inside explicitly registered roots (board.workspace_path or config.allowed_workspaces).
- Blocks path traversal and symlink escapes via Path.resolve().is_relative_to().
- Blocks sensitive files (secrets, .env*, keys, Relay config.json / hub.db).
- Bounds read/write/search sizes so prompts and logs stay compact.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

MAX_READ_BYTES = 64 * 1024
MAX_READ_LINES = 500
MAX_WRITE_BYTES = 128 * 1024
MAX_LIST_ITEMS = 200
MAX_SEARCH_HITS = 60

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next"}
SENSITIVE_NAMES = {"config.json", "hub.db", "hub.db-wal", "hub.db-shm", "bridge_state.json", "cloudflared.pid"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx")
WINDOWS_RESERVED_DEVICES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _has_forbidden_windows_component(raw_path: str) -> str:
    s = str(raw_path or "")
    if "\x00" in s:
        return "Path mengandung null byte."
    # Reject alternate data streams (colon outside Windows drive prefix like C:\)
    check = s[2:] if len(s) >= 2 and s[1] == ":" and s[0].isalpha() else s
    if ":" in check:
        return "Alternate Data Stream (:) tidak diizinkan."
    if s.startswith("\\\\") or s.startswith("//"):
        return "Path UNC tidak diizinkan."
    parts = s.replace("\\", "/").split("/")
    for idx, comp in enumerate(parts):
        if not comp:
            continue
        if idx == 0 and len(comp) == 2 and comp[1] == ":" and comp[0].isalpha():
            continue
        if comp != comp.rstrip(" ."):
            return f"Komponen path berakhiran titik/spasi tidak diizinkan ('{comp}')."
        stem = comp.split(".", 1)[0].lower()
        if stem in WINDOWS_RESERVED_DEVICES:
            return f"Nama device Windows terlarang tidak diizinkan ('{comp}')."
    return ""


def validate_path_in_roots(location: str, allowed_roots: list[str | Path]) -> tuple[Path | None, str]:
    """Validate that an arbitrary local path resolves strictly inside allowed_roots and is not sensitive."""
    raw = str(location or "").strip()
    if not raw:
        return None, "Path lokasi kosong."
    win_err = _has_forbidden_windows_component(raw)
    if win_err:
        return None, win_err
    roots = _normalize_roots(allowed_roots)
    if not roots:
        return None, "Belum ada folder workspace yang diizinkan."
    try:
        target = Path(raw).expanduser().resolve()
    except Exception as exc:
        return None, f"Path tidak valid: {exc}"
    matched = False
    for ar in roots:
        try:
            if target == ar or target.is_relative_to(ar):
                matched = True
                break
        except ValueError:
            continue
    if not matched:
        return None, f"Akses ditolak: '{target}' di luar folder workspace yang diizinkan."
    if _is_sensitive(target):
        return None, f"Akses ditolak: file sensitif/kredensial ('{target.name}')."
    return target, ""


def _is_sensitive(path: Path) -> bool:
    name = path.name.lower()
    if name in SENSITIVE_NAMES:
        return True
    if name == ".env" or name.startswith(".env."):
        return True
    if name.startswith("id_rsa") or name.startswith("id_ed25519"):
        return True
    if name.endswith(SENSITIVE_SUFFIXES):
        return True
    parts = {p.lower() for p in path.parts}
    if ".ssh" in parts or ".aws" in parts or ".gnupg" in parts:
        return True
    return False


def _normalize_roots(allowed_roots: list[str | Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for raw in allowed_roots:
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            p = Path(s).expanduser().resolve()
        except Exception:
            continue
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _resolve_allowed(root_str: str, rel_path: str, allowed_roots: list[str | Path]) -> tuple[Path | None, Path | None, str]:
    roots = _normalize_roots(allowed_roots)
    if not roots:
        return None, None, (
            "Belum ada folder workspace yang diizinkan. Isi 'Workspace Path' pada Edit Board "
            "atau tambahkan folder di Pengaturan -> Folder Workspace Diizinkan."
        )
    if not (root_str or "").strip():
        return None, None, f"Parameter 'root' wajib diisi. Folder yang diizinkan: {[str(r) for r in roots]}"

    try:
        root = Path(root_str).expanduser().resolve()
    except Exception as exc:
        return None, None, f"Path root tidak valid: {exc}"

    matched_root = None
    for ar in roots:
        try:
            if root == ar or root.is_relative_to(ar):
                matched_root = ar
                break
        except ValueError:
            continue
    if matched_root is None:
        return None, None, (
            f"Akses ditolak: '{root}' tidak terdaftar di allowed_workspaces maupun workspace_path board. "
            f"Diizinkan: {[str(r) for r in roots]}"
        )

    clean_rel = (rel_path or "").strip()
    if clean_rel:
        win_err = _has_forbidden_windows_component(clean_rel)
        if win_err:
            return None, None, f"Akses ditolak: {win_err}"
    target = root if not clean_rel else (root / clean_rel).resolve()
    try:
        if target != root and not target.is_relative_to(root):
            return None, None, f"Akses ditolak: path traversal terdeteksi ('{rel_path}')."
        if target != matched_root and not target.is_relative_to(matched_root):
            return None, None, f"Akses ditolak: path keluar dari batas workspace."
    except ValueError:
        return None, None, "Akses ditolak: path lintas drive tidak diizinkan."

    if _is_sensitive(target):
        return None, None, f"Akses ditolak: file sensitif/kredensial tidak boleh diakses ('{target.name}')."

    return root, target, ""


def run_workspace_fs(
    action: str,
    allowed_roots: list[str | Path],
    *,
    root: str = "",
    path: str = "",
    content: str = "",
    target_text: str = "",
    replacement_text: str = "",
    query: str = "",
    start_line: int = 1,
    end_line: int = 300,
) -> dict[str, Any]:
    act = str(action or "").strip().lower()
    if act == "list_roots":
        roots = _normalize_roots(allowed_roots)
        return {"ok": True, "roots": [str(r) for r in roots]}

    resolved_root, target, err = _resolve_allowed(root, path, allowed_roots)
    if err or resolved_root is None or target is None:
        return {"ok": False, "error": err or "Akses ditolak."}

    if act == "list":
        if not target.exists():
            return {"ok": False, "error": f"Folder tidak ditemukan: {target}"}
        if not target.is_dir():
            return {"ok": False, "error": f"Bukan folder: {target}"}
        items: list[dict[str, Any]] = []
        for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if entry.name in SKIP_DIRS or _is_sensitive(entry):
                continue
            rel = str(entry.relative_to(resolved_root)).replace("\\", "/")
            items.append({"name": entry.name, "path": rel, "type": "dir" if entry.is_dir() else "file"})
            if len(items) >= MAX_LIST_ITEMS:
                break
        return {"ok": True, "root": str(resolved_root), "path": str(target), "count": len(items), "items": items}

    if act == "read":
        if not target.is_file():
            return {"ok": False, "error": f"File tidak ditemukan: {target}"}
        if target.stat().st_size > MAX_READ_BYTES * 4:
            return {"ok": False, "error": f"File terlalu besar (> {MAX_READ_BYTES * 4} bytes)."}
        raw = target.read_text(encoding="utf-8", errors="replace")
        lines = raw.splitlines()
        s = max(1, int(start_line or 1))
        e = min(len(lines), max(s, min(int(end_line or MAX_READ_LINES), s + MAX_READ_LINES - 1)))
        snippet = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))
        if len(snippet.encode("utf-8")) > MAX_READ_BYTES:
            snippet = snippet[:MAX_READ_BYTES] + "\n... [truncated]"
        return {
            "ok": True,
            "path": str(target.relative_to(resolved_root)).replace("\\", "/"),
            "total_lines": len(lines),
            "range": [s, e],
            "content": snippet,
        }

    if act == "write":
        encoded = (content or "").encode("utf-8")
        if len(encoded) > MAX_WRITE_BYTES:
            return {"ok": False, "error": f"Konten melebihi batas {MAX_WRITE_BYTES} bytes."}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content or "", encoding="utf-8")
        return {
            "ok": True,
            "path": str(target.relative_to(resolved_root)).replace("\\", "/"),
            "bytes_written": len(encoded),
        }

    if act == "edit":
        if not target.is_file():
            return {"ok": False, "error": f"File tidak ditemukan: {target}"}
        if not target_text:
            return {"ok": False, "error": "target_text wajib diisi untuk action='edit'."}
        original = target.read_text(encoding="utf-8", errors="replace")
        count = original.count(target_text)
        if count == 0:
            return {"ok": False, "error": "target_text tidak ditemukan di dalam file."}
        if count > 1:
            return {"ok": False, "error": f"target_text cocok {count} kali; beri konteks sekitar agar unik."}
        updated = original.replace(target_text, replacement_text, 1)
        target.write_text(updated, encoding="utf-8")
        return {
            "ok": True,
            "path": str(target.relative_to(resolved_root)).replace("\\", "/"),
            "replaced": 1,
        }

    if act == "search":
        q = (query or "").strip().lower()
        if not q:
            return {"ok": False, "error": "Parameter 'query' wajib diisi untuk action='search'."}
        if not target.is_dir():
            return {"ok": False, "error": f"Folder tidak ditemukan: {target}"}
        hits: list[dict[str, Any]] = []
        for cur_root, dirs, files in os.walk(target):
            dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS]
            for fn in sorted(files):
                fp = Path(cur_root) / fn
                try:
                    resolved_fp = fp.resolve()
                    if not resolved_fp.is_relative_to(resolved_root):
                        continue
                except Exception:
                    continue
                if _is_sensitive(fp) or _is_sensitive(resolved_fp):
                    continue
                try:
                    if resolved_fp.stat().st_size > 256 * 1024:
                        continue
                    text = resolved_fp.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                for idx, line in enumerate(text.splitlines(), 1):
                    if q in line.lower():
                        hits.append(
                            {
                                "path": str(fp.relative_to(resolved_root)).replace("\\", "/"),
                                "line": idx,
                                "text": line.strip()[:180],
                            }
                        )
                        if len(hits) >= MAX_SEARCH_HITS:
                            return {"ok": True, "count": len(hits), "truncated": True, "hits": hits}
        return {"ok": True, "count": len(hits), "truncated": False, "hits": hits}

    return {"ok": False, "error": f"Aksi tidak dikenal: '{action}'. Gunakan list_roots|list|read|write|edit|search."}
