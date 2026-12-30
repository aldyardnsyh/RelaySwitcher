"""Live Antigravity CLI capability & quota visibility service for Relay v4.

Fetches `agy usage --json` (weekly & 5h quota buckets per model group) and
`agy models` (canonical model IDs + thinking suffix) asynchronously in the
background, caches snapshots in SQLite `app_cache`, evaluates per-group quota
guards, and resolves canonical/legacy models without blocking HTTP/MCP paths.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SUBPROCESS_TIMEOUT_SECONDS = 20

MODEL_FALLBACK_REGISTRY: list[dict[str, str]] = [
    {"id": "flash_lite", "label": "Flash Lite (legacy tier)", "thinking_level": "", "family": "legacy", "provider": "legacy"},
    {"id": "flash", "label": "Flash (legacy tier)", "thinking_level": "", "family": "legacy", "provider": "legacy"},
    {"id": "pro", "label": "Pro (legacy tier)", "thinking_level": "", "family": "legacy", "provider": "legacy"},
]

FAMILY_GROUP_HINTS: dict[str, str] = {
    "gemini": "Gemini Models",
    "claude": "Claude and GPT models",
    "gpt": "Claude and GPT models",
}

DEFAULT_GROUP = "Gemini Models"
LEGACY_TIERS: tuple[str, ...] = ("flash_lite", "flash", "pro")

TIER_TO_MODEL_CANDIDATES: dict[str, list[str]] = {
    "pro": ["gemini-pro-orchestrator", "gemini-pro-orchestrator-neon"],
    "flash": ["gemini-4-neon-high", "gemini-4-carbon-high", "gemini-4-hydrogen-high"],
    "flash_lite": ["gemini-4-neon-low", "gemini-4-carbon-low", "gemini-4-hydrogen-low"],
}

_VALID_THINKING_LEVELS = ("", "low", "medium", "high", "xhigh")
_THINKING_SUFFIX_RE = re.compile(r"-(low|medium|high|xhigh)$")
_MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*$")
_LOGIN_ERR_RE = re.compile(r"(not logged|login|log in|unauthor|please sign|sign in)", re.IGNORECASE)
_BEARER_REDACT_RE = re.compile(r"(?i)(bearer\s+)(\S+)")
_SECRET_REDACT_RE = re.compile(
    r"(?i)((?:token|authorization|api[_-]?key|password|secret|csrf)\S*\s*[=:]\s*)(\S+)"
)


class CapabilityError(Exception):
    """Structured error raised by CLI capability fetch/parse helpers."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = str(code or "unknown")


