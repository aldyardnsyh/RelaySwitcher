"""Honest 2-window Gemini Web / Desktop consumer quota & reset tracker for RelaySwitcher.

Important limitation (documented honestly):
Gemini Web / Desktop consumer apps do NOT expose a sanctioned local CLI, IPC
socket, or unauthenticated quota/reset API. This module intentionally does NOT
scrape browser cookies or call undocumented internal endpoints.

Matches Gemini's real "Batas penggunaan" screen with TWO percentage-used windows:
- `Penggunaan saat ini` (`current_used_pct` 0..100 + `current_reset_at`)
- `Batas mingguan` (`weekly_used_pct` 0..100 + `weekly_reset_at`)

`remaining_pct` is computed for backward compatibility as:
    round(100.0 - max(current_used_pct, weekly_used_pct), 1)

Also separately surfaces Antigravity CLI's live `"Gemini Models"` quota bucket
when passed from `agy_capabilities.snapshot_view()`, clearly distinguished so
users never confuse AGY quotas with consumer Gemini Web quotas.
"""

from __future__ import annotations

import json
import math
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

CACHE_KEY = "gemini_web_quota"

VALID_PLAN_TIERS: tuple[str, ...] = ("free", "ai_pro", "ai_ultra", "workspace", "custom")
VALID_SOURCES: tuple[str, ...] = ("manual", "event_429", "agy_shared")
VALID_RESET_SCOPES: tuple[str, ...] = ("current", "weekly", "both")
VALID_RATE_LIMIT_SCOPES: tuple[str, ...] = ("current", "weekly")

PLAN_TIER_LABELS: dict[str, str] = {
    "free": "Free",
    "ai_pro": "Google AI Pro",
    "ai_ultra": "Google AI Ultra",
    "workspace": "Workspace",
    "custom": "Custom",
}

SOURCE_LABELS: dict[str, str] = {
    "manual": "Manual / Estimasi",
    "event_429": "Limit 429 tercatat",
    "agy_shared": "Referensi AGY Shared",
}

MAX_NOTE_LEN = 500
MAX_RETRY_AFTER_SECONDS = 7 * 86400  # 7 days safety clamp


def _coerce_now(now: datetime | float | int | str | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)
    if isinstance(now, bool):
        raise ValueError("Timestamp tidak boleh berupa bool.")
    if isinstance(now, (int, float)):
        if not math.isfinite(float(now)):
            raise ValueError("Timestamp tidak valid.")
        return datetime.fromtimestamp(float(now), tz=timezone.utc)
    if isinstance(now, str):
        parsed = _parse_iso_dt(now)
        if parsed is None:
            raise ValueError(f"Timestamp ISO tidak valid: {now!r}")
        return parsed
    raise ValueError(f"Tipe timestamp tidak didukung: {type(now).__name__}")


