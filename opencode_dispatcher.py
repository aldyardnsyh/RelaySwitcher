"""OpenCode CLI executor for Relay tasks."""

from __future__ import annotations

import atexit
from collections import deque
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from context_envelope import (
    OPENCODE_VISION,
    envelope_from_legacy_task,
    render_opencode_prompt,
    render_with_budget,
    vision_gaps,
)
from roles_registry import get_role, normalize_role

DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
MCP_SERVER_NAME = "gemini-agy-hub"
DEFAULT_AGENT = "agentic"

DEFAULT_MODELS_CACHE_TTL_SECONDS = 600.0
DEFAULT_MODELS_FAILURE_TTL_SECONDS = 60.0
DEFAULT_MODEL_COOLDOWN_SECONDS = 300
MAX_MODEL_COOLDOWN_SECONDS = 86400
MAX_LOG_READ_BYTES = 512 * 1024
MAX_LOG_TAIL_LINES = 500
MODELS_PROBE_TIMEOUT_SECONDS = 20

_INACTIVE_MODEL_STATUSES = frozenset({"deprecated", "disabled", "retired", "inactive", "archived"})
_REASONING_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

# Transparent benchmark registry grounded in published evaluations (Dec 2026).
# Never invent or extrapolate scores: stealth/unbenchmarked models stay "unverified".
# benchmark_score (0..100) drives primary ranking; context/metadata act only as small tie-breakers (max +8).
BENCHMARK_REGISTRY: dict[str, dict[str, Any]] = {
    "opencode/muse-ember-1.1-free": {
        "benchmark_status": "verified",
        "benchmark_score": 92,
        "benchmark_summary": "AA v5 ~40.8-41 (max), Coding Agent Index v2.1: 46",
        "benchmark_source": "Artificial Analysis",
        "identity": "Meta Muse Ember 1.1 (Dec 2026)",
    },
    "opencode/deepseek-v4.1-flash-free": {
        "benchmark_status": "verified",
        "benchmark_score": 90,
        "benchmark_summary": "AA ~40 (1214/max), GPQA-D 90.9-93.4%, LiveCodeBench 91.6%",
        "benchmark_source": "Artificial Analysis / DeepSeek / Hugging Face",
        "identity": "DeepSeek-V4.1-Flash-1214 (552B MoE)",
    },
    "opencode/flint-v1.1-free": {
        "benchmark_status": "partial",
        "benchmark_score": 78,
        "benchmark_summary": "Vendor: SWE-bench Verified 76.6%, Terminal-Bench 2.1 64.5%, MCP-Atlas 66.8%",
        "benchmark_source": "Recursive / Ollama (vendor-reported, no AA v5 yet)",
        "identity": "Recursive Flint 1.1 (39.8B MoE)",
    },
    "opencode/mimo-v2.6-flash-free": {
        "benchmark_status": "partial",
        "benchmark_score": 74,
        "benchmark_summary": "SWE-bench Verified 73.4-74.8% (provider/tracker, no standalone AA v5)",
        "benchmark_source": "OpenRouter / BenchLM / Xiaomi",
        "identity": "Xiaomi MiMo-V2.6-Flash (309B MoE)",
    },
    "opencode/nemotron-3.5-super-vl-free": {
        "benchmark_status": "verified",
        "benchmark_score": 62,
        "benchmark_summary": "AA v5.1.1: 13 (v4.3.2: 26); Vendor: SWE-V 71.1%, LCB v6 88.2%, GPQA-D 89.5%",
        "benchmark_source": "Artificial Analysis / NVIDIA (discrepancy noted)",
        "identity": "NVIDIA Nemotron 3.5 Super VL (120B MoE)",
    },
    "opencode/hy4-flash-free": {
        "benchmark_status": "verified",
        "benchmark_score": 58,
        "benchmark_summary": "AA ~22; Vendor: Terminal-Bench 4.0 44.4%, DeepSWE v1.1 74.9%",
        "benchmark_source": "Artificial Analysis / Tencent",
        "identity": "Tencent Hy4 Flash (220B MoE)",
    },
    "opencode/nemotron-3.5-lightning-free": {
        "benchmark_status": "verified",
        "benchmark_score": 54,
        "benchmark_summary": "AA ~24; SWE-bench Verified 51.6-52.8%, GPQA-D 75.4%, TB 2.1 24.6%",
        "benchmark_source": "Artificial Analysis / NVIDIA",
        "identity": "NVIDIA Nemotron 3.5 Lightning (30B MoE)",
    },
    "opencode/big-pickle": {
        "benchmark_status": "unverified",
        "benchmark_score": 32,
        "benchmark_summary": "Belum terpublikasi (model stealth / anonim; hindari data sensitif)",
        "benchmark_source": "OpenCode Zen (stealth)",
        "identity": "OpenCode Zen stealth alias",
    },
    "opencode/iceman-free": {
        "benchmark_status": "unverified",
        "benchmark_score": 30,
        "benchmark_summary": "Belum terpublikasi (model stealth / anonim; hindari data sensitif)",
        "benchmark_source": "OpenCode Zen (stealth)",
        "identity": "OpenCode Zen stealth alias",
    },
}

_DEFAULT_UNVERIFIED_BENCHMARK: dict[str, Any] = {
    "benchmark_status": "unverified",
    "benchmark_score": 30,
    "benchmark_summary": "Belum terpublikasi / belum dibenchmark di registry",
    "benchmark_source": "Tidak tersedia",
    "identity": "",
}


def get_benchmark_info(model_id: str) -> dict[str, Any]:
    """Return transparent benchmark registry metadata for `model_id` (never guesses scores)."""
    clean_id = str(model_id or "").strip()
    info = BENCHMARK_REGISTRY.get(clean_id) or BENCHMARK_REGISTRY.get(clean_id.lower())
    if info is not None:
        return dict(info)
    return dict(_DEFAULT_UNVERIFIED_BENCHMARK)

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_LOG_FILE_RE = re.compile(r"^opencode-task-(\d+)\.log$")
_HEADER_RE = re.compile(r"===== RELAY OPENCODE (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) =====")
_META_RE = re.compile(r"^task_id=(\d+)\s+agent=(\S+)\s+model=(\S+)\s+workspace=(.+)$")
_TITLE_RE = re.compile(r"^#\s*Relay Task\s*#[^:]+:\s*(.+)$")
_FOOTER_RE = re.compile(
    r"===== RELAY OPENCODE SELESAI exit=(\S+) timed_out=(True|False) elapsed=([\d.]+)s ====="
)
_OUTPUT_MARKER = "===== OUTPUT ====="
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.:/-]+$")

