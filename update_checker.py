"""Read-only GitHub Releases update checker for RelaySwitcher.

Checks `https://api.github.com/repos/aldyardnsyh/RelaySwitcher/releases/latest`
with strict HTTPS host pinning, bounded timeout, zero telemetry, and caching.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlparse

GITHUB_REPO = "aldyardnsyh/RelaySwitcher"
ALLOWED_API_HOST = "api.github.com"
ALLOWED_DOWNLOAD_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
DEFAULT_CACHE_TTL_SECONDS = 3600.0
REQUEST_TIMEOUT_SECONDS = 8.0
MAX_RESPONSE_BYTES = 512 * 1024
MAX_NOTES_EXCERPT_LEN = 420
CACHE_KEY = "update_check_latest"

_SEMVER_RE = re.compile(
    r"^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _now_iso(now_ts: float | None = None) -> str:
    dt = (
        datetime.fromtimestamp(now_ts, tz=timezone.utc)
        if now_ts is not None
        else datetime.now(timezone.utc)
    )
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_semver(raw: str | None) -> tuple[tuple[int, int, int], list[tuple[int, int | str]]] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    m = _SEMVER_RE.match(text)
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    pre_raw = m.group(4) or ""
    pre_parts: list[tuple[int, int | str]] = []
    if pre_raw:
        for tok in pre_raw.split("."):
            if tok.isdigit():
                pre_parts.append((0, int(tok)))
            else:
                pre_parts.append((1, tok.lower()))
    return (major, minor, patch), pre_parts


def compare_versions(current: str, latest: str) -> int:
    """Compare two semver tags. Returns -1 if current < latest, 0 if equal/invalid, 1 if current > latest."""
    c_parsed = _parse_semver(current)
    l_parsed = _parse_semver(latest)
    if c_parsed is None or l_parsed is None:
        return 0
    c_core, c_pre = c_parsed
    l_core, l_pre = l_parsed
    if c_core < l_core:
        return -1
    if c_core > l_core:
        return 1
    # Same core version: stable release (empty pre) > prerelease
    if not c_pre and not l_pre:
        return 0
    if not c_pre and l_pre:
        return 1
    if c_pre and not l_pre:
        return -1
    for cp, lp in zip(c_pre, l_pre):
        if cp == lp:
            continue
        if cp[0] != lp[0]:
            return -1 if cp[0] < lp[0] else 1
        return -1 if cp[1] < lp[1] else 1  # type: ignore[operator]
    if len(c_pre) < len(l_pre):
        return -1
    if len(c_pre) > len(l_pre):
        return 1
    return 0


def _safe_https_url(raw: str | None, allowed_hosts: tuple[str, ...]) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return ""
    if host not in allowed_hosts and not any(host.endswith("." + h) for h in allowed_hosts):
        return ""
    return url


def _select_assets(raw_assets: Any) -> dict[str, str]:
    installer_url = ""
    installer_name = ""
    portable_url = ""
    fallback_exe_url = ""
    fallback_exe_name = ""
    fallback_zip_url = ""

    if not isinstance(raw_assets, list):
        return {"installer_url": "", "installer_name": "", "portable_url": ""}

    for item in raw_assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        dl_url = _safe_https_url(item.get("browser_download_url"), ALLOWED_DOWNLOAD_HOSTS)
        if not name or not dl_url:
            continue
        low = name.lower()
        if low.endswith(".exe"):
            if "setup" in low or "installer" in low:
                if not installer_url:
                    installer_url = dl_url
                    installer_name = name
            elif "portable" not in low and not fallback_exe_url:
                fallback_exe_url = dl_url
                fallback_exe_name = name
        elif low.endswith(".zip"):
            if "portable" in low and not portable_url:
                portable_url = dl_url
            elif "win" in low and not fallback_zip_url:
                fallback_zip_url = dl_url

    if not installer_url and fallback_exe_url:
        installer_url = fallback_exe_url
        installer_name = fallback_exe_name
    if not portable_url and fallback_zip_url:
        portable_url = fallback_zip_url

    return {
        "installer_url": installer_url,
        "installer_name": installer_name,
        "portable_url": portable_url,
    }


def _default_fetch_json(url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != ALLOWED_API_HOST:
        raise ValueError(f"Blocked non-pinned URL: {url}")
    req = urllib.request.Request(url=url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("GitHub Releases API returned non-object payload.")
    return data


def _excerpt_notes(body: Any) -> str:
    text = str(body or "").replace("\r\n", "\n").strip()
    if len(text) <= MAX_NOTES_EXCERPT_LEN:
        return text
    cut = text[: MAX_NOTES_EXCERPT_LEN - 3].rsplit(" ", 1)[0].rstrip()
    return (cut or text[: MAX_NOTES_EXCERPT_LEN - 3]) + "..."


class UpdateCheckerService:
    """Thread-safe, read-only GitHub Releases update checker."""

    def __init__(
        self,
        current_version: str = "1.2.0",
        *,
        repo: str = GITHUB_REPO,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
        load_cache: Callable[[str], Any] | None = None,
        save_cache: Callable[[str, Any], Any] | None = None,
        fetch_json: Callable[[str, dict[str, str], float], dict[str, Any]] | None = None,
        cache_key: str = CACHE_KEY,
    ) -> None:
        clean_repo = str(repo or GITHUB_REPO).strip()
        if not _SAFE_REPO_RE.match(clean_repo):
            raise ValueError(f"Invalid GitHub repo format: {repo!r}")
        self.current_version = str(current_version or "0.0.0").strip().lstrip("vV")
        self.repo = clean_repo
        self.api_url = f"https://{ALLOWED_API_HOST}/repos/{clean_repo}/releases/latest"
        self.releases_page_url = f"https://github.com/{clean_repo}/releases"
        self.cache_ttl_seconds = max(30.0, float(cache_ttl_seconds))
        self.timeout_seconds = max(1.0, min(15.0, float(timeout_seconds)))
        self._load_cache = load_cache
        self._save_cache = save_cache
        self._fetch_json = fetch_json or _default_fetch_json
        self._cache_key = str(cache_key or CACHE_KEY)

        self._lock = threading.RLock()
        self._cached: dict[str, Any] | None = None
        self._cached_at_ts: float = 0.0
        self._last_attempt_ts: float = 0.0
        self._last_trigger: str = ""
        self._last_check_offline: bool = False
        self._last_error: str = ""
        self._load_persisted()

    def _base_payload(self, *, source: str = "offline", error: str = "") -> dict[str, Any]:
        return {
            "ok": False,
            "current_version": self.current_version,
            "latest_version": "",
            "update_available": False,
            "release_name": "",
            "release_url": self.releases_page_url,
            "installer_url": "",
            "installer_name": "",
            "portable_url": "",
            "published_at": "",
            "notes_excerpt": "",
            "checked_at": "",
            "source": source,
            "error": error,
            "last_trigger": self._last_trigger,
            "auto_check_enabled": True,
        }

    def _load_persisted(self) -> None:
        if self._load_cache is None:
            return
        try:
            raw = self._load_cache(self._cache_key)
        except Exception:
            return
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return
        if not isinstance(raw, dict):
            return
        saved = dict(raw)
        ts = saved.pop("_cached_at_ts", 0.0)
        if saved.get("latest_version"):
            latest = str(saved["latest_version"]).lstrip("vV")
            saved["current_version"] = self.current_version
            saved["latest_version"] = latest
            saved["update_available"] = compare_versions(self.current_version, latest) < 0
            self._cached = saved
            try:
                self._cached_at_ts = float(ts or 0.0)
            except (TypeError, ValueError):
                self._cached_at_ts = 0.0

    def _persist(self, payload: dict[str, Any], ts: float) -> None:
        if self._save_cache is None:
            return
        blob = dict(payload)
        blob["_cached_at_ts"] = ts
        try:
            self._save_cache(self._cache_key, blob)
        except Exception:
            pass

    def get_cached_view(self) -> dict[str, Any]:
        """Return cached update check state immediately with zero network I/O."""
        with self._lock:
            if self._cached is None:
                return self._base_payload(source="offline", error=self._last_error or "Belum pernah memeriksa pembaruan.")
            view = dict(self._cached)
            view["current_version"] = self.current_version
            if view.get("latest_version"):
                view["update_available"] = compare_versions(self.current_version, view["latest_version"]) < 0
            if self._last_check_offline:
                view["ok"] = False
                view["source"] = "offline"
                view["error"] = self._last_error or str(view.get("error") or "Gagal menghubungi GitHub Releases.")
            else:
                view["source"] = "cache" if view.get("ok") else str(view.get("source") or "offline")
            view["last_trigger"] = self._last_trigger or str(view.get("last_trigger") or "")
            view["auto_check_enabled"] = True
            return view

    def check_if_needed(
        self,
        trigger: str = "auto",
        *,
        min_retry_offline_seconds: float = 60.0,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Smart background check: retries after offline cooldown, respects TTL & anti-flap guard."""
        clean_trigger = str(trigger or "auto").strip() or "auto"
        now_ts = float(time.time() if now is None else now)
        cooldown = max(1.0, float(min_retry_offline_seconds))

        with self._lock:
            self._last_trigger = clean_trigger
            never_checked = self._cached is None and self._last_attempt_ts == 0.0
            is_offline = (
                (self._cached is None)
                or (not self._cached.get("ok"))
                or self._last_check_offline
                or (str(self._cached.get("source") or "") == "offline")
            )
            elapsed_since_attempt = now_ts - self._last_attempt_ts if self._last_attempt_ts > 0.0 else float("inf")

            if never_checked:
                pass
            elif is_offline:
                if elapsed_since_attempt < cooldown:
                    view = (
                        dict(self._cached)
                        if self._cached is not None
                        else self._base_payload(source="offline", error=self._last_error or "Menunggu jeda sebelum coba ulang.")
                    )
                    view["ok"] = False
                    view["source"] = "offline"
                    view["error"] = self._last_error or str(view.get("error") or "Menunggu jeda sebelum coba ulang.")
                    view["current_version"] = self.current_version
                    view["last_trigger"] = clean_trigger
                    view["auto_check_enabled"] = True
                    return view
                return self.check(force_refresh=True, now=now_ts, _trigger=clean_trigger)
            else:
                return self.check(force_refresh=False, now=now_ts, _trigger=clean_trigger)

        return self.check(force_refresh=True, now=now_ts, _trigger=clean_trigger)

    def check(
        self,
        force_refresh: bool = False,
        *,
        now: float | None = None,
        _trigger: str = "",
    ) -> dict[str, Any]:
        """Check GitHub Releases API (or return cached result when within TTL)."""
        now_ts = float(time.time() if now is None else now)
        eff_trigger = str(_trigger or ("manual" if force_refresh else "auto")).strip()
        with self._lock:
            if (
                not force_refresh
                and not self._last_check_offline
                and self._cached is not None
                and self._cached.get("ok")
                and (now_ts - self._cached_at_ts) < self.cache_ttl_seconds
            ):
                if _trigger:
                    self._last_trigger = eff_trigger
                view = dict(self._cached)
                view["current_version"] = self.current_version
                if view.get("latest_version"):
                    view["update_available"] = compare_versions(self.current_version, view["latest_version"]) < 0
                view["source"] = "cache"
                view["last_trigger"] = self._last_trigger or str(view.get("last_trigger") or "")
                view["auto_check_enabled"] = True
                return view
            self._last_attempt_ts = now_ts
            self._last_trigger = eff_trigger

        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"RelaySwitcher/{self.current_version}",
        }
        try:
            data = self._fetch_json(self.api_url, headers, self.timeout_seconds)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                err = "Belum ada rilis publik di GitHub Releases."
            elif exc.code == 403:
                err = "Batas permintaan GitHub API tercapai sementara (403)."
            else:
                err = f"GitHub API mengembalikan HTTP {exc.code}."
            return self._offline_result(err, now_ts)
        except urllib.error.URLError as exc:
            return self._offline_result(f"Tidak dapat menjangkau GitHub Releases: {exc.reason}", now_ts)
        except TimeoutError:
            return self._offline_result("Waktu pemeriksaan pembaruan habis (timeout).", now_ts)
        except Exception as exc:
            return self._offline_result(f"Gagal memeriksa pembaruan: {type(exc).__name__}: {exc}", now_ts)

        tag_raw = str(data.get("tag_name") or "").strip()
        latest_ver = tag_raw.lstrip("vV")
        if not latest_ver:
            return self._offline_result("Respons GitHub Releases tidak memuat tag_name.", now_ts)

        rel_url = _safe_https_url(data.get("html_url"), ("github.com",)) or self.releases_page_url
        assets = _select_assets(data.get("assets"))
        result: dict[str, Any] = {
            "ok": True,
            "current_version": self.current_version,
            "latest_version": latest_ver,
            "update_available": compare_versions(self.current_version, latest_ver) < 0,
            "release_name": str(data.get("name") or tag_raw).strip(),
            "release_url": rel_url,
            "installer_url": assets["installer_url"],
            "installer_name": assets["installer_name"],
            "portable_url": assets["portable_url"],
            "published_at": str(data.get("published_at") or "").strip(),
            "notes_excerpt": _excerpt_notes(data.get("body")),
            "checked_at": _now_iso(now_ts),
            "source": "github",
            "error": "",
            "last_trigger": eff_trigger,
            "auto_check_enabled": True,
        }
        with self._lock:
            self._cached = dict(result)
            self._cached_at_ts = now_ts
            self._last_check_offline = False
            self._last_error = ""
            self._persist(result, now_ts)
        return result

    def _offline_result(self, error: str, now_ts: float) -> dict[str, Any]:
        with self._lock:
            self._last_attempt_ts = now_ts
            self._last_check_offline = True
            self._last_error = error
            if self._cached is not None:
                view = dict(self._cached)
                view["ok"] = False
                view["source"] = "offline"
                view["error"] = error
                view["checked_at"] = _now_iso(now_ts)
                view["current_version"] = self.current_version
                view["last_trigger"] = self._last_trigger
                view["auto_check_enabled"] = True
                if view.get("latest_version"):
                    view["update_available"] = compare_versions(self.current_version, view["latest_version"]) < 0
                return view
        out = self._base_payload(source="offline", error=error)
        out["checked_at"] = _now_iso(now_ts)
        return out
