"""Honest Gemini Web / Desktop consumer quota & reset tracker for RelaySwitcher.

Important limitation (documented honestly):
Gemini Web / Desktop consumer apps do NOT expose a sanctioned local CLI, IPC
socket, or unauthenticated quota/reset API. This module intentionally does NOT
scrape browser cookies or call undocumented internal endpoints.

Instead, `GeminiQuotaTracker`:
- Tracks Gemini Web / Desktop quota via explicit user input (`source="manual"`)
  or observed HTTP 429 events (`source="event_429"`). Never fakes `"live"`.
- Separately surfaces Antigravity CLI's live `"Gemini Models"` quota bucket
  when passed from `agy_capabilities.snapshot_view()`, clearly distinguished so
  users never confuse AGY quotas with consumer Gemini Web quotas.
- Persists cleanly via `load_cache` / `save_cache` callbacks compatible with
  `KanbanStore.get_cache` / `KanbanStore.set_cache`.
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


def _default_state() -> dict[str, Any]:
    return {
        "plan_tier": "free",
        "remaining_pct": None,
        "prompts_remaining": None,
        "reset_at": None,
        "last_429_at": None,
        "source": "manual",
        "note": "",
        "updated_at": None,
    }


def _validate_pct(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValueError("remaining_pct harus angka 0..100 atau null.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError("remaining_pct harus angka 0..100 atau null.") from exc
    if not math.isfinite(num) or num < 0.0 or num > 100.0:
        raise ValueError("remaining_pct harus berada di rentang 0..100.")
    return round(num, 1)


def _validate_prompts(val: Any) -> int | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValueError("prompts_remaining harus bilangan bulat >= 0 atau null.")
    if isinstance(val, float) and (not math.isfinite(val) or not val.is_integer()):
        raise ValueError("prompts_remaining harus bilangan bulat >= 0 atau null.")
    try:
        num = int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError("prompts_remaining harus bilangan bulat >= 0 atau null.") from exc
    if num < 0 or num > 1_000_000:
        raise ValueError("prompts_remaining harus di rentang 0..1000000.")
    return num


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
    """Thread-safe tracker for Gemini Web/Desktop consumer quota (zero cookie scraping)."""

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

        try:
            base["remaining_pct"] = _validate_pct(data.get("remaining_pct"))
        except ValueError:
            base["remaining_pct"] = None
        try:
            base["prompts_remaining"] = _validate_prompts(data.get("prompts_remaining"))
        except ValueError:
            base["prompts_remaining"] = None

        base["reset_at"] = _parse_iso_dt(data.get("reset_at"))
        base["reset_at"] = _to_iso_utc(base["reset_at"]) if base["reset_at"] else None

        base["last_429_at"] = _parse_iso_dt(data.get("last_429_at"))
        base["last_429_at"] = _to_iso_utc(base["last_429_at"]) if base["last_429_at"] else None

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
        reset_dt = _parse_iso_dt(self._state.get("reset_at"))
        last_429_dt = _parse_iso_dt(self._state.get("last_429_at"))
        seconds_until_reset: int | None = None
        reset_elapsed = False
        changed = False

        if reset_dt is not None:
            diff = int((reset_dt - now_dt).total_seconds())
            if diff <= 0:
                seconds_until_reset = 0
                reset_elapsed = True
                # Auto-clear expired 429 flag once reset window passes
                if last_429_dt is not None and last_429_dt <= reset_dt:
                    self._state["last_429_at"] = None
                    last_429_dt = None
                    changed = True
            else:
                seconds_until_reset = diff

        if changed:
            self._save()

        source = self._state["source"]
        tier = self._state["plan_tier"]
        rate_limit_active = last_429_dt is not None and not reset_elapsed

        return {
            "plan_tier": tier,
            "plan_tier_label": PLAN_TIER_LABELS.get(tier, tier),
            "remaining_pct": self._state["remaining_pct"],
            "prompts_remaining": self._state["prompts_remaining"],
            "reset_at": self._state["reset_at"],
            "seconds_until_reset": seconds_until_reset,
            "reset_elapsed": reset_elapsed,
            "reset_label": _format_countdown(seconds_until_reset, reset_elapsed=reset_elapsed),
            "last_429_at": self._state["last_429_at"],
            "rate_limit_active": rate_limit_active,
            "source": source,
            "source_label": SOURCE_LABELS.get(source, source),
            "is_live": False,
            "cookie_scraping_enabled": False,
            "honesty_note": (
                "Gemini Web/Desktop tidak menyediakan API kuota lokal publik tanpa API key. "
                "Data ini dicatat manual atau dari event HTTP 429; RelaySwitcher tidak melakukan cookie scraping."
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

        allowed_keys = {
            "plan_tier",
            "remaining_pct",
            "prompts_remaining",
            "reset_at",
            "last_429_at",
            "source",
            "note",
        }
        updates: dict[str, Any] = {}
        for k, v in payload.items():
            if k not in allowed_keys:
                continue
            if k == "plan_tier":
                tier = str(v or "").strip().lower()
                if tier not in VALID_PLAN_TIERS:
                    raise ValueError(
                        f"plan_tier tidak valid: {v!r}. Pilihan: {', '.join(VALID_PLAN_TIERS)}."
                    )
                updates["plan_tier"] = tier
            elif k == "remaining_pct":
                updates["remaining_pct"] = _validate_pct(v)
            elif k == "prompts_remaining":
                updates["prompts_remaining"] = _validate_prompts(v)
            elif k == "reset_at":
                updates["reset_at"] = _validate_iso_optional(v, "reset_at")
            elif k == "last_429_at":
                updates["last_429_at"] = _validate_iso_optional(v, "last_429_at")
            elif k == "source":
                src = str(v or "").strip().lower()
                if src == "live":
                    raise ValueError(
                        "source='live' ditolak: Gemini Web/Desktop tidak memiliki API kuota lokal live."
                    )
                if src not in VALID_SOURCES:
                    raise ValueError(
                        f"source tidak valid: {v!r}. Pilihan: {', '.join(VALID_SOURCES)}."
                    )
                updates["source"] = src
            elif k == "note":
                updates["note"] = _validate_note(v)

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
        now: datetime | float | int | str | None = None,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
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
            self._state["remaining_pct"] = 0.0
            if self._state.get("prompts_remaining") is not None:
                self._state["prompts_remaining"] = 0
            if ra_clamped > 0:
                self._state["reset_at"] = _to_iso_utc(now_dt + timedelta(seconds=ra_clamped))
            if clean_note:
                self._state["note"] = clean_note
            self._state["updated_at"] = now_iso
            self._save()
            return self._build_view_locked(now_dt, agy_gemini_snapshot=agy_gemini_snapshot)

    def mark_reset(
        self,
        *,
        remaining_pct: float = 100.0,
        note: str = "",
        next_reset_at: str | None = None,
        now: datetime | float | int | str | None = None,
        agy_gemini_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pct = _validate_pct(remaining_pct)
        clean_note = _validate_note(note)
        next_reset = _validate_iso_optional(next_reset_at, "next_reset_at")
        now_dt = _coerce_now(now)
        now_iso = _to_iso_utc(now_dt)

        with self._lock:
            self._state["remaining_pct"] = 100.0 if pct is None else pct
            self._state["prompts_remaining"] = None
            self._state["last_429_at"] = None
            self._state["reset_at"] = next_reset
            self._state["source"] = "manual"
            if clean_note:
                self._state["note"] = clean_note
            self._state["updated_at"] = now_iso
            self._save()
            return self._build_view_locked(now_dt, agy_gemini_snapshot=agy_gemini_snapshot)
