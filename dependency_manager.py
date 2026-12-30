"""Dependency readiness inspector and safe 1-click provisioner for RelaySwitcher."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from cloudflared_manager import get_cloudflared_version, locate_cloudflared

CLOUDFLARED_RELEASE_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
MIN_CLOUDFLARED_BYTES = 1_000_000
MAX_CLOUDFLARED_BYTES = 120 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 45.0
MAX_REDIRECTS = 5
MCP_SERVER_NAME = "gemini-agy-hub"


def _validate_download_url(url: str) -> str:
    """Enforce HTTPS + exact allowlisted host for official cloudflared binary downloads."""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Skema URL tidak diizinkan: {parsed.scheme or 'kosong'}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_DOWNLOAD_HOSTS:
        raise ValueError(f"Host unduhan tidak diizinkan: {host or 'kosong'}")
    return str(url).strip()


class _AllowlistedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow HTTPS redirects ONLY to Cloudflare/GitHub official release hosts."""

    def __init__(self, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self._redirects = 0
        self._max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._redirects += 1
        if self._redirects > self._max_redirects:
            raise urllib.error.URLError("Terlalu banyak redirect saat mengunduh cloudflared.")
        safe_url = _validate_download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, safe_url)


def _default_download_cloudflared(url: str, dest_tmp: Path) -> None:
    safe_url = _validate_download_url(url)
    opener = urllib.request.build_opener(_AllowlistedRedirectHandler())
    req = urllib.request.Request(
        safe_url,
        headers={"User-Agent": "RelaySwitcher-DependencyManager/5.1"},
    )
    total = 0
    with opener.open(req, timeout=DOWNLOAD_TIMEOUT_SECONDS) as resp:
        _validate_download_url(resp.geturl())
        with dest_tmp.open("wb") as fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_CLOUDFLARED_BYTES:
                    raise ValueError("Ukuran file melebihi batas aman (120 MB).")
                fh.write(chunk)