_RETRY_AFTER_RE = re.compile(
    r"(?:retry[-_\s]*after|try again in|wait|resets? in|retry in)\s*[:=]?\s*"
    r"(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)?\b",
    re.IGNORECASE,
)
_HTTP_429_RE = re.compile(
    r"(?:\bhttp[/\s]*1?\.\d\s+429\b|\bstatus(?:\s+code)?\s*[:=]?\s*429\b|"
    r"\berror\s*[:=]?\s*429\b|\bcode\s*[:=]?\s*429\b|\b429\s+too\s+many\s+requests\b|"
    r"\btoo\s+many\s+requests\b)",
    re.IGNORECASE,
)
_RATE_LIMIT_PHRASE_RE = re.compile(
    r"(?:\brate[\s_-]*limit[\s_-]*(?:exceeded|reached|hit|error|exhausted)\b|"
    r"\b(?:hit|exceeded|reached)\s+(?:your\s+|the\s+|a\s+)?rate[\s_-]*limit\b|"
    r"\b(?:you\s+are|being)\s+rate[\s_-]*limited\b|"
    r"\b(?:RateLimitError|TooManyRequestsError|TooManyRequests)\b|"
    r"\bquota[\s_-]*(?:exceeded|exhausted)\b|"
    r"\busage[\s_-]*limit[\s_-]*reached\b|"
    r"\bfree[\s_-]*(?:tier|usage)[\s_-]*limit\b|"
    r"\bresource[\s_-]*exhausted\b|"
    r"\binsufficient[\s_-]*quota\b|"
    r"\bout\s+of\s+credits\b|"
    r"\brequest[\s_-]*throttl(?:ed|ing)\b)",
    re.IGNORECASE,
)

# Secret redaction patterns (order matters: quoted JSON/header forms before generic k=v).
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"',;]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)(\"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
            r"csrf[_-]?token|client[_-]?secret|password|secret|token|x-api-key)\"\s*:\s*\")[^\"]+(\")"
        ),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(
            r"(?i)(\b(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
            r"csrf[_-]?token|csrf|client[_-]?secret|password|secret|token|x-api-key)\s*[:=]\s*)([^\s\"',;&\)]+)"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)(--token\s+)[^\s\"']+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"\b(?:sk|cfut|glpat)-[A-Za-z0-9_-]{16,}\b"),
        "[REDACTED]",
    ),
    (
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,}\b"),
        "[REDACTED]",
    ),
    (
        re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
        "[REDACTED]",
    ),
)


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text or "")


def redact_log_text(text: str) -> str:
    """Redact Bearer tokens, API keys, CSRF tokens, passwords, and secrets from log text."""
    out = str(text or "")
    if not out:
        return ""
    for pattern, repl in _REDACT_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _parse_optional_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except Exception:
        return None


def _parse_optional_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return max(0, int(val))
    except Exception:
        return 0