def _to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_dt(raw: Any) -> datetime | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_countdown(seconds: int | None, *, reset_elapsed: bool) -> str:
    if reset_elapsed:
        return "Waktunya reset"
    if seconds is None:
        return "Belum diatur"
    secs = max(0, int(seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"Reset dalam {days}h {hours}j"
    if hours > 0:
        return f"Reset dalam {hours}j {mins}m"
    if mins > 0:
        return f"Reset dalam {mins}m"
    return "Reset < 1m"


def _compute_window_timing(reset_at_raw: str | None, now_dt: datetime) -> tuple[datetime | None, int | None, bool, str]:
    reset_dt = _parse_iso_dt(reset_at_raw)
    if reset_dt is None:
        return None, None, False, "Belum diatur"
    diff = int((reset_dt - now_dt).total_seconds())
    if diff <= 0:
        return reset_dt, 0, True, "Waktunya reset"
    return reset_dt, diff, False, _format_countdown(diff, reset_elapsed=False)


def _default_state() -> dict[str, Any]:
    return {
        "plan_tier": "free",
        "current_used_pct": None,
        "current_reset_at": None,
        "weekly_used_pct": None,
        "weekly_reset_at": None,
        "last_429_at": None,
        "source": "manual",
        "note": "",
        "updated_at": None,
    }


def _validate_pct(val: Any, field_name: str = "used_pct") -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValueError(f"{field_name} harus angka 0..100 atau null.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} harus angka 0..100 atau null.") from exc
    if not math.isfinite(num) or num < 0.0 or num > 100.0:
        raise ValueError(f"{field_name} harus berada di rentang 0..100.")
    return round(num, 1)


def _validate_iso_optional(val: Any, field_name: str) -> str | None:
    if val is None or str(val).strip() == "":
        return None
    dt = _parse_iso_dt(val)
    if dt is None:
        raise ValueError(f"{field_name} harus format tanggal ISO-8601 UTC yang valid atau null.")
    return _to_iso_utc(dt)


def _validate_note(val: Any) -> str:
    if val is None:
        return ""
    if not isinstance(val, str):
        raise ValueError("note harus berupa string.")
    cleaned = val.strip()
    if len(cleaned) > MAX_NOTE_LEN:
        raise ValueError(f"note maksimal {MAX_NOTE_LEN} karakter.")
    return cleaned


def _compute_remaining_pct(current_used: float | None, weekly_used: float | None) -> float | None:
    vals = [float(x) for x in (current_used, weekly_used) if x is not None]
    if not vals:
        return None
    return round(max(0.0, 100.0 - max(vals)), 1)


def extract_agy_gemini_reference(agy_snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract Antigravity CLI's live Gemini Models buckets as a read-only comparison reference."""
    if not isinstance(agy_snapshot, dict):
        return None
    quota = agy_snapshot.get("quota") if isinstance(agy_snapshot.get("quota"), dict) else agy_snapshot
    groups = quota.get("groups")
    if not isinstance(groups, list):
        return None
    target = None
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        name = str(grp.get("name") or "").strip().lower()
        if "gemini" in name:
            target = grp
            break
    if target is None:
        return None

    buckets_out: dict[str, dict[str, Any]] = {}
    for b in target.get("buckets") or []:
        if not isinstance(b, dict):
            continue
        win = str(b.get("window") or "").strip().lower()
        if win not in ("weekly", "5h"):
            continue
        buckets_out[win] = {
            "id": str(b.get("id") or f"gemini-{win}"),
            "name": str(b.get("name") or win),
            "window": win,
            "remaining_pct": b.get("remaining_pct"),
            "remaining_fraction": b.get("remaining_fraction"),
            "reset_time": b.get("reset_time"),
            "disabled": bool(b.get("disabled", False)),
        }

    return {
        "group_name": str(target.get("name") or "Gemini Models"),
        "source": "agy_cli_live",
        "source_label": "Antigravity CLI (Live)",
        "is_live": True,
        "buckets": buckets_out,
        "fetched_at": agy_snapshot.get("quota_fetched_at") or agy_snapshot.get("fetched_at"),
        "note": "Kuota ini milik Antigravity Desktop/CLI, terpisah dari kuota Gemini Web/Desktop konsumen.",
    }


class GeminiQuotaTracker:
    """Thread-safe 2-window tracker for Gemini Web/Desktop consumer quota (zero cookie scraping)."""

    def __init__(
        self,
        load_cache: Callable[[str], Any] | None = None,
        save_cache: Callable[[str, Any], Any] | None = None,
        cache_key: str = CACHE_KEY,
    ) -> None:
        self._load_cache = load_cache
        self._save_cache = save_cache
        self._cache_key = str(cache_key or CACHE_KEY)
        self._lock = threading.RLock()
        self._state: dict[str, Any] = _default_state()
        self._load()

    def _sanitize_loaded(self, raw: Any) -> dict[str, Any]:
        base = _default_state()
        data = raw
        if isinstance(raw, str):
            try:
                data = json.loads(raw)
            except Exception:
                return base
        if not isinstance(data, dict):
            return base

        tier = str(data.get("plan_tier") or "free").strip().lower()
        base["plan_tier"] = tier if tier in VALID_PLAN_TIERS else "free"

        src = str(data.get("source") or "manual").strip().lower()
        base["source"] = src if src in VALID_SOURCES else "manual"

        # New 2-window percentage-used fields
        try:
            base["current_used_pct"] = _validate_pct(data.get("current_used_pct"), "current_used_pct")
        except ValueError:
            base["current_used_pct"] = None
        try:
            base["weekly_used_pct"] = _validate_pct(data.get("weekly_used_pct"), "weekly_used_pct")
        except ValueError:
            base["weekly_used_pct"] = None

        cur_reset = _parse_iso_dt(data.get("current_reset_at"))
        base["current_reset_at"] = _to_iso_utc(cur_reset) if cur_reset else None
        wk_reset = _parse_iso_dt(data.get("weekly_reset_at"))
        base["weekly_reset_at"] = _to_iso_utc(wk_reset) if wk_reset else None

        # Graceful migration from legacy v5.0 single remaining_pct/reset_at schema
        if base["current_used_pct"] is None and base["weekly_used_pct"] is None and data.get("remaining_pct") is not None:
            try:
                legacy_rem = _validate_pct(data.get("remaining_pct"), "remaining_pct")
                if legacy_rem is not None:
                    base["current_used_pct"] = round(100.0 - legacy_rem, 1)
            except ValueError:
                pass
        if base["current_reset_at"] is None and data.get("reset_at") is not None:
            legacy_reset = _parse_iso_dt(data.get("reset_at"))
            base["current_reset_at"] = _to_iso_utc(legacy_reset) if legacy_reset else None

        last_429 = _parse_iso_dt(data.get("last_429_at"))
        base["last_429_at"] = _to_iso_utc(last_429) if last_429 else None

        updated = _parse_iso_dt(data.get("updated_at"))
        base["updated_at"] = _to_iso_utc(updated) if updated else None

        raw_note = data.get("note")
        base["note"] = raw_note.strip()[:MAX_NOTE_LEN] if isinstance(raw_note, str) else ""
        return base

    def _load(self) -> None:
        if self._load_cache is None:
            return
        try:
            raw = self._load_cache(self._cache_key)
        except Exception:
            return
        if raw is not None:
            self._state = self._sanitize_loaded(raw)

    def _save(self) -> None:
        if self._save_cache is None:
            return
        self._save_cache(self._cache_key, dict(self._state))

    def _build_view_locked(
        self,
        now_dt: datetime,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        changed = False
        cur_dt, cur_secs, cur_elapsed, cur_label = _compute_window_timing(
            self._state.get("current_reset_at"), now_dt
        )
        wk_dt, wk_secs, wk_elapsed, wk_label = _compute_window_timing(
            self._state.get("weekly_reset_at"), now_dt
        )
        last_429_dt = _parse_iso_dt(self._state.get("last_429_at"))

        # Auto-reset current window usage and clear expired 429 once current_reset_at passes
        if cur_elapsed:
            if self._state.get("current_used_pct") is not None and float(self._state["current_used_pct"]) > 0.0:
                self._state["current_used_pct"] = 0.0
                changed = True
            if last_429_dt is not None and cur_dt is not None and last_429_dt <= cur_dt:
                self._state["last_429_at"] = None
                last_429_dt = None
                changed = True

        # Auto-reset weekly window usage and clear expired 429 once weekly_reset_at passes
        if wk_elapsed:
            if self._state.get("weekly_used_pct") is not None and float(self._state["weekly_used_pct"]) > 0.0:
                self._state["weekly_used_pct"] = 0.0
                changed = True
            if last_429_dt is not None and wk_dt is not None and last_429_dt <= wk_dt:
                self._state["last_429_at"] = None
                last_429_dt = None
                changed = True

        if changed:
            self._save()

        cur_used = self._state["current_used_pct"]
        wk_used = self._state["weekly_used_pct"]
        remaining_pct = _compute_remaining_pct(cur_used, wk_used)

        # Primary compat reset fields reflect current window, falling back to weekly if unset
        if self._state.get("current_reset_at"):
            compat_reset_at = self._state["current_reset_at"]
            compat_secs = cur_secs
            compat_elapsed = cur_elapsed
            compat_label = cur_label
        else:
            compat_reset_at = self._state.get("weekly_reset_at")
            compat_secs = wk_secs
            compat_elapsed = wk_elapsed
            compat_label = wk_label

        source = self._state["source"]
        tier = self._state["plan_tier"]
        rate_limit_active = last_429_dt is not None and not (
            (cur_elapsed and self._state.get("current_reset_at"))
            or (wk_elapsed and self._state.get("weekly_reset_at") and not self._state.get("current_reset_at"))
        )

        return {
            "plan_tier": tier,
            "plan_tier_label": PLAN_TIER_LABELS.get(tier, tier),
            "current_used_pct": cur_used,
            "current_reset_at": self._state["current_reset_at"],
            "current_seconds_until_reset": cur_secs,
            "current_reset_elapsed": cur_elapsed,
            "current_reset_label": cur_label,
            "weekly_used_pct": wk_used,
            "weekly_reset_at": self._state["weekly_reset_at"],
            "weekly_seconds_until_reset": wk_secs,
            "weekly_reset_elapsed": wk_elapsed,
            "weekly_reset_label": wk_label,
            "remaining_pct": remaining_pct,
            "reset_at": compat_reset_at,
            "seconds_until_reset": compat_secs,
            "reset_elapsed": compat_elapsed,
            "reset_label": compat_label,
            "last_429_at": self._state["last_429_at"],
            "rate_limit_active": rate_limit_active,
            "source": source,
            "source_label": SOURCE_LABELS.get(source, source),
            "is_live": False,
            "cookie_scraping_enabled": False,
            "honesty_note": (
                "Gemini Web/Desktop tidak menyediakan API kuota lokal publik tanpa API key. "
                "Data 2 jendela (% digunakan) ini dicatat manual atau dari event HTTP 429; "
                "RelaySwitcher tidak melakukan cookie scraping."
            ),
            "note": self._state["note"],
            "updated_at": self._state["updated_at"],
            "agy_gemini_reference": extract_agy_gemini_reference(agy_gemini_snapshot),
        }

    def get_view(
        self,
        now: datetime | float | int | str | None = None,
        *,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now_dt = _coerce_now(now)
        with self._lock:
            return self._build_view_locked(now_dt, agy_gemini_snapshot=agy_gemini_snapshot)

    def update(
        self,
        payload: dict[str, Any],
        *,
        now: datetime | float | int | str | None = None,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Payload update kuota Gemini harus berupa objek JSON.")
        now_dt = _coerce_now(now)

        # `prompts_remaining` is accepted and ignored gracefully for legacy callers.
        updates: dict[str, Any] = {}
        if "plan_tier" in payload:
            tier = str(payload.get("plan_tier") or "").strip().lower()
            if tier not in VALID_PLAN_TIERS:
                raise ValueError(
                    f"plan_tier tidak valid: {payload.get('plan_tier')!r}. Pilihan: {', '.join(VALID_PLAN_TIERS)}."
                )
            updates["plan_tier"] = tier

        if "current_used_pct" in payload:
            updates["current_used_pct"] = _validate_pct(payload.get("current_used_pct"), "current_used_pct")
        elif "remaining_pct" in payload and "weekly_used_pct" not in payload:
            rem = _validate_pct(payload.get("remaining_pct"), "remaining_pct")
            updates["current_used_pct"] = None if rem is None else round(100.0 - rem, 1)

        if "weekly_used_pct" in payload:
            updates["weekly_used_pct"] = _validate_pct(payload.get("weekly_used_pct"), "weekly_used_pct")

        if "current_reset_at" in payload:
            updates["current_reset_at"] = _validate_iso_optional(payload.get("current_reset_at"), "current_reset_at")
        elif "reset_at" in payload and "weekly_reset_at" not in payload:
            updates["current_reset_at"] = _validate_iso_optional(payload.get("reset_at"), "reset_at")

        if "weekly_reset_at" in payload:
            updates["weekly_reset_at"] = _validate_iso_optional(payload.get("weekly_reset_at"), "weekly_reset_at")

        if "last_429_at" in payload:
            updates["last_429_at"] = _validate_iso_optional(payload.get("last_429_at"), "last_429_at")

        if "source" in payload:
            src = str(payload.get("source") or "").strip().lower()
            if src == "live":
                raise ValueError(
                    "source='live' ditolak: Gemini Web/Desktop tidak memiliki API kuota lokal live."
                )
            if src not in VALID_SOURCES:
                raise ValueError(
                    f"source tidak valid: {payload.get('source')!r}. Pilihan: {', '.join(VALID_SOURCES)}."
                )
            updates["source"] = src

        if "note" in payload:
            updates["note"] = _validate_note(payload.get("note"))

        with self._lock:
            self._state.update(updates)
            if "source" not in updates:
                self._state["source"] = "manual"
            self._state["updated_at"] = _to_iso_utc(now_dt)
            self._save()
            return self._build_view_locked(now_dt, agy_gemini_snapshot=agy_gemini_snapshot)

    def record_rate_limit(
        self,
        retry_after_seconds: int | float = 0,
        note: str = "",
        *,
        scope: str = "current",
        now: datetime | float | int | str | None = None,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_scope = str(scope or "current").strip().lower()
        if clean_scope not in VALID_RATE_LIMIT_SCOPES:
            raise ValueError(
                f"scope tidak valid: {scope!r}. Pilihan: {', '.join(VALID_RATE_LIMIT_SCOPES)}."
            )
        if isinstance(retry_after_seconds, bool):
            raise ValueError("retry_after_seconds harus angka >= 0.")
        try:
            ra = float(retry_after_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError("retry_after_seconds harus angka >= 0.") from exc
        if not math.isfinite(ra) or ra < 0:
            raise ValueError("retry_after_seconds tidak boleh negatif.")
        ra_clamped = int(min(ra, float(MAX_RETRY_AFTER_SECONDS)))
        clean_note = _validate_note(note)
        now_dt = _coerce_now(now)
        now_iso = _to_iso_utc(now_dt)

        with self._lock:
            self._state["last_429_at"] = now_iso
            self._state["source"] = "event_429"
            self._state[f"{clean_scope}_used_pct"] = 100.0
            if ra_clamped > 0:
                self._state[f"{clean_scope}_reset_at"] = _to_iso_utc(now_dt + timedelta(seconds=ra_clamped))
            if clean_note:
                self._state["note"] = clean_note
            self._state["updated_at"] = now_iso
            self._save()
            return self._build_view_locked(now_dt, agy_gemini_snapshot=agy_gemini_snapshot)

    def mark_reset(
        self,
        *,
        scope: str = "current",
        used_pct: float = 0.0,
        remaining_pct: float | None = None,
        note: str = "",
        next_reset_at: str | None = None,
        now: datetime | float | int | str | None = None,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_scope = str(scope or "current").strip().lower()
        if clean_scope not in VALID_RESET_SCOPES:
            raise ValueError(
                f"scope tidak valid: {scope!r}. Pilihan: {', '.join(VALID_RESET_SCOPES)}."
            )
        if remaining_pct is not None:
            rem_val = _validate_pct(remaining_pct, "remaining_pct")
            target_used = 0.0 if rem_val is None else round(100.0 - rem_val, 1)
        else:
            u_val = _validate_pct(used_pct, "used_pct")
            target_used = 0.0 if u_val is None else u_val

        clean_note = _validate_note(note)
        next_reset = _validate_iso_optional(next_reset_at, "next_reset_at")
        now_dt = _coerce_now(now)
        now_iso = _to_iso_utc(now_dt)

        with self._lock:
            if clean_scope in ("current", "both"):
                self._state["current_used_pct"] = target_used
                self._state["current_reset_at"] = next_reset
            if clean_scope in ("weekly", "both"):
                self._state["weekly_used_pct"] = target_used
                self._state["weekly_reset_at"] = next_reset
            self._state["last_429_at"] = None
            self._state["source"] = "manual"
            if clean_note:
                self._state["note"] = clean_note
            self._state["updated_at"] = now_iso
            self._save()
            return self._build_view_locked(now_dt, agy_gemini_snapshot=agy_gemini_snapshot)