def _now_iso(now_ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(now_ts, tz=timezone.utc) if now_ts is not None else datetime.now(timezone.utc)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_ts(raw: str | None) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def redact_stderr(raw: str, max_len: int = 500) -> str:
    """Redact token-like strings and bound stderr length before writing to server logs."""
    cleaned = _BEARER_REDACT_RE.sub(r"\1[redacted]", str(raw or ""))
    cleaned = _SECRET_REDACT_RE.sub(r"\1[redacted]", cleaned)
    cleaned = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", cleaned).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


def resolve_agy_cli(
    config: dict[str, Any] | None = None,
    *,
    which: Callable[[str], str | None] = shutil.which,
    home: Path | None = None,
) -> dict[str, Any]:
    cfg = config or {}
    explicit = str(cfg.get("agy_cli_path") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return {"path": str(p), "found": True}

    found = which("agy")
    if found and Path(found).is_file():
        return {"path": str(Path(found)), "found": True}

    base_home = Path(home) if home is not None else Path.home()
    candidate = base_home / ".gemini" / "bin" / ("agy.exe" if os.name == "nt" else "agy")
    if candidate.is_file():
        return {"path": str(candidate), "found": True}

    return {"path": "", "found": False}


def run_agy_cli(cli_path: str, kind: str) -> str:
    """Execute `agy usage --json` or `agy models` safely (no shell, fixed args, bounded timeout)."""
    if kind == "quota":
        args = ["usage", "--json"]
    elif kind == "models":
        args = ["models"]
    else:
        raise CapabilityError("unknown", f"Unknown capability kind: {kind}")

    if not cli_path or not Path(cli_path).is_file():
        raise CapabilityError("cli_not_found", "CLI agy tidak ditemukan.")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [cli_path, *args],
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            shell=False,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
    except FileNotFoundError as exc:
        raise CapabilityError("cli_not_found", str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise CapabilityError("timeout", f"CLI agy timeout ({SUBPROCESS_TIMEOUT_SECONDS}s).") from exc
    except Exception as exc:
        raise CapabilityError("unknown", f"{type(exc).__name__}: {exc}") from exc

    if proc.returncode != 0:
        combined = f"{proc.stderr or ''}\n{proc.stdout or ''}"
        safe_err = redact_stderr(combined)
        if _LOGIN_ERR_RE.search(combined):
            raise CapabilityError("not_logged_in", safe_err or "CLI agy belum login.")
        raise CapabilityError("nonzero_exit", safe_err or f"agy exited with {proc.returncode}")

    return proc.stdout or ""


def parse_usage_output(raw: str) -> dict[str, Any]:
    text = str(raw or "")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise CapabilityError("parse_error", "Output agy usage tidak memuat objek JSON.")
    try:
        payload = json.loads(text[start : end + 1])
    except Exception as exc:
        raise CapabilityError("parse_error", f"JSON agy usage tidak valid: {exc}") from exc

    if not isinstance(payload, dict):
        raise CapabilityError("parse_error", "Payload agy usage bukan dict.")

    status = str(payload.get("status") or "").strip().upper()
    if status and status != "SUCCESS":
        raise CapabilityError("parse_error", f"Status agy usage bukan SUCCESS ({status}).")

    cmd = payload.get("command")
    if isinstance(cmd, dict):
        if cmd.get("name") and str(cmd.get("name")).strip().lower() != "usage":
            raise CapabilityError("parse_error", f"Command bukan usage ({cmd.get('name')}).")
        data = cmd.get("data")
    else:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload

    raw_groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(raw_groups, list) or not raw_groups:
        raise CapabilityError("parse_error", "Data groups agy usage kosong.")

    groups: list[dict[str, Any]] = []
    for grp in raw_groups:
        if not isinstance(grp, dict):
            continue
        g_name = str(grp.get("name") or "").strip()
        if not g_name:
            continue
        raw_buckets = grp.get("buckets")
        if not isinstance(raw_buckets, list):
            raise CapabilityError("parse_error", f"Group '{g_name}' tidak punya buckets.")
        buckets: list[dict[str, Any]] = []
        for b in raw_buckets:
            if not isinstance(b, dict):
                continue
            window = str(b.get("window") or "").strip().lower()
            if window not in ("weekly", "5h"):
                raise CapabilityError("parse_error", f"Window kuota tidak dikenal: '{window}'.")
            frac_raw = b.get("remaining_fraction")
            try:
                frac = float(frac_raw)
            except (TypeError, ValueError) as exc:
                raise CapabilityError("parse_error", f"remaining_fraction tidak valid: {frac_raw}") from exc
            if frac < 0.0 or frac > 1.0:
                raise CapabilityError("parse_error", f"remaining_fraction di luar 0..1: {frac}")
            buckets.append(
                {
                    "id": str(b.get("id") or f"{g_name.lower()}-{window}").strip(),
                    "name": str(b.get("name") or window).strip(),
                    "window": window,
                    "remaining_fraction": frac,
                    "remaining_pct": round(frac * 100.0, 1),
                    "reset_time": str(b.get("reset_time")).strip() if b.get("reset_time") else None,
                    "disabled": bool(b.get("disabled", False)),
                }
            )
        groups.append(
            {
                "name": g_name,
                "description": str(grp.get("description") or "").strip(),
                "buckets": buckets,
            }
        )

    if not groups:
        raise CapabilityError("parse_error", "Tidak ada group kuota valid.")
    return {"groups": groups}


def parse_models_output(raw: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in str(raw or "").splitlines():
        if "\t" not in line:
            continue
        parts = line.split("\t", 1)
        mid = parts[0].strip().lower()
        label = parts[1].strip()
        if not mid or mid in seen or not _MODEL_ID_RE.match(mid):
            continue
        seen.add(mid)
        m = _THINKING_SUFFIX_RE.search(mid)
        thinking = m.group(1) if m else ""
        family = _THINKING_SUFFIX_RE.sub("", mid) if m else mid
        provider = mid.split("-", 1)[0]
        items.append(
            {
                "id": mid,
                "label": label or mid,
                "thinking_level": thinking,
                "family": family,
                "provider": provider,
            }
        )
    if not items:
        raise CapabilityError("parse_error", "Output agy models tidak memuat model valid.")
    return items


def build_quota_snapshot(usage: dict[str, Any]) -> dict[str, Any]:
    groups = usage.get("groups") if isinstance(usage, dict) else []
    return {"source": "live", "groups": list(groups or [])}


def snapshot_view(
    snapshot: dict[str, Any] | None,
    *,
    now: float | None = None,
    stale_seconds: float = 300.0,
    threshold: float = 10.0,
    manual_pct: float = 100.0,
) -> dict[str, Any] | None:
    cur_now = float(now if now is not None else time.time())
    if not snapshot or not isinstance(snapshot, dict):
        return {
            "schema": "1",
            "fetched_at": None,
            "age_seconds": None,
            "stale": False,
            "source": "manual",
            "status": "no_snapshot",
            "error": None,
            "threshold": float(threshold),
            "manual": {"agy_quota_pct": float(manual_pct), "agy_quota_threshold": float(threshold)},
            "quota": {"source": "manual", "groups": []},
            "models": {
                "source": "fallback",
                "count": len(MODEL_FALLBACK_REGISTRY),
                "items": [dict(x) for x in MODEL_FALLBACK_REGISTRY],
            },
            "cli": {"path": "", "found": False},
        }

    fetched_at = snapshot.get("fetched_at")
    fetched_ts = _parse_iso_ts(fetched_at)
    age = max(0.0, cur_now - fetched_ts) if fetched_ts is not None else None
    is_stale = bool(age is not None and age >= float(stale_seconds))
    quota_obj = snapshot.get("quota") if isinstance(snapshot.get("quota"), dict) else {}
    has_live_quota = bool(quota_obj.get("groups"))
    models_obj = snapshot.get("models") if isinstance(snapshot.get("models"), dict) else {}
    model_items = models_obj.get("items") if isinstance(models_obj.get("items"), list) and models_obj.get("items") else MODEL_FALLBACK_REGISTRY
    models_source = str(models_obj.get("source") or ("live" if models_obj.get("items") else "fallback"))

    if has_live_quota:
        view_source = "stale" if is_stale else "live"
    else:
        view_source = "manual"
        is_stale = False

    return {
        "schema": str(snapshot.get("schema") or "1"),
        "fetched_at": fetched_at,
        "age_seconds": round(age, 1) if age is not None else None,
        "stale": is_stale,
        "source": view_source,
        "status": str(snapshot.get("status") or ("ok" if has_live_quota else "degraded")),
        "error": snapshot.get("error"),
        "last_attempt_at": snapshot.get("last_attempt_at"),
        "last_attempt_ok": snapshot.get("last_attempt_ok"),
        "threshold": float(threshold),
        "manual": {"agy_quota_pct": float(manual_pct), "agy_quota_threshold": float(threshold)},
        "quota": {
            "source": view_source,
            "groups": list(quota_obj.get("groups") or []),
        },
        "models": {
            "source": models_source,
            "count": len(model_items),
            "items": [dict(x) for x in model_items],
        },
        "cli": dict(snapshot.get("cli") or {"path": "", "found": False}),
    }


def _select_groups(groups: list[dict[str, Any]], model_family: str | None) -> list[dict[str, Any]]:
    fam = str(model_family or "").strip().lower()
    target_name = DEFAULT_GROUP
    if fam and fam not in ("auto", "default", "legacy"):
        for prefix, gname in FAMILY_GROUP_HINTS.items():
            if fam.startswith(prefix):
                target_name = gname
                break
    matched = [g for g in groups if str(g.get("name") or "").strip().lower() == target_name.lower()]
    return matched if matched else list(groups)


def evaluate_guard(
    snapshot: dict[str, Any] | None,
    *,
    model_family: str | None = None,
    manual_pct: float = 100.0,
    threshold: float = 10.0,
    stale_seconds: float = 300.0,
    now: float | None = None,
) -> dict[str, Any]:
    cur_now = float(now if now is not None else time.time())
    decided_at = _now_iso(cur_now)
    thr = float(threshold)
    man = float(manual_pct)

    groups = []
    fetched_ts = None
    if isinstance(snapshot, dict):
        q = snapshot.get("quota")
        if isinstance(q, dict) and isinstance(q.get("groups"), list):
            groups = q["groups"]
        fetched_ts = _parse_iso_ts(snapshot.get("fetched_at"))

    if not groups:
        critical = man < thr
        reasons = (
            [
                {
                    "group": None,
                    "bucket_id": "manual",
                    "window": "manual",
                    "remaining_pct": man,
                    "reset_time": None,
                    "threshold": thr,
                }
            ]
            if critical
            else []
        )
        return {
            "critical": critical,
            "source": "manual",
            "stale": False,
            "threshold": thr,
            "quota_pct": man,
            "stale_seconds": float(stale_seconds),
            "fetched_at": None,
            "group_scope": ["manual"],
            "reasons": reasons,
            "decided_at": decided_at,
        }

    age = max(0.0, cur_now - fetched_ts) if fetched_ts is not None else 0.0
    is_stale = age >= float(stale_seconds)
    source = "stale" if is_stale else "live"

    selected = _select_groups(groups, model_family)
    group_scope = [str(g.get("name") or "") for g in selected]
    reasons: list[dict[str, Any]] = []
    enabled_pcts: list[float] = []

    for g in selected:
        g_name = str(g.get("name") or "")
        for b in g.get("buckets") or []:
            if b.get("disabled"):
                continue
            pct = float(b.get("remaining_pct", 100.0))
            enabled_pcts.append(pct)
            if pct < thr:
                reasons.append(
                    {
                        "group": g_name,
                        "bucket_id": str(b.get("id") or ""),
                        "window": str(b.get("window") or ""),
                        "remaining_pct": pct,
                        "reset_time": b.get("reset_time"),
                        "threshold": thr,
                    }
                )

    reasons.sort(key=lambda r: (str(r.get("group") or ""), str(r.get("bucket_id") or "")))
    min_pct = min(enabled_pcts) if enabled_pcts else 100.0
    return {
        "critical": bool(reasons),
        "source": source,
        "stale": is_stale,
        "threshold": thr,
        "quota_pct": min_pct,
        "stale_seconds": float(stale_seconds),
        "fetched_at": snapshot.get("fetched_at") if isinstance(snapshot, dict) else None,
        "group_scope": group_scope,
        "reasons": reasons,
        "decided_at": decided_at,
    }


def legacy_alias_for(model_resolved: str) -> str:
    mid = str(model_resolved or "").strip().lower()
    if mid in LEGACY_TIERS:
        return mid
    fam = _THINKING_SUFFIX_RE.sub("", mid)
    for tier, cands in TIER_TO_MODEL_CANDIDATES.items():
        for c in cands:
            if mid == c or fam == _THINKING_SUFFIX_RE.sub("", c):
                return tier
    if mid.endswith("-low"):
        return "flash_lite"
    if mid.endswith("-medium") or mid.endswith("-high"):
        return "flash"
    return "pro"


def resolve_model(
    requested: str,
    thinking_level: str = "",
    items: list[dict[str, Any]] | None = None,
    *,
    catalog_source: str = "live",
) -> dict[str, Any]:
    raw_req = str(requested or "").strip()
    req = raw_req.lower()
    lvl = str(thinking_level or "").strip().lower()
    if lvl not in _VALID_THINKING_LEVELS:
        return {
            "ok": False,
            "error": "invalid_thinking_level",
            "message": f"Thinking level tidak valid: '{thinking_level}'. Gunakan low|medium|high|xhigh.",
            "model_requested": raw_req,
            "model_resolved": "",
            "thinking_level": lvl,
        }

    effective_items = list(items) if items else [dict(x) for x in MODEL_FALLBACK_REGISTRY]
    source = catalog_source if items else "fallback"
    by_id = {str(it.get("id") or "").lower(): it for it in effective_items if it.get("id")}

    def _ok_result(item: dict[str, Any], tier_hint: str = "") -> dict[str, Any]:
        mid = str(item["id"]).lower()
        t_lvl = str(item.get("thinking_level") or "")
        alias = tier_hint if tier_hint in LEGACY_TIERS else legacy_alias_for(mid)
        return {
            "ok": True,
            "model_requested": raw_req,
            "model_resolved": mid,
            "thinking_level": t_lvl,
            "legacy_alias": alias,
            "tier": alias,
            "family": str(item.get("family") or _THINKING_SUFFIX_RE.sub("", mid)),
            "source": source,
        }

    def _resolve_tier(tier: str) -> dict[str, Any]:
        if source == "fallback":
            if tier in by_id:
                return _ok_result(by_id[tier], tier_hint=tier)
            return {
                "ok": False,
                "error": "tier_unmapped",
                "message": f"Tier '{tier}' tidak tersedia di fallback registry.",
                "model_requested": raw_req,
                "model_resolved": "",
                "thinking_level": lvl,
            }
        candidates = TIER_TO_MODEL_CANDIDATES.get(tier, [])
        if lvl:
            for cand in candidates:
                fam = _THINKING_SUFFIX_RE.sub("", cand)
                variant = f"{fam}-{lvl}"
                if variant in by_id:
                    return _ok_result(by_id[variant], tier_hint=tier)
            return {
                "ok": False,
                "error": "thinking_not_supported",
                "message": f"Tier '{tier}' tidak mendukung thinking_level='{lvl}' di katalog saat ini.",
                "model_requested": raw_req,
                "model_resolved": "",
                "thinking_level": lvl,
            }
        for cand in candidates:
            if cand in by_id:
                return _ok_result(by_id[cand], tier_hint=tier)
        return {
            "ok": False,
            "error": "tier_unmapped",
            "message": f"Tidak ada kandidat model untuk tier '{tier}' di katalog saat ini.",
            "model_requested": raw_req,
            "model_resolved": "",
            "thinking_level": lvl,
        }

    # 1. Empty / auto / default -> tier "pro"
    if req in ("", "auto", "default"):
        return _resolve_tier("pro")

    # 2. Legacy tier alias
    if req in LEGACY_TIERS:
        return _resolve_tier(req)

    # 3. Family + thinking_level combination
    if lvl and f"{req}-{lvl}" in by_id:
        return _ok_result(by_id[f"{req}-{lvl}"])

    # 4. Exact ID in catalog
    if req in by_id:
        item = by_id[req]
        item_lvl = str(item.get("thinking_level") or "")
        if item_lvl:
            if lvl and lvl != item_lvl:
                return {
                    "ok": False,
                    "error": "thinking_mismatch",
                    "message": f"Model '{req}' sudah memakai thinking '{item_lvl}', tidak cocok dengan '{lvl}'.",
                    "model_requested": raw_req,
                    "model_resolved": "",
                    "thinking_level": lvl,
                }
            return _ok_result(item)
        if lvl:
            return {
                "ok": False,
                "error": "thinking_not_supported",
                "message": f"Model '{req}' tidak mendukung thinking_level='{lvl}'.",
                "model_requested": raw_req,
                "model_resolved": "",
                "thinking_level": lvl,
            }
        return _ok_result(item)

    # 5. Unknown model -> fail closed
    return {
        "ok": False,
        "error": "model_not_in_catalog",
        "message": f"Model '{raw_req}' tidak ditemukan di katalog AGY.",
        "model_requested": raw_req,
        "model_resolved": "",
        "thinking_level": lvl,
    }


class AgyCapabilityService:
    """Async cached service for AGY CLI quota & model discovery (zero sync CLI on request paths)."""

    CACHE_KEY = "agy_capability_snapshot"
    ERROR_KEY = "agy_capability_last_error"

    def __init__(
        self,
        *,
        load_cache: Callable[[str], Any],
        save_cache: Callable[[str, Any], Any],
        config_getter: Callable[[], dict[str, Any]],
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        cli_runner: Callable[[str, str], str] | None = None,
        now: Callable[[], float] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._load_cache = load_cache
        self._save_cache = save_cache
        self._config_getter = config_getter
        self._on_event = on_event
        self._cli_runner = cli_runner or run_agy_cli
        self._now = now or time.time
        self._which = which

        self._snapshot: dict[str, Any] | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._kind_fetched_ts: dict[str, float] = {}
        self._last_dispatch_trigger_ts: float = 0.0
        self._last_manual_refresh_ts: float = 0.0

        # Hydrate persisted snapshot synchronously from SQLite cache (never calls CLI).
        try:
            cached = self._load_cache(self.CACHE_KEY)
            if isinstance(cached, dict):
                self._snapshot = cached
                ts = _parse_iso_ts(cached.get("fetched_at"))
                if ts is not None:
                    self._kind_fetched_ts["quota"] = ts
                    self._kind_fetched_ts["models"] = ts
        except Exception:
            self._snapshot = None

    def _get_lock(self, kind: str) -> asyncio.Lock:
        lock = self._locks.get(kind)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[kind] = lock
        return lock

    def _cfg(self) -> dict[str, Any]:
        try:
            return self._config_getter() or {}
        except Exception:
            return {}

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        if self._on_event is not None:
            try:
                self._on_event(name, payload)
            except Exception:
                pass

    def check_manual_rate_limit(self, min_interval: float = 10.0) -> tuple[bool, float]:
        elapsed = self._now() - self._last_manual_refresh_ts
        if elapsed < min_interval:
            return False, round(min_interval - elapsed, 1)
        self._last_manual_refresh_ts = self._now()
        return True, 0.0

    def snapshot_view(self) -> dict[str, Any] | None:
        cfg = self._cfg()
        return snapshot_view(
            self._snapshot,
            now=self._now(),
            stale_seconds=float(cfg.get("agy_quota_stale_seconds", 300)),
            threshold=float(cfg.get("agy_quota_threshold", 10)),
            manual_pct=float(cfg.get("agy_quota_pct", 100)),
        )

    def evaluate_guard(self, model_family: str | None = None) -> dict[str, Any]:
        cfg = self._cfg()
        return evaluate_guard(
            self._snapshot,
            model_family=model_family,
            manual_pct=float(cfg.get("agy_quota_pct", 100)),
            threshold=float(cfg.get("agy_quota_threshold", 10)),
            stale_seconds=float(cfg.get("agy_quota_stale_seconds", 300)),
            now=self._now(),
        )

    def resolve_model(self, requested: str, thinking_level: str = "") -> dict[str, Any]:
        view = self.snapshot_view() or {}
        models_obj = view.get("models") if isinstance(view.get("models"), dict) else {}
        items = models_obj.get("items") or None
        source = str(models_obj.get("source") or "fallback")
        return resolve_model(requested, thinking_level, items, catalog_source=source)

    async def refresh(
        self,
        kinds: tuple[str, ...] = ("quota", "models"),
        reason: str = "manual",
    ) -> dict[str, Any]:
        cfg = self._cfg()
        cli_info = resolve_agy_cli(cfg, which=self._which)
        results: dict[str, Any] = {}

        for kind in kinds:
            if kind not in ("quota", "models"):
                continue
            lock = self._get_lock(kind)
            call_started = self._now()
            async with lock:
                # Single-flight coalesce: if another caller refreshed while we waited, skip.
                if self._kind_fetched_ts.get(kind, 0.0) > call_started:
                    results[kind] = {"ok": True, "coalesced": True}
                    continue

                t0 = time.perf_counter()
                now_iso = _now_iso(self._now())
                if not cli_info.get("found"):
                    err_obj = {"code": "cli_not_found", "at": now_iso, "kind": kind}
                    self._record_error(cli_info, err_obj, now_iso)
                    self._emit(
                        "agy_capabilities_refresh_failed",
                        {"kind": kind, "error_code": "cli_not_found", "duration_ms": 0, "reason": reason},
                    )
                    results[kind] = {"ok": False, "error": "cli_not_found"}
                    continue

                try:
                    raw = await asyncio.to_thread(self._cli_runner, cli_info["path"], kind)
                    parsed = parse_usage_output(raw) if kind == "quota" else parse_models_output(raw)
                    duration_ms = int((time.perf_counter() - t0) * 1000)
                    now_ts = self._now()
                    done_iso = _now_iso(now_ts)

                    base = dict(self._snapshot) if isinstance(self._snapshot, dict) else {
                        "schema": "1",
                        "quota": {"source": "manual", "groups": []},
                        "models": {
                            "source": "fallback",
                            "count": len(MODEL_FALLBACK_REGISTRY),
                            "items": [dict(x) for x in MODEL_FALLBACK_REGISTRY],
                        },
                    }
                    base["schema"] = "1"
                    base["fetched_at"] = done_iso
                    base["cli"] = cli_info
                    base["status"] = "ok"
                    base["error"] = None
                    base["last_attempt_at"] = done_iso
                    base["last_attempt_ok"] = True
                    if kind == "quota":
                        base["quota"] = build_quota_snapshot(parsed)
                        counts = {"groups": len(base["quota"]["groups"])}
                    else:
                        base["models"] = {"source": "live", "count": len(parsed), "items": parsed}
                        counts = {"models": len(parsed)}

                    self._snapshot = base
                    self._kind_fetched_ts[kind] = now_ts
                    try:
                        self._save_cache(self.CACHE_KEY, base)
                    except Exception:
                        pass
                    self._emit(
                        "agy_capabilities_refreshed",
                        {
                            "kind": kind,
                            "ok": True,
                            "duration_ms": duration_ms,
                            "source": "live",
                            "counts": counts,
                            "reason": reason,
                        },
                    )
                    results[kind] = {"ok": True, "duration_ms": duration_ms, "counts": counts}
                except CapabilityError as exc:
                    duration_ms = int((time.perf_counter() - t0) * 1000)
                    err_obj = {"code": exc.code, "at": _now_iso(self._now()), "kind": kind}
                    self._record_error(cli_info, err_obj, err_obj["at"])
                    self._emit(
                        "agy_capabilities_refresh_failed",
                        {"kind": kind, "error_code": exc.code, "duration_ms": duration_ms, "reason": reason},
                    )
                    results[kind] = {"ok": False, "error": exc.code, "duration_ms": duration_ms}
                except Exception as exc:
                    duration_ms = int((time.perf_counter() - t0) * 1000)
                    err_obj = {"code": "unknown", "at": _now_iso(self._now()), "kind": kind}
                    self._record_error(cli_info, err_obj, err_obj["at"])
                    self._emit(
                        "agy_capabilities_refresh_failed",
                        {"kind": kind, "error_code": "unknown", "duration_ms": duration_ms, "reason": reason},
                    )
                    results[kind] = {"ok": False, "error": "unknown", "duration_ms": duration_ms}

        return {"ok": any(r.get("ok") for r in results.values()), "results": results, "snapshot": self.snapshot_view()}

    def _record_error(self, cli_info: dict[str, Any], err_obj: dict[str, Any], at_iso: str) -> None:
        base = dict(self._snapshot) if isinstance(self._snapshot, dict) else {
            "schema": "1",
            "fetched_at": None,
            "quota": {"source": "manual", "groups": []},
            "models": {
                "source": "fallback",
                "count": len(MODEL_FALLBACK_REGISTRY),
                "items": [dict(x) for x in MODEL_FALLBACK_REGISTRY],
            },
        }
        base["cli"] = cli_info
        base["error"] = err_obj
        base["last_attempt_at"] = at_iso
        base["last_attempt_ok"] = False
        if not base.get("fetched_at"):
            base["status"] = "error"
        self._snapshot = base
        try:
            self._save_cache(self.ERROR_KEY, err_obj)
            self._save_cache(self.CACHE_KEY, base)
        except Exception:
            pass

    def maybe_refresh_for_dispatch(self) -> bool:
        cfg = self._cfg()
        if not bool(cfg.get("agy_quota_refresh_on_dispatch", True)):
            return False
        cooldown = float(cfg.get("agy_quota_dispatch_cooldown_seconds", 30))
        now_ts = self._now()
        last_ts = max(self._kind_fetched_ts.get("quota", 0.0), self._last_dispatch_trigger_ts)
        if (now_ts - last_ts) <= cooldown:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._last_dispatch_trigger_ts = now_ts
        loop.create_task(self.refresh(("quota",), reason="dispatch"))
        return True