def _normalize_model_record(model_id: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalize raw `opencode models --verbose` metadata into a consistent model dict."""
    clean_id = _strip_ansi(str(model_id or "")).strip()
    provider_prefix = clean_id.split("/", 1)[0] if "/" in clean_id else "default"
    m = meta if isinstance(meta, dict) else {}
    has_meta = bool(m)

    provider = str(m.get("providerID") or m.get("provider") or provider_prefix).strip() or provider_prefix
    name = str(m.get("name") or clean_id.split("/", 1)[-1]).strip()
    status = str(m.get("status") or "active").strip().lower() or "active"

    cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}
    cache_cost = cost.get("cache") if isinstance(cost.get("cache"), dict) else {}
    cost_input = _parse_optional_float(cost.get("input"))
    cost_output = _parse_optional_float(cost.get("output"))
    cost_cache_read = _parse_optional_float(cache_cost.get("read"))
    cost_cache_write = _parse_optional_float(cache_cost.get("write"))

    limit = m.get("limit") if isinstance(m.get("limit"), dict) else {}
    context_length = _parse_optional_int(limit.get("context") or m.get("context_length"))
    max_output = _parse_optional_int(limit.get("output") or m.get("max_output"))

    caps = m.get("capabilities") if isinstance(m.get("capabilities"), dict) else {}
    input_caps = caps.get("input") if isinstance(caps.get("input"), dict) else {}
    reasoning = bool(caps.get("reasoning")) if "reasoning" in caps else bool(m.get("reasoning", False))
    interleaved = bool(caps.get("interleaved")) if "interleaved" in caps else bool(m.get("interleaved", False))
    toolcall = bool(caps.get("toolcall")) if "toolcall" in caps else bool(m.get("toolcall", False))
    supports_image = bool(input_caps.get("image")) if "image" in input_caps else bool(m.get("supports_image", False))

    variants = m.get("variants") if isinstance(m.get("variants"), dict) else {}
    raw_efforts: list[str] = []
    if variants:
        for k, v in variants.items():
            key_l = str(k).strip().lower()
            if key_l in _REASONING_EFFORT_ORDER or (isinstance(v, dict) and "reasoningEffort" in v):
                if key_l and key_l not in raw_efforts:
                    raw_efforts.append(key_l)
    elif isinstance(m.get("reasoning_efforts"), list):
        raw_efforts = [str(x).strip().lower() for x in m["reasoning_efforts"] if str(x).strip()]

    thinking = bool(interleaved or any(e in ("low", "medium", "high", "xhigh", "max") for e in raw_efforts) or m.get("thinking", False))
    release_date = str(m.get("release_date") or "").strip()[:10]

    record: dict[str, Any] = {
        "id": clean_id,
        "provider": provider,
        "name": name,
        "status": status,
        "has_metadata": has_meta,
        "cost_input": cost_input,
        "cost_output": cost_output,
        "cost_cache_read": cost_cache_read,
        "cost_cache_write": cost_cache_write,
        "context_length": context_length,
        "max_output": max_output,
        "reasoning": reasoning,
        "thinking": thinking,
        "interleaved": interleaved,
        "toolcall": toolcall,
        "supports_image": supports_image,
        "reasoning_efforts": raw_efforts,
        "release_date": release_date,
    }
    record["is_free"] = is_free_model(clean_id, record)
    return record


def _parse_models_verbose(stdout: str) -> list[dict[str, Any]]:
    """Parse `opencode models --verbose` stream (`provider/id\\n{json}`)."""
    text = stdout or ""
    decoder = json.JSONDecoder()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    idx = 0
    length = len(text)
    while idx < length:
        nl = text.find("\n", idx)
        if nl == -1:
            line = _strip_ansi(text[idx:]).strip()
            idx = length
        else:
            line = _strip_ansi(text[idx:nl]).strip()
            idx = nl + 1
        if not line or not _MODEL_ID_RE.match(line):
            continue
        meta_obj: dict[str, Any] | None = None
        cursor = idx
        while cursor < length and text[cursor].isspace():
            cursor += 1
        if cursor < length and text[cursor] == "{":
            try:
                parsed, end = decoder.raw_decode(text, cursor)
                if isinstance(parsed, dict):
                    meta_obj = parsed
                    idx = end
            except Exception:
                meta_obj = None
        if line not in seen:
            seen.add(line)
            out.append(_normalize_model_record(line, meta_obj))
    return out


def is_free_model(model_id: str, meta: dict[str, Any] | None = None) -> bool:
    """Return True only when a model is genuinely free-tier according to pricing metadata.

    When explicit cost metadata is present (`cost.input`/`cost.output` or normalized
    `cost_input`/`cost_output`), a model is free ONLY if input and output (and cache
    costs if specified) are strictly 0. Without cost metadata, fall back conservatively
    to explicit `-free` / `:free` tags.
    """
    m = meta if isinstance(meta, dict) else {}
    cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}
    cache_cost = cost.get("cache") if isinstance(cost.get("cache"), dict) else {}

    cost_in = _parse_optional_float(m.get("cost_input") if "cost_input" in m else cost.get("input"))
    cost_out = _parse_optional_float(m.get("cost_output") if "cost_output" in m else cost.get("output"))
    cache_read = _parse_optional_float(m.get("cost_cache_read") if "cost_cache_read" in m else cache_cost.get("read"))
    cache_write = _parse_optional_float(m.get("cost_cache_write") if "cost_cache_write" in m else cache_cost.get("write"))

    if cost_in is not None or cost_out is not None:
        if (cost_in or 0.0) > 0.0 or (cost_out or 0.0) > 0.0:
            return False
        if (cache_read or 0.0) > 0.0 or (cache_write or 0.0) > 0.0:
            return False
        return True

    low = str(model_id or "").strip().lower()
    return low.endswith("-free") or low.endswith(":free")


def _format_ctx_short(tokens: int) -> str:
    n = int(tokens or 0)
    if n >= 1_000_000:
        return "1M" if n in (1_000_000, 1_048_576) else f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{round(n / 1_000)}k"
    return str(n) if n > 0 else "-"


def _score_free_model(model: dict[str, Any], in_cooldown: bool) -> tuple[int, str, dict[str, Any]]:
    """Score a free active model: verified coding/reasoning benchmarks FIRST, metadata as tie-breaker only."""
    model_id = str(model.get("id") or "")
    bench = get_benchmark_info(model_id)
    bench_status = str(bench["benchmark_status"])
    bench_score = int(bench["benchmark_score"])
    bench_summary = str(bench["benchmark_summary"])

    # Small capped tie-breaker (+8 max) so 1M context or metadata flags NEVER outrank stronger benchmarks.
    tie_bonus = 0
    tags: list[str] = []
    if bool(model.get("toolcall")):
        tie_bonus += 3
        tags.append("Toolcall")
    ctx = int(model.get("context_length") or 0)
    if ctx >= 1_000_000:
        tie_bonus += 2
    elif ctx >= 250_000:
        tie_bonus += 1
    if ctx > 0:
        tags.append(f"{_format_ctx_short(ctx)} ctx")
    if bool(model.get("reasoning")):
        tie_bonus += 2
    if bool(model.get("interleaved")):
        tie_bonus += 1

    total = bench_score + min(8, tie_bonus)

    status_tag = {
        "verified": "Terverifikasi",
        "partial": "Parsial",
        "unverified": "Stealth/Unverified",
    }.get(bench_status, "Unverified")

    reason_parts = [status_tag, bench_summary]
    if tags:
        reason_parts.append(" | ".join(tags))
    if in_cooldown:
        total -= 60
        reason_parts.append("Cooldown")

    return (int(total), " | ".join(reason_parts), bench)


def rank_free_models(
    models: list[dict[str, Any]],
    cooldowns: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Filter to active genuinely free models and rank benchmark-first (verified > partial > unverified)."""
    cd_map = cooldowns if isinstance(cooldowns, dict) else {}
    scored: list[tuple[tuple[int, int, int, int, str], dict[str, Any]]] = []
    status_priority = {"verified": 2, "partial": 1, "unverified": 0}

    for raw in models or []:
        if not isinstance(raw, dict):
            continue
        model_id = str(raw.get("id") or "").strip()
        if not model_id:
            continue
        rec = raw if "cost_input" in raw and "context_length" in raw else _normalize_model_record(model_id, raw)
        status = str(rec.get("status") or "active").lower()
        if status in _INACTIVE_MODEL_STATUSES:
            continue
        if not is_free_model(model_id, rec):
            continue
        cd = cd_map.get(model_id)
        score, rank_reason, bench = _score_free_model(rec, in_cooldown=cd is not None)
        entry = {
            "id": rec["id"],
            "provider": rec["provider"],
            "name": rec["name"],
            "status": rec["status"],
            "is_free": True,
            "reasoning": bool(rec["reasoning"]),
            "thinking": bool(rec["thinking"]),
            "interleaved": bool(rec["interleaved"]),
            "toolcall": bool(rec["toolcall"]),
            "supports_image": bool(rec["supports_image"]),
            "reasoning_efforts": list(rec["reasoning_efforts"]),
            "context_length": int(rec["context_length"]),
            "max_output": int(rec["max_output"]),
            "release_date": str(rec["release_date"]),
            "benchmark_status": str(bench["benchmark_status"]),
            "benchmark_score": int(bench["benchmark_score"]),
            "benchmark_summary": str(bench["benchmark_summary"]),
            "benchmark_source": str(bench["benchmark_source"]),
            "score": int(score),
            "rank": 0,
            "rank_reason": rank_reason,
            "cooldown": cd,
        }
        # Rank strictly by total score (benchmark-driven), then raw benchmark_score,
        # verification level, context tie-breaker, then ID ascending.
        sort_key = (
            -entry["score"],
            -entry["benchmark_score"],
            -status_priority.get(entry["benchmark_status"], 0),
            -entry["context_length"],
            entry["id"],
        )
        scored.append((sort_key, entry))

    scored.sort(key=lambda pair: pair[0])
    ranked: list[dict[str, Any]] = []
    for idx, (_key, entry) in enumerate(scored, start=1):
        entry["rank"] = idx
        ranked.append(entry)
    return ranked


def _build_model_response(
    *,
    ok: bool,
    source: str,
    fetched_at: str,
    raw_models: list[dict[str, Any]],
    cooldowns: dict[str, dict[str, Any]],
    free_only_supported: bool,
    error: str,
) -> dict[str, Any]:
    free_models = rank_free_models(raw_models, cooldowns=cooldowns)
    available_free = [m["id"] for m in free_models if m.get("cooldown") is None]
    recommended_primary = available_free[0] if available_free else None
    fallback_chain = available_free[1:] if len(available_free) > 1 else []
    models_out = [
        {
            "id": item["id"],
            "provider": item["provider"],
            "is_free": bool(item.get("is_free", False)),
            "reasoning": bool(item.get("reasoning", False)),
            "thinking": bool(item.get("thinking", False)),
            "toolcall": bool(item.get("toolcall", False)),
            "context_length": int(item.get("context_length", 0)),
            "max_output": int(item.get("max_output", 0)),
            "cooldown": cooldowns.get(item["id"]),
        }
        for item in raw_models
    ]
    return {
        "ok": ok,
        "source": source,
        "fetched_at": fetched_at,
        "models": models_out,
        "free_only_supported": bool(free_only_supported),
        "free_models": free_models,
        "recommended_primary_free": recommended_primary,
        "fallback_free_chain": fallback_chain,
        "cooldowns": cooldowns,
        "error": error,
    }


def _extract_output_section(text: str) -> str:
    """Return text after the last OUTPUT marker so task prompt words never trigger false 429s."""
    raw = str(text or "")
    idx = raw.rfind(_OUTPUT_MARKER)
    if idx >= 0:
        return raw[idx + len(_OUTPUT_MARKER):]
    return raw


def _parse_retry_after_seconds(text: str) -> int:
    match = _RETRY_AFTER_RE.search(text or "")
    if not match:
        return 0
    try:
        value = int(match.group(1))
    except Exception:
        return 0
    unit = (match.group(2) or "s").lower()
    if unit.startswith("h"):
        secs = value * 3600
    elif unit.startswith("m"):
        secs = value * 60
    else:
        secs = value
    return max(1, min(MAX_MODEL_COOLDOWN_SECONDS, secs))


def parse_rate_limit(text: str) -> dict[str, Any]:
    """Detect HTTP 429, rate limit, quota exhaustion, and retry-after hints in OpenCode output."""
    clean = _strip_ansi(_extract_output_section(text))
    if not clean.strip():
        return {"rate_limited": False, "retry_after_seconds": 0, "reason": ""}

    match = _HTTP_429_RE.search(clean)
    if match:
        reason = " ".join(match.group(0).split())[:120]
        retry_after = _parse_retry_after_seconds(clean) or DEFAULT_MODEL_COOLDOWN_SECONDS
        return {"rate_limited": True, "retry_after_seconds": retry_after, "reason": reason}

    match = _RATE_LIMIT_PHRASE_RE.search(clean)
    if match:
        reason = " ".join(match.group(0).split())[:120]
        retry_after = _parse_retry_after_seconds(clean) or DEFAULT_MODEL_COOLDOWN_SECONDS
        return {"rate_limited": True, "retry_after_seconds": retry_after, "reason": reason}

    return {"rate_limited": False, "retry_after_seconds": 0, "reason": ""}


def _safe_resolve_log_path(log_dir: Path, task_id: int) -> Path | None:
    """Resolve `opencode-task-<id>.log` strictly inside `log_dir` (blocks traversal/symlinks)."""
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        return None
    try:
        root = log_dir.resolve()
        candidate = log_dir / f"opencode-task-{task_id}.log"
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            return None
        if not resolved.is_file():
            return None
        return resolved
    except Exception:
        return None


def _read_tail_bytes(path: Path, max_bytes: int = MAX_LOG_READ_BYTES) -> tuple[str, int, bool]:
    """Read up to `max_bytes` from the end of `path` safely."""
    size = path.stat().st_size
    truncated = size > max_bytes
    with path.open("rb") as fh:
        if truncated:
            fh.seek(size - max_bytes)
        data = fh.read(max_bytes)
    text = data.decode("utf-8", errors="replace")
    if truncated:
        nl = text.find("\n")
        if nl >= 0:
            text = text[nl + 1:]
    return (text, size, truncated)


def _parse_log_metadata(path: Path) -> dict[str, Any]:
    """Extract metadata from the latest run header/footer inside an opencode-task-*.log file."""
    info: dict[str, Any] = {
        "title": "",
        "agent": "",
        "model": "",
        "started_at": "",
        "ended_at": "",
        "elapsed_seconds": None,
        "exit_code": None,
        "timed_out": False,
        "status": "finished",
        "bytes_written": 0,
        "last_line": "",
        "rate_limited": False,
        "retry_after_seconds": 0,
    }
    try:
        stat = path.stat()
        info["bytes_written"] = int(stat.st_size)
        info["ended_at"] = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        raw, _size, _trunc = _read_tail_bytes(path, MAX_LOG_READ_BYTES)
    except Exception:
        return info

    # Focus on the latest invocation section if the file was appended across retries.
    blocks = _HEADER_RE.split(raw)
    if len(blocks) >= 3:
        info["started_at"] = blocks[-2]
        section = blocks[-1]
    else:
        section = raw

    lines = section.splitlines()
    for line in lines[:40]:
        s = line.strip()
        if not info["agent"]:
            mm = _META_RE.match(s)
            if mm:
                info["agent"] = mm.group(2)
                info["model"] = mm.group(3)
        if not info["title"]:
            tm = _TITLE_RE.match(s)
            if tm:
                info["title"] = tm.group(1).strip()[:120]

    footer_match = None
    for fm in _FOOTER_RE.finditer(section):
        footer_match = fm
    if footer_match:
        raw_code = footer_match.group(1)
        try:
            info["exit_code"] = None if raw_code == "None" else int(raw_code)
        except Exception:
            info["exit_code"] = None
        info["timed_out"] = footer_match.group(2) == "True"
        try:
            info["elapsed_seconds"] = float(footer_match.group(3))
        except Exception:
            info["elapsed_seconds"] = None
        if info["timed_out"]:
            info["status"] = "timeout"
        elif info["exit_code"] == 0:
            info["status"] = "completed"
        else:
            info["status"] = "failed"
    else:
        info["status"] = "unknown"

    output_part = _extract_output_section(section)
    rl = parse_rate_limit(output_part)
    info["rate_limited"] = bool(rl["rate_limited"])
    info["retry_after_seconds"] = int(rl["retry_after_seconds"])
    if info["rate_limited"] and info["status"] in ("failed", "timeout"):
        info["status"] = "rate_limited"

    for line in reversed(output_part.splitlines()):
        cleaned = _strip_ansi(line).strip()
        if not cleaned or cleaned.startswith("===== RELAY OPENCODE"):
            continue
        info["last_line"] = redact_log_text(cleaned)[:200]
        break
    return info

ROLE_TO_AGENT: dict[str, str] = {
    "architect": "architect",
    "frontend": "frontend",
    "backend": "backend",
    "devops": "devops",
    "security": "security",
    "bug-hunter": "qa",
    "bug-fixer": "build",
    "ai-engineer": "aiml",
    "mlops": "data-engineer",
    "ux-reviewer": "designer",
    "ui-designer": "designer",
    "graphic-designer": "illustrator",
    "media-producer": "media-producer",
    "researcher": "researcher",
    "crawler": "researcher",
    "analyst": "analyst",
    "fact-checker": "analyst",
    "planner": "project-manager",
    "communicator": "docs-writer",
}

PASSTHROUGH_AGENTS: set[str] = {
    "project-manager",
    "designer",
    "ux-writer",
    "mobile",
    "data-engineer",
    "qa",
    "aiml",
    "illustrator",
    "motion-designer",
    "audio-producer",
    "marketer",
    "docs-writer",
    "business-ops",
    "compliance-officer",
    "agent-engineer",
    "performance-engineer",
    "build",
    "plan",
    "agentic",
}


def resolve_agent(role_id: str | None) -> str:
    raw = str(role_id or "").strip().lower().replace("_", "-").replace(" ", "-")
    norm = normalize_role(role_id)
    if norm in ROLE_TO_AGENT:
        return ROLE_TO_AGENT[norm]
    if norm in PASSTHROUGH_AGENTS:
        return norm
    if raw in PASSTHROUGH_AGENTS:
        return raw
    return DEFAULT_AGENT


def opencode_config_path() -> Path:
    override = str(os.environ.get("OPENCODE_CONFIG", "")).strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "opencode" / "opencode.json"


def resolve_cli() -> str:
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


def ensure_mcp_config(local_mcp_url: str) -> dict[str, Any]:
    path = opencode_config_path()
    desired = {"type": "remote", "url": str(local_mcp_url).strip(), "enabled": True}
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {
                "ok": False,
                "path": str(path),
                "changed": False,
                "error": f"Config OpenCode bukan JSON valid ({path}): {exc}",
            }
        if not isinstance(loaded, dict):
            return {
                "ok": False,
                "path": str(path),
                "changed": False,
                "error": f"Config OpenCode harus berupa objek JSON ({path}).",
            }
        data = loaded

    mcp = data.get("mcp")
    if not isinstance(mcp, dict):
        mcp = {}
    current = mcp.get(MCP_SERVER_NAME)
    if isinstance(current, dict) and current.get("type") == "remote" and current.get("url") == desired["url"] and current.get("enabled") is True:
        return {"ok": True, "path": str(path), "changed": False, "error": ""}

    mcp[MCP_SERVER_NAME] = desired
    data["mcp"] = mcp
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".relay.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        return {
            "ok": False,
            "path": str(path),
            "changed": False,
            "error": f"Gagal menulis config OpenCode ({path}): {exc}",
        }
    return {"ok": True, "path": str(path), "changed": True, "error": ""}