def _default_verify_binary(path: Path) -> tuple[bool, str]:
    """Verify downloaded binary responds to `--version` cleanly (no shell)."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        res = subprocess.run(
            [str(path), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            shell=False,
            creationflags=creationflags,
        )
        out = ((res.stdout or "") + " " + (res.stderr or "")).strip()
        first = out.splitlines()[0].strip() if out else ""
        if res.returncode == 0 and first:
            return (True, first[:120])
        return (False, first[:120] or f"exit {res.returncode}")
    except Exception as exc:
        return (False, f"{type(exc).__name__}: {exc}")


def _resolve_opencode_config_path() -> Path:
    override = str(os.environ.get("OPENCODE_CONFIG", "")).strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "opencode" / "opencode.json"


def _resolve_opencode_cli() -> str:
    override = str(os.environ.get("OPENCODE_CLI", "")).strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("opencode") or ""
    if not found:
        return ""
    path = Path(found)
    if path.suffix.lower() in (".cmd", ".bat"):
        direct = path.parent / "node_modules" / "opencode-ai" / "bin" / "opencode.exe"
        if direct.is_file():
            return str(direct)
    return found


def _resolve_agy_cli() -> str:
    candidates = [
        Path.home() / ".gemini" / "bin" / "agy.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Antigravity" / "agy.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("agy") or ""


def _read_json_file(path: Path) -> tuple[dict[str, Any] | None, str]:
    if not path.is_file():
        return (None, "")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return (data, "")
        return (None, "bukan objek JSON")
    except Exception as exc:
        return (None, str(exc))


def _check_mcp_entry_present(config_path: Path, server_name: str = MCP_SERVER_NAME) -> tuple[bool, str]:
    data, _err = _read_json_file(config_path)
    if not data:
        return (False, "")
    mcp_servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else None
    mcp = data.get("mcp") if isinstance(data.get("mcp"), dict) else None
    entry = None
    if mcp is not None and isinstance(mcp.get(server_name), dict):
        entry = mcp[server_name]
    elif mcp_servers is not None and isinstance(mcp_servers.get(server_name), dict):
        entry = mcp_servers[server_name]
    if not isinstance(entry, dict):
        return (False, "")
    enabled = entry.get("enabled", True) is not False
    url = str(entry.get("url") or entry.get("serverUrl") or "").strip()
    return (bool(enabled and url), url)


def _check_agy_hook_installed() -> bool:
    hooks_path = Path.home() / ".gemini" / "config" / "hooks.json"
    data, _err = _read_json_file(hooks_path)
    if not data:
        return False
    raw = json.dumps(data).lower()
    return "relay" in raw or "bridge" in raw


class DependencyManager:
    """Inspects local RelaySwitcher dependencies and provisions cloudflared/OpenCode MCP safely."""

    def __init__(
        self,
        app_dir: Path | None = None,
        data_dir: Path | None = None,
        local_port: int = 8765,
    ) -> None:
        self.app_dir = Path(app_dir).resolve() if app_dir is not None else Path(__file__).parent.resolve()
        self.data_dir = Path(data_dir).resolve() if data_dir is not None else self.app_dir
        self.local_port = int(local_port or 8765)
        self._install_lock = threading.Lock()
        self._version_cache_key: tuple[str, float, int] | None = None
        self._version_cache_val: str = ""

    def managed_cloudflared_path(self) -> Path:
        return self.data_dir / "bin" / "cloudflared.exe"

    def _cached_version(self, path_str: str | None) -> str:
        if not path_str:
            return ""
        try:
            st = Path(path_str).stat()
            key = (path_str, float(st.st_mtime), int(st.st_size))
        except Exception:
            return ""
        if self._version_cache_key == key and self._version_cache_val:
            return self._version_cache_val
        ver = get_cloudflared_version(path_str)
        if ver:
            self._version_cache_key = key
            self._version_cache_val = ver
        return ver

    def get_status(self) -> dict[str, Any]:
        """Fast non-blocking local status check (zero network I/O)."""
        cf_path, cf_source = locate_cloudflared(app_dir=self.app_dir, data_dir=self.data_dir)
        cf_version = self._cached_version(cf_path)

        agy_cli = _resolve_agy_cli()
        agy_mcp_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
        agy_mcp_ok, _agy_url = _check_mcp_entry_present(agy_mcp_path)
        agy_hook_ok = _check_agy_hook_installed()
        agy_skill_path = Path.home() / ".gemini" / "config" / "skills" / "relay-executor" / "SKILL.md"
        agy_skill_ok = agy_skill_path.is_file()

        oc_cli = _resolve_opencode_cli()
        oc_cfg_path = _resolve_opencode_config_path()
        oc_mcp_ok, oc_mcp_url = _check_mcp_entry_present(oc_cfg_path)

        return {
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "cloudflared": {
                "found": bool(cf_path),
                "source": cf_source,  # bundled | managed | system | missing
                "path": cf_path or "",
                "version": cf_version,
                "managed_target_path": str(self.managed_cloudflared_path()),
            },
            "antigravity": {
                "cli_found": bool(agy_cli),
                "cli_path": agy_cli,
                "mcp_configured": agy_mcp_ok,
                "hook_installed": agy_hook_ok,
                "skill_installed": agy_skill_ok,
                "ready": bool(agy_cli and agy_mcp_ok),
            },
            "opencode": {
                "cli_found": bool(oc_cli),
                "cli_path": oc_cli,
                "config_path": str(oc_cfg_path),
                "config_exists": oc_cfg_path.is_file(),
                "mcp_configured": oc_mcp_ok,
                "mcp_url": oc_mcp_url,
                "ready": bool(oc_cli and oc_mcp_ok),
            },
            "gemini": {
                "needs_manual_paste": True,
                "remote_mcp_supported": True,
                "hint": "Salin URL HTTPS Tunnel beserta token dari tab Koneksi, lalu tempel di menu Connectors Gemini.",
            },
        }

    def install_cloudflared(
        self,
        download_fn: Callable[[str, Path], None] | None = None,
        verify_fn: Callable[[Path], tuple[bool, str]] | None = None,
    ) -> dict[str, Any]:
        """Download official cloudflared.exe into DATA_DIR/bin with strict host/PE/version checks."""
        if not self._install_lock.acquire(blocking=False):
            return {
                "ok": False,
                "source": "missing",
                "path": "",
                "version": "",
                "bytes": 0,
                "error": "Proses unduhan cloudflared sedang berjalan.",
            }
        target = self.managed_cloudflared_path()
        tmp = target.with_name("cloudflared.exe.tmp")
        try:
            _validate_download_url(CLOUDFLARED_RELEASE_URL)
            target.parent.mkdir(parents=True, exist_ok=True)
            if tmp.exists():
                tmp.unlink(missing_ok=True)

            dl = download_fn or _default_download_cloudflared
            dl(CLOUDFLARED_RELEASE_URL, tmp)

            if not tmp.is_file():
                raise ValueError("File unduhan tidak ditemukan setelah selesai.")
            size = int(tmp.stat().st_size)
            if size < MIN_CLOUDFLARED_BYTES:
                raise ValueError(f"Ukuran file terlalu kecil ({size} byte, minimal {MIN_CLOUDFLARED_BYTES}).")
            with tmp.open("rb") as fh:
                magic = fh.read(2)
            if magic != b"MZ":
                raise ValueError("Header binary Windows (MZ/PE) tidak valid.")

            verifier = verify_fn or _default_verify_binary
            ver_ok, ver_text = verifier(tmp)
            if not ver_ok:
                raise ValueError(f"Verifikasi cloudflared --version gagal: {ver_text}")

            os.replace(tmp, target)
            self._version_cache_key = None
            self._version_cache_val = ""
            return {
                "ok": True,
                "source": "managed",
                "path": str(target),
                "version": ver_text,
                "bytes": size,
                "error": "",
            }
        except Exception as exc:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            existing_path, existing_source = locate_cloudflared(app_dir=self.app_dir, data_dir=self.data_dir)
            return {
                "ok": False,
                "source": existing_source,
                "path": existing_path or "",
                "version": self._cached_version(existing_path),
                "bytes": 0,
                "error": f"Gagal memasang cloudflared: {exc}",
            }
        finally:
            self._install_lock.release()

    def configure_opencode_mcp(self, mcp_url: str | None = None) -> dict[str, Any]:
        """Non-destructively merge RelaySwitcher remote MCP entry into OpenCode config (with .bak backup)."""
        url = str(mcp_url or f"http://127.0.0.1:{self.local_port}/mcp").strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return {
                "ok": False,
                "path": "",
                "backup_path": "",
                "changed": False,
                "mcp_url": url,
                "error": "URL MCP tidak valid (harus http:// atau https://).",
            }

        cfg_path = _resolve_opencode_config_path()
        data: dict[str, Any] = {}
        existed = cfg_path.is_file()
        if existed:
            loaded, err = _read_json_file(cfg_path)
            if loaded is None:
                return {
                    "ok": False,
                    "path": str(cfg_path),
                    "backup_path": "",
                    "changed": False,
                    "mcp_url": url,
                    "error": f"Config OpenCode bukan JSON valid: {err}",
                }
            data = loaded

        mcp = data.get("mcp")
        if not isinstance(mcp, dict):
            mcp = {}
        desired = {"type": "remote", "url": url, "enabled": True}
        current = mcp.get(MCP_SERVER_NAME)
        if (
            isinstance(current, dict)
            and current.get("type") == "remote"
            and current.get("url") == url
            and current.get("enabled") is True
        ):
            return {
                "ok": True,
                "path": str(cfg_path),
                "backup_path": "",
                "changed": False,
                "mcp_url": url,
                "error": "",
            }

        backup_path = ""
        tmp = cfg_path.with_name(cfg_path.name + ".relay.tmp")
        try:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            if existed:
                bak = cfg_path.with_name(cfg_path.name + ".bak")
                shutil.copy2(cfg_path, bak)
                backup_path = str(bak)
            mcp[MCP_SERVER_NAME] = desired
            data["mcp"] = mcp
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, cfg_path)
        except Exception as exc:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return {
                "ok": False,
                "path": str(cfg_path),
                "backup_path": backup_path,
                "changed": False,
                "mcp_url": url,
                "error": f"Gagal menulis config OpenCode: {exc}",
            }

        return {
            "ok": True,
            "path": str(cfg_path),
            "backup_path": backup_path,
            "changed": True,
            "mcp_url": url,
            "error": "",
        }