def build_opencode_prompt(
    task: dict[str, Any],
    *,
    board: dict[str, Any] | None,
    upstream: list[dict[str, Any]],
    role_id: str,
    agent: str,
    workspace_path: str,
    review_feedback: str = "",
    review_round: int = 0,
    envelope: dict[str, Any] | None = None,
) -> str:
    env = envelope
    if env is None:
        task_copy = dict(task)
        if upstream and not task_copy.get("upstream"):
            task_copy["upstream"] = upstream
        env = envelope_from_legacy_task(
            task_copy,
            board=board,
            role_id=role_id,
            executor="opencode",
            review_feedback=review_feedback,
            review_round=review_round,
            workspace_path=workspace_path,
        )
    rendered, _meta = render_with_budget(env, lambda e: render_opencode_prompt(e, agent=agent))
    return rendered


class OpenCodeExecutorManager:
    """Runs `opencode run` subprocesses with bounded concurrency, logs, and timeout cleanup."""

    def __init__(
        self,
        app_dir: Path | None = None,
        timeout_seconds: int = 1800,
        max_concurrent: int = 3,
    ) -> None:
        self.app_dir = Path(app_dir) if app_dir is not None else Path(__file__).parent.resolve()
        self.log_dir = self.app_dir / "logs"
        self.timeout_seconds = max(30, int(timeout_seconds or 1800))
        self.max_concurrent = max(1, int(max_concurrent or 3))
        self._lock = threading.Lock()
        self._procs: dict[int, dict[str, Any]] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=100)
        self._stopped_tasks: set[int] = set()
        self._cooldowns: dict[str, dict[str, Any]] = {}
        self._models_cache: dict[str, Any] | None = None
        self._models_cache_at: float = 0.0
        self._models_cache_ttl: float = DEFAULT_MODELS_CACHE_TTL_SECONDS
        atexit.register(self.stop_all)

    def _prune_cooldowns_locked(self, now_epoch: float | None = None) -> None:
        now = time.time() if now_epoch is None else now_epoch
        expired = [m for m, info in self._cooldowns.items() if float(info.get("expires_at", 0.0)) <= now]
        for m in expired:
            self._cooldowns.pop(m, None)

    def record_model_cooldown(
        self,
        model: str,
        seconds: int = DEFAULT_MODEL_COOLDOWN_SECONDS,
        reason: str = "",
    ) -> dict[str, Any]:
        """Put a model in temporary cooldown after HTTP 429 / quota exhaustion."""
        clean_model = str(model or "").strip()
        if not clean_model:
            return {"ok": False, "error": "model kosong"}
        secs = max(10, min(MAX_MODEL_COOLDOWN_SECONDS, int(seconds or DEFAULT_MODEL_COOLDOWN_SECONDS)))
        now = time.time()
        expires_at = now + secs
        entry = {
            "model": clean_model,
            "reason": redact_log_text(str(reason or "")).strip()[:160],
            "recorded_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "until": datetime.fromtimestamp(expires_at).isoformat(timespec="seconds"),
            "expires_at": expires_at,
        }
        with self._lock:
            self._prune_cooldowns_locked(now)
            self._cooldowns[clean_model] = entry
        return {
            "ok": True,
            "model": clean_model,
            "remaining_seconds": secs,
            "until": entry["until"],
            "reason": entry["reason"],
        }

    def get_model_cooldowns(self) -> dict[str, dict[str, Any]]:
        """Return active model cooldowns, automatically pruning expired entries."""
        now = time.time()
        with self._lock:
            self._prune_cooldowns_locked(now)
            return {
                model: {
                    "model": model,
                    "reason": info["reason"],
                    "recorded_at": info["recorded_at"],
                    "until": info["until"],
                    "remaining_seconds": max(1, int(round(info["expires_at"] - now))),
                }
                for model, info in self._cooldowns.items()
            }

    def clear_model_cooldown(self, model: str) -> bool:
        clean_model = str(model or "").strip()
        with self._lock:
            return self._cooldowns.pop(clean_model, None) is not None

    def pick_available_model(
        self,
        preferred: str = "",
        fallback_chain: list[str] | None = None,
        *,
        free_only: bool = True,
    ) -> str | None:
        """Pick the highest-priority non-cooled-down model.

        When `free_only=True`:
        - If `preferred` is empty or `"auto"`, dynamically syncs and picks from ranked free models.
        - If the model catalog cache is loaded with pricing metadata, skips any paid or retired
          model (or disappeared model ID) and falls through to ranked healthy free models.
        - Returns `None` when all eligible models are exhausted/cooling down so callers can fail
          over cleanly to AGY/Gemini.
        """
        raw_preferred = str(preferred or "").strip()
        is_auto = not raw_preferred or raw_preferred.lower() == "auto"

        if is_auto:
            with self._lock:
                has_cache = self._models_cache is not None
            if not has_cache:
                self.list_models(force_refresh=False)

        now = time.time()
        with self._lock:
            self._prune_cooldowns_locked(now)
            cooldown_keys = set(self._cooldowns.keys())
            cached = self._models_cache
            raw_models = list(cached["raw_models"]) if cached else []
            has_real_catalog = bool(cached and cached.get("ok") and cached.get("free_only_supported"))
            cd_snapshot = {
                m: {"model": m, "until": info["until"]}
                for m, info in self._cooldowns.items()
            }

        meta_by_id = {m["id"]: m for m in raw_models}
        explicit: list[str] = []
        seen: set[str] = set()
        for raw in ([] if is_auto else [raw_preferred]) + list(fallback_chain or []):
            item = str(raw or "").strip()
            if not item or item.lower() == "auto" or item in seen:
                continue
            seen.add(item)
            explicit.append(item)

        eligible: list[str] = []
        for cand in explicit:
            meta = meta_by_id.get(cand)
            if meta is not None:
                if str(meta.get("status") or "active").lower() in _INACTIVE_MODEL_STATUSES:
                    continue
                if free_only and not is_free_model(cand, meta):
                    continue
                eligible.append(cand)
            else:
                # If a live metadata catalog is loaded and free_only is active, reject unknown/removed IDs.
                if free_only and has_real_catalog:
                    continue
                eligible.append(cand)

        if free_only and raw_models:
            ranked_free = rank_free_models(raw_models, cooldowns=cd_snapshot)
            for fm in ranked_free:
                fid = fm["id"]
                if fid not in seen:
                    seen.add(fid)
                    eligible.append(fid)
        elif not free_only and is_auto and raw_models:
            for m in raw_models:
                mid = m["id"]
                if str(m.get("status") or "active").lower() in _INACTIVE_MODEL_STATUSES:
                    continue
                if mid not in seen:
                    seen.add(mid)
                    eligible.append(mid)

        for cand in eligible:
            if cand not in cooldown_keys:
                return cand
        return None

    def list_models(self, force_refresh: bool = False) -> dict[str, Any]:
        """Discover local OpenCode models (`--verbose` with fallback) and rank free-tier options."""
        now_mono = time.monotonic()
        cooldowns = self.get_model_cooldowns()
        with self._lock:
            cached = self._models_cache
            cache_age = now_mono - self._models_cache_at
            cache_ttl = self._models_cache_ttl
        if cached is not None and not force_refresh and cache_age < cache_ttl:
            return _build_model_response(
                ok=cached["ok"],
                source="cache",
                fetched_at=cached["fetched_at"],
                raw_models=cached["raw_models"],
                cooldowns=cooldowns,
                free_only_supported=bool(cached.get("free_only_supported", False)),
                error=cached["error"],
            )

        exe = resolve_cli()
        fetched_at = datetime.now().isoformat(timespec="seconds")
        raw_models: list[dict[str, Any]] = []
        free_only_supported = False
        error = ""
        ok = False
        source = "fallback"

        if not exe:
            error = "CLI opencode tidak ditemukan."
        else:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            # Try verbose metadata first (with --refresh only on explicit force_refresh),
            # then fall back to plain `models` for older CLI builds.
            attempts: list[tuple[list[str], bool]] = []
            if force_refresh:
                attempts.append(([exe, "models", "--verbose", "--refresh"], True))
            attempts.append(([exe, "models", "--verbose"], True))
            attempts.append(([exe, "models"], False))

            for cmd, is_verbose in attempts:
                try:
                    res = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=MODELS_PROBE_TIMEOUT_SECONDS,
                        shell=False,
                        creationflags=creationflags,
                    )
                    if res.returncode == 0:
                        if is_verbose:
                            parsed = _parse_models_verbose(res.stdout or "")
                            if parsed:
                                raw_models = parsed
                                free_only_supported = any(m.get("has_metadata") for m in parsed)
                                ok = True
                                source = "cli"
                                error = ""
                                break
                        else:
                            seen: set[str] = set()
                            plain_models: list[dict[str, Any]] = []
                            for line in (res.stdout or "").splitlines():
                                item = _strip_ansi(line).strip()
                                if item and _MODEL_ID_RE.match(item) and item not in seen:
                                    seen.add(item)
                                    plain_models.append(_normalize_model_record(item, None))
                            if plain_models:
                                raw_models = plain_models
                                free_only_supported = False
                                ok = True
                                source = "cli"
                                error = ""
                                break
                        error = "Output `opencode models` kosong."
                    else:
                        err_txt = _strip_ansi((res.stderr or res.stdout or "").strip())
                        error = redact_log_text(err_txt)[:200] or f"opencode models exit {res.returncode}"
                except subprocess.TimeoutExpired:
                    error = f"`opencode models` timeout setelah {MODELS_PROBE_TIMEOUT_SECONDS} detik."
                except Exception as exc:
                    error = f"Gagal menjalankan `opencode models`: {type(exc).__name__}: {exc}"

        if not raw_models:
            raw_models = [_normalize_model_record(DEFAULT_MODEL, None)]

        ttl = DEFAULT_MODELS_CACHE_TTL_SECONDS if ok else DEFAULT_MODELS_FAILURE_TTL_SECONDS
        with self._lock:
            self._models_cache = {
                "ok": ok,
                "fetched_at": fetched_at,
                "raw_models": raw_models,
                "free_only_supported": free_only_supported,
                "error": error,
            }
            self._models_cache_at = time.monotonic()
            self._models_cache_ttl = ttl

        return _build_model_response(
            ok=ok,
            source=source,
            fetched_at=fetched_at,
            raw_models=raw_models,
            cooldowns=cooldowns,
            free_only_supported=free_only_supported,
            error=error,
        )

    def status(self) -> dict[str, Any]:
        cli = resolve_cli()
        now = time.monotonic()
        cooldowns = self.get_model_cooldowns()
        with self._lock:
            running = [
                {
                    "task_id": tid,
                    "pid": info["pid"],
                    "title": info.get("title", ""),
                    "agent": info["agent"],
                    "model": info["model"],
                    "workspace_path": info["workspace_path"],
                    "log_path": info["log_path"],
                    "started_at": info["started_at"],
                    "elapsed_seconds": round(now - info["started_monotonic"], 1),
                }
                for tid, info in self._procs.items()
            ]
        return {
            "available": bool(cli),
            "cli_path": cli,
            "timeout_seconds": self.timeout_seconds,
            "max_concurrent": self.max_concurrent,
            "running_count": len(running),
            "running": running,
            "cooldowns_count": len(cooldowns),
        }

    def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        """List active in-memory runs plus recent finished/log-file runs (newest first)."""
        capped = max(1, min(200, int(limit or 30)))
        now_mono = time.monotonic()
        sessions: dict[int, dict[str, Any]] = {}

        with self._lock:
            active_items = list(self._procs.items())
            history_items = list(self._history)

        for tid, info in active_items:
            log_path_str = str(info.get("log_path") or "")
            bytes_written = 0
            last_line = ""
            rate_limited = False
            retry_after = 0
            lp = _safe_resolve_log_path(self.log_dir, tid)
            if lp is not None:
                try:
                    bytes_written = int(lp.stat().st_size)
                    tail_txt, _sz, _tr = _read_tail_bytes(lp, 16 * 1024)
                    out_part = _extract_output_section(tail_txt)
                    rl = parse_rate_limit(out_part)
                    rate_limited = bool(rl["rate_limited"])
                    retry_after = int(rl["retry_after_seconds"])
                    for line in reversed(out_part.splitlines()):
                        cleaned = _strip_ansi(line).strip()
                        if cleaned and not cleaned.startswith("===== RELAY OPENCODE"):
                            last_line = redact_log_text(cleaned)[:200]
                            break
                except Exception:
                    pass
            sessions[tid] = {
                "task_id": tid,
                "title": str(info.get("title") or f"Relay Task #{tid}"),
                "agent": str(info.get("agent") or DEFAULT_AGENT),
                "model": str(info.get("model") or DEFAULT_MODEL),
                "pid": int(info["pid"]),
                "status": "running",
                "started_at": str(info.get("started_at") or ""),
                "ended_at": "",
                "elapsed_seconds": round(max(0.0, now_mono - float(info["started_monotonic"])), 1),
                "exit_code": None,
                "timed_out": False,
                "log_path": log_path_str,
                "rate_limited": rate_limited,
                "retry_after_seconds": retry_after,
                "last_line": last_line,
                "bytes_written": bytes_written,
            }

        for rec in reversed(history_items):
            tid = int(rec["task_id"])
            if tid not in sessions:
                sessions[tid] = dict(rec)

        if self.log_dir.is_dir():
            log_files: list[tuple[float, int, Path]] = []
            try:
                for entry in self.log_dir.iterdir():
                    m = _LOG_FILE_RE.match(entry.name)
                    if not m or entry.is_symlink() or not entry.is_file():
                        continue
                    tid = int(m.group(1))
                    if tid in sessions:
                        continue
                    try:
                        mtime = entry.stat().st_mtime
                    except Exception:
                        continue
                    log_files.append((mtime, tid, entry))
            except Exception:
                log_files = []
            log_files.sort(key=lambda item: item[0], reverse=True)
            for _mtime, tid, path in log_files[:capped]:
                meta = _parse_log_metadata(path)
                sessions[tid] = {
                    "task_id": tid,
                    "title": meta["title"] or f"Relay Task #{tid}",
                    "agent": meta["agent"] or "",
                    "model": meta["model"] or "",
                    "pid": None,
                    "status": meta["status"],
                    "started_at": meta["started_at"],
                    "ended_at": meta["ended_at"],
                    "elapsed_seconds": meta["elapsed_seconds"],
                    "exit_code": meta["exit_code"],
                    "timed_out": meta["timed_out"],
                    "log_path": str(path),
                    "rate_limited": meta["rate_limited"],
                    "retry_after_seconds": meta["retry_after_seconds"],
                    "last_line": meta["last_line"],
                    "bytes_written": meta["bytes_written"],
                }

        def _sort_key(item: dict[str, Any]) -> tuple[int, str, int]:
            is_running = 1 if item["status"] == "running" else 0
            ts = str(item.get("ended_at") or item.get("started_at") or "")
            return (is_running, ts, int(item["task_id"]))

        ordered = sorted(sessions.values(), key=_sort_key, reverse=True)
        return ordered[:capped]

    def read_session_log(self, task_id: int, tail_lines: int = 120) -> dict[str, Any]:
        """Safely read and redact the tail of `opencode-task-<task_id>.log` inside Relay's log dir."""
        try:
            tid = int(task_id)
        except Exception:
            return {"ok": False, "task_id": task_id, "error": "task_id tidak valid."}
        if isinstance(task_id, bool) or tid <= 0:
            return {"ok": False, "task_id": task_id, "error": "task_id harus bilangan bulat positif."}

        resolved = _safe_resolve_log_path(self.log_dir, tid)
        if resolved is None:
            return {"ok": False, "task_id": tid, "error": f"Log OpenCode untuk Task #{tid} tidak ditemukan."}

        capped_lines = max(1, min(MAX_LOG_TAIL_LINES, int(tail_lines or 120)))
        try:
            raw_tail, bytes_total, byte_truncated = _read_tail_bytes(resolved, MAX_LOG_READ_BYTES)
        except Exception as exc:
            return {"ok": False, "task_id": tid, "error": f"Gagal membaca log: {type(exc).__name__}: {exc}"}

        all_lines = [_strip_ansi(ln) for ln in raw_tail.splitlines()]
        line_truncated = len(all_lines) > capped_lines
        selected = all_lines[-capped_lines:]
        redacted_lines = [redact_log_text(ln) for ln in selected]
        redacted_text = "\n".join(redacted_lines)
        rl = parse_rate_limit(_extract_output_section(raw_tail))

        return {
            "ok": True,
            "task_id": tid,
            "log_path": str(resolved),
            "lines": redacted_lines,
            "text": redacted_text,
            "truncated": bool(byte_truncated or line_truncated),
            "bytes_total": int(bytes_total),
            "rate_limit": rl,
        }

    def stop_session(self, task_id: int) -> dict[str, Any]:
        """Kill a running OpenCode session process tree cleanly and mark history as stopped."""
        if isinstance(task_id, bool):
            return {
                "ok": False,
                "task_id": task_id,
                "stopped": False,
                "pid": None,
                "status": "invalid_task_id",
                "error": "task_id harus bilangan bulat positif.",
            }
        try:
            tid = int(task_id)
        except Exception:
            return {
                "ok": False,
                "task_id": task_id,
                "stopped": False,
                "pid": None,
                "status": "invalid_task_id",
                "error": "task_id tidak valid.",
            }
        if tid <= 0:
            return {
                "ok": False,
                "task_id": tid,
                "stopped": False,
                "pid": None,
                "status": "invalid_task_id",
                "error": "task_id harus bilangan bulat positif.",
            }
        with self._lock:
            info = self._procs.get(tid)
            if not info:
                return {
                    "ok": False,
                    "task_id": tid,
                    "stopped": False,
                    "pid": None,
                    "status": "not_running",
                    "error": f"Task #{tid} tidak sedang berjalan di OpenCode.",
                }
            self._stopped_tasks.add(tid)
            info["stopped_by_user"] = True
            proc: subprocess.Popen = info["proc"]
            pid = int(info["pid"])

        self._kill_tree(pid)
        try:
            proc.wait(timeout=4)
        except Exception:
            pass
        return {
            "ok": True,
            "task_id": tid,
            "stopped": True,
            "pid": pid,
            "status": "stopped",
            "error": "",
        }

    def is_running(self, task_id: int) -> bool:
        with self._lock:
            return int(task_id) in self._procs

    def start(
        self,
        task_id: int,
        *,
        prompt: str,
        workspace_path: str,
        agent: str,
        model: str = DEFAULT_MODEL,
        title: str = "",
        on_exit: Callable[[int, int | None, str, bool, float], None] | None = None,
    ) -> dict[str, Any]:
        exe = resolve_cli()
        if not exe:
            return {
                "ok": False,
                "error": "CLI `opencode` tidak ditemukan di PATH. Install OpenCode atau alihkan executor ke Gemini.",
            }
        ws = Path(workspace_path).expanduser().resolve()
        if not ws.is_dir():
            return {"ok": False, "error": f"Folder workspace OpenCode tidak ditemukan: {ws}"}
        clean_title = " ".join(str(title or "").split())[:100] or f"Relay Task #{task_id}"
        command = [
            exe,
            "run",
            "--agent",
            str(agent or DEFAULT_AGENT),
            "--model",
            str(model or DEFAULT_MODEL),
            "--dir",
            str(ws),
            "--title",
            clean_title,
            "--auto",
            str(prompt),
        ]
        with self._lock:
            if int(task_id) in self._procs:
                pid = self._procs[int(task_id)]["pid"]
                return {
                    "ok": False,
                    "error": f"Task #{task_id} masih dikerjakan OpenCode (pid {pid}). Tunggu selesai sebelum dispatch ulang.",
                    "already_running": True,
                }
            if len(self._procs) >= self.max_concurrent:
                return {
                    "ok": False,
                    "error": f"Batas proses OpenCode paralel ({self.max_concurrent}) tercapai. Tunggu task lain selesai.",
                }
            log_path: Path | None = None
            log_fh = None
            try:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                log_path = self.log_dir / f"opencode-task-{int(task_id)}.log"
                log_fh = log_path.open("ab", buffering=0)
                header = (
                    f"\n===== RELAY OPENCODE {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n"
                    f"task_id={task_id} agent={agent} model={model} workspace={ws}\n"
                    f"PROMPT:\n{prompt}\n===== OUTPUT =====\n"
                )
                log_fh.write(header.encode("utf-8", errors="replace"))
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                env = os.environ.copy()
                env.setdefault("NO_COLOR", "1")
                proc = subprocess.Popen(
                    command,
                    cwd=str(ws),
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=creationflags,
                )
            except Exception as exc:
                if log_fh is not None:
                    try:
                        log_fh.close()
                    except Exception:
                        pass
                if log_path is not None:
                    try:
                        log_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                return {"ok": False, "error": f"Gagal menjalankan OpenCode: {type(exc).__name__}: {exc}"}
            started_wall = time.strftime("%Y-%m-%d %H:%M:%S")
            started_mono = time.monotonic()
            self._procs[int(task_id)] = {
                "proc": proc,
                "pid": proc.pid,
                "title": clean_title,
                "agent": agent,
                "model": model,
                "workspace_path": str(ws),
                "log_path": str(log_path),
                "log_fh": log_fh,
                "started_at": started_wall,
                "started_monotonic": started_mono,
                "stopped_by_user": False,
                "on_exit": on_exit,
            }
        thread = threading.Thread(
            target=self._watch,
            args=(int(task_id),),
            name=f"opencode-task-{task_id}",
            daemon=True,
        )
        thread.start()
        return {
            "ok": True,
            "pid": proc.pid,
            "log_path": str(log_path),
            "workspace_path": str(ws),
            "started_at": started_wall,
        }

    def _watch(self, task_id: int) -> None:
        with self._lock:
            info = self._procs.get(task_id)
        if not info:
            return
        proc: subprocess.Popen = info["proc"]
        log_fh = info["log_fh"]
        timed_out = False
        try:
            proc.wait(timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_tree(proc.pid)
            try:
                proc.wait(timeout=20)
            except Exception:
                pass
        except Exception:
            pass
        exit_code = proc.poll()
        elapsed = round(time.monotonic() - info["started_monotonic"], 1)
        ended_wall = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            footer = (
                f"\n===== RELAY OPENCODE SELESAI exit={exit_code} timed_out={timed_out} "
                f"elapsed={elapsed}s =====\n"
            )
            log_fh.write(footer.encode("utf-8", errors="replace"))
        except Exception:
            pass
        try:
            log_fh.close()
        except Exception:
            pass

        log_path_obj = Path(str(info["log_path"]))
        bytes_written = 0
        last_line = ""
        rl = {"rate_limited": False, "retry_after_seconds": 0, "reason": ""}
        try:
            raw_tail, bytes_written, _tr = _read_tail_bytes(log_path_obj, 64 * 1024)
            out_part = _extract_output_section(raw_tail)
            rl = parse_rate_limit(out_part)
            for line in reversed(out_part.splitlines()):
                cleaned = _strip_ansi(line).strip()
                if cleaned and not cleaned.startswith("===== RELAY OPENCODE"):
                    last_line = redact_log_text(cleaned)[:200]
                    break
        except Exception:
            pass

        with self._lock:
            stopped_by_user = bool(info.get("stopped_by_user") or (task_id in self._stopped_tasks))
            self._stopped_tasks.discard(task_id)
            self._procs.pop(task_id, None)
            if stopped_by_user:
                status = "stopped"
            elif timed_out:
                status = "timeout"
            elif rl["rate_limited"]:
                status = "rate_limited"
            elif exit_code == 0:
                status = "completed"
            else:
                status = "failed"
            self._history.append({
                "task_id": task_id,
                "title": str(info.get("title") or f"Relay Task #{task_id}"),
                "agent": str(info.get("agent") or ""),
                "model": str(info.get("model") or ""),
                "pid": int(info["pid"]),
                "status": status,
                "started_at": str(info.get("started_at") or ""),
                "ended_at": ended_wall,
                "elapsed_seconds": elapsed,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "log_path": str(info["log_path"]),
                "rate_limited": bool(rl["rate_limited"]),
                "retry_after_seconds": int(rl["retry_after_seconds"]),
                "last_line": last_line,
                "bytes_written": int(bytes_written),
            })

        callback = info.get("on_exit")
        if callback is not None:
            try:
                callback(task_id, exit_code, str(info["log_path"]), timed_out, elapsed)
            except Exception:
                pass

    @staticmethod
    def _kill_tree(pid: int) -> None:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                    capture_output=True,
                    timeout=20,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except Exception:
                    os.kill(int(pid), signal.SIGKILL)
        except Exception:
            pass

    def stop_all(self) -> None:
        with self._lock:
            pids = [int(info["pid"]) for info in self._procs.values()]
        for pid in pids:
            self._kill_tree(pid)
