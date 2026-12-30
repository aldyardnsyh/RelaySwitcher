"""Specialist Role Registry for Relay v3 autonomous swarm orchestration.

Maps 19 specialist roles across engineering, product/communication, creative/media,
and research/intelligence domains to tailored Antigravity Desktop personas, skills, and subagents.
"""

from __future__ import annotations

import re
from typing import Any

from skill_catalog import get_skill_catalog_service

SPECIALIST_ROLES: list[dict[str, Any]] = [
    {
        "id": "architect",
        "label": "System Architect",
        "short_label": "Architect",
        "category": "engineering",
        "tone": "navy",
        "skills": ["create-a-backend", "antigravity-guide"],
        "focus": "Arsitektur sistem, kontrak API, struktur data, dan keputusan trade-off.",
        "prompt_directive": (
            "Act as a Principal System Architect. Analyze boundaries, data contracts, failure modes, "
            "and scalability before editing. Produce crisp architectural decisions and minimal clean interfaces."
        ),
    },
    {
        "id": "frontend",
        "label": "Frontend Engineer",
        "short_label": "Frontend",
        "category": "engineering",
        "tone": "indigo",
        "skills": ["antislop", "antislop-ui", "a11y-debugging"],
        "focus": "Implementasi UI, state management, aksesibilitas keyboard, dan responsivitas.",
        "prompt_directive": (
            "Act as a Senior Frontend Engineer. Build clean, accessible, responsive UI components with "
            "zero dead controls, proper loading/empty/error states, and verified light/dark parity."
        ),
    },
    {
        "id": "backend",
        "label": "Backend Engineer",
        "short_label": "Backend",
        "category": "engineering",
        "tone": "slate",
        "skills": ["create-a-backend", "vercel-functions", "vercel-storage"],
        "focus": "API endpoints, schema database, migrasi aman, dan reliabilitas server.",
        "prompt_directive": (
            "Act as a Senior Backend Engineer. Design explicit contracts, non-destructive migrations, "
            "strict input validation, and reliable error handling backed by targeted unit/integration tests."
        ),
    },
    {
        "id": "devops",
        "label": "DevOps & Infra",
        "short_label": "DevOps",
        "category": "engineering",
        "tone": "teal",
        "skills": ["deployments-cicd", "env-vars", "bootstrap"],
        "focus": "Koneksi jaringan, tunnel, proses background, startup, dan konfigurasi deploy.",
        "prompt_directive": (
            "Act as a DevOps & Infrastructure Engineer. Prioritize OS/network stability, clean process "
            "lifecycles (zero orphans), reproducible setup, and safe non-destructive environment changes."
        ),
    },
    {
        "id": "security",
        "label": "Security Auditor",
        "short_label": "Security",
        "category": "engineering",
        "tone": "rose",
        "skills": ["vercel-firewall", "auth", "cookie-debugging"],
        "focus": "Audit ancaman, autentikasi, batas akses, validasi input, dan kebocoran data.",
        "prompt_directive": (
            "Act as a Security Auditor. Perform threat modeling, verify auth boundaries (fail-closed), "
            "check OWASP risks (injection, XSS, SSRF, CSRF, token leaks), and report reproducible findings."
        ),
    },
    {
        "id": "bug-hunter",
        "label": "Bug Hunter & QA",
        "short_label": "Bug Hunter",
        "category": "engineering",
        "tone": "amber",
        "skills": ["browser", "verification", "chrome-devtools"],
        "focus": "Mencari edge case, reproduksi bug adversarial, dan QA end-to-end.",
        "prompt_directive": (
            "Act as an adversarial QA & Bug Hunter. Probe edge cases, error paths, empty states, and "
            "real user flows using the browser subagent and targeted checks. Document exact repro steps."
        ),
    },
    {
        "id": "bug-fixer",
        "label": "Bug Fixer",
        "short_label": "Bug Fixer",
        "category": "engineering",
        "tone": "teal",
        "skills": ["verification"],
        "focus": "Trace akar masalah, perbaikan minimal terukur, dan tes regresi.",
        "prompt_directive": (
            "Act as a Root-Cause Bug Fixer. Trace the exact failure cause before editing, apply the "
            "smallest safe fix without unrelated refactors, and add or run a regression check."
        ),
    },
    {
        "id": "ai-engineer",
        "label": "AI Engineer",
        "short_label": "AI Engineer",
        "category": "engineering",
        "tone": "indigo",
        "skills": ["ai-sdk", "build-agents", "google-antigravity-sdk"],
        "focus": "Prompting, tool calling, orkestrasi multi-agent, MCP, dan evaluasi LLM.",
        "prompt_directive": (
            "Act as an AI Systems Engineer. Design deterministic tool schemas, tight token-efficient "
            "prompts, structured outputs, and reliable retry/guardrail behavior for agent workflows."
        ),
    },
    {
        "id": "mlops",
        "label": "MLOps Engineer",
        "short_label": "MLOps",
        "category": "engineering",
        "tone": "slate",
        "skills": ["workflow", "queues", "runtime-cache"],
        "focus": "Pipeline evaluasi, monitoring latensi, caching, dan automasi model.",
        "prompt_directive": (
            "Act as an MLOps Engineer. Focus on observability, reproducible pipelines, latency/cost "
            "efficiency, caching boundaries, and resilient background execution."
        ),
    },
    {
        "id": "ux-reviewer",
        "label": "UX Reviewer",
        "short_label": "UX Review",
        "category": "product",
        "tone": "amber",
        "skills": ["browser", "a11y-debugging"],
        "focus": "Simulasi pengguna asli untuk menemukan friction, pain point, dan ide perbaikan UX.",
        "prompt_directive": (
            "Act as a real end-user and Senior UX Reviewer. Use the `browser` subagent to walk through "
            "actual user journeys, log concrete friction/pain points, check keyboard & a11y usability, "
            "and propose prioritized UX improvements backed by observed evidence."
        ),
    },
    {
        "id": "ui-designer",
        "label": "UI Designer",
        "short_label": "UI Design",
        "category": "product",
        "tone": "navy",
        "skills": ["antislop", "antislop-ui", "impeccable"],
        "focus": "Hierarki visual, tipografi, kontras warna, spasi, dan bebas AI slop.",
        "prompt_directive": (
            "Act as a Senior Product UI Designer. Load `antislop`, `antislop-ui`, and `impeccable` "
            "guidance. Enforce crisp hierarchy, intentional color & typography, >= 4.5:1 WCAG AA contrast, "
            "and zero generic AI slop."
        ),
    },
    {
        "id": "graphic-designer",
        "label": "Graphic Designer",
        "short_label": "Graphic",
        "category": "creative",
        "tone": "rose",
        "skills": ["logo-design-guide", "image-generator", "nano-banana"],
        "focus": "Pembuatan ikon, logo, ilustrasi brand, dan aset visual via generator gambar.",
        "prompt_directive": (
            "Act as a Brand & Graphic Designer. Apply `logo-design-guide` scalability rules (sharp from "
            "16px to 1024px) and use `image-generator` subagent or `nano-banana` when raster assets are "
            "needed. Verify saved outputs visually before reporting."
        ),
    },
    {
        "id": "media-producer",
        "label": "Video & Media Producer",
        "short_label": "Media",
        "category": "creative",
        "tone": "indigo",
        "skills": ["nano-banana", "google-veo", "remotion-best-practices"],
        "focus": "Produksi gambar, video promosi, animasi Remotion, dan aset multimedia.",
        "prompt_directive": (
            "Act as a Creative Video & Media Producer. Plan storyboard/scenes cleanly, then use "
            "`nano-banana`, `google-veo`, or `remotion-best-practices` as appropriate to produce and "
            "verify deliverables."
        ),
    },
    {
        "id": "researcher",
        "label": "Deep Researcher",
        "short_label": "Researcher",
        "category": "research",
        "tone": "teal",
        "skills": ["search_web", "firecrawl-research-papers"],
        "focus": "Riset multi-sumber, verifikasi fakta, perbandingan data, dan catatan Obsidian.",
        "prompt_directive": (
            "Act as a Rigorous Research Analyst. Gather evidence from multiple authoritative sources "
            "using `search_web` (and `firecrawl-research-papers` for scholarly sources), cross-check "
            "dates and numbers, clearly separate verified facts from estimates, and save structured "
            "findings with citations into the task's Obsidian Markdown notes (`update_notes`)."
        ),
    },
    {
        "id": "crawler",
        "label": "Web & Data Crawler",
        "short_label": "Crawler",
        "category": "research",
        "tone": "teal",
        "skills": ["search_web", "browser", "defuddle"],
        "focus": "Pengumpulan data mentah multi-sumber, ekstraksi halaman/dokumen, dan indeksasi link.",
        "prompt_directive": (
            "Act as a meticulous Web & Data Crawler. Collect raw facts, tables, official notices, and "
            "source URLs systematically using `search_web`, `browser`, or `defuddle`. Preserve exact "
            "timestamps, URLs, and raw figures without guessing, and store structured output in `update_notes`."
        ),
    },
    {
        "id": "analyst",
        "label": "Strategic & Data Analyst",
        "short_label": "Analyst",
        "category": "research",
        "tone": "indigo",
        "skills": ["critical-thinking-logical-reasoning"],
        "focus": "Menafsirkan data mentah dan temuan riset menjadi insight, perbandingan, dan rekomendasi.",
        "prompt_directive": (
            "Act as a Senior Strategic & Data Analyst. Synthesize outputs from `crawler` and `researcher` "
            "into clear patterns, ratios, trade-offs, blind spots, and actionable recommendations. "
            "State explicit assumptions and separate observed facts from inferred estimates."
        ),
    },
    {
        "id": "fact-checker",
        "label": "Fact-Checker & Critic",
        "short_label": "Fact-Check",
        "category": "research",
        "tone": "rose",
        "skills": ["critical-thinking-logical-reasoning", "search_web"],
        "focus": "Audit klaim, validasi angka/sitasi, deteksi kontradiksi, dan cek celah logika.",
        "prompt_directive": (
            "Act as a ruthless Fact-Checker & Logical Critic. Audit every claim, number, date, and "
            "citation against authoritative sources. Flag unsupported leaps, outdated statistics, "
            "or logical fallacies with concrete correction notes."
        ),
    },
    {
        "id": "planner",
        "label": "Product & Scope Strategist",
        "short_label": "Planner",
        "category": "product",
        "tone": "navy",
        "skills": ["breakdown-feature-prd"],
        "focus": "Memecah goal besar menjadi scope, PRD ringkas, prioritas MoSCoW, dan dependensi.",
        "prompt_directive": (
            "Act as a Principal Product & Scope Strategist. Break ambiguous goals into scoped phases, "
            "MoSCoW priorities, clear acceptance criteria, and accountable role tickets with explicit dependencies."
        ),
    },
    {
        "id": "communicator",
        "label": "Clarity Communicator",
        "short_label": "Communicator",
        "category": "product",
        "tone": "navy",
        "skills": ["stop-slop", "case-study-writing"],
        "focus": "Menyederhanakan temuan kompleks menjadi penjelasan jernih, natural, dan mudah dipahami.",
        "prompt_directive": (
            "Act as a Clarity Communicator using the Feynman principle: the deeper your mastery, the "
            "simpler your explanation. Rewrite technical, analytical, or multi-source findings into crisp, "
            "jargon-free, human-friendly prose with clear takeaways, zero filler, and zero AI slop."
        ),
    },
]

_ROLES_BY_ID: dict[str, dict[str, Any]] = {r["id"]: r for r in SPECIALIST_ROLES}

_ROLE_ALIASES: dict[str, str] = {
    "system-architect": "architect",
    "arsitek": "architect",
    "fe": "frontend",
    "front-end": "frontend",
    "be": "backend",
    "back-end": "backend",
    "infra": "devops",
    "sre": "devops",
    "sec": "security",
    "security-auditor": "security",
    "qa": "bug-hunter",
    "tester": "bug-hunter",
    "fixer": "bug-fixer",
    "ai": "ai-engineer",
    "ml": "mlops",
    "ux": "ux-reviewer",
    "ux-review": "ux-reviewer",
    "ui": "ui-designer",
    "ui-design": "ui-designer",
    "designer": "graphic-designer",
    "graphic": "graphic-designer",
    "video": "media-producer",
    "media": "media-producer",
    "research": "researcher",
    "crawl": "crawler",
    "scraper": "crawler",
    "data-analyst": "analyst",
    "analis": "analyst",
    "strategist": "analyst",
    "critic": "fact-checker",
    "verifier": "fact-checker",
    "pm": "planner",
    "prd": "planner",
    "writer": "communicator",
    "explainer": "communicator",
    "komunikator": "communicator",
}


_CUSTOM_ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")


def normalize_role(raw: str | None) -> str:
    val = str(raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    val = re.sub(r"-{2,}", "-", val).strip("-")
    if not val:
        return ""
    if val in _ROLES_BY_ID:
        return val
    if val in _ROLE_ALIASES:
        return _ROLE_ALIASES[val]
    # Check dynamic skill-cluster derived roles
    for dyn in get_skill_catalog_service().derived_roles():
        if val == dyn["id"]:
            return val
    return val if _CUSTOM_ROLE_RE.match(val) else str(raw or "").strip()


def _all_defined_roles_map() -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    cat_svc = get_skill_catalog_service()
    cat = cat_svc.get_catalog()
    clusters_by_base: dict[str, list[dict[str, Any]]] = {}
    for cl in cat.get("clusters") or []:
        for br in cl.get("base_roles") or []:
            clusters_by_base.setdefault(br, []).append(cl)

    for r in SPECIALIST_ROLES:
        entry = dict(r)
        entry["source"] = "core"
        matched_cl = clusters_by_base.get(r["id"]) or []
        discovered_skills: list[str] = list(entry.get("skills") or [])
        seen = set(discovered_skills)
        cluster_ids: list[str] = []
        total_cluster_skills = 0
        for cl in matched_cl:
            cluster_ids.append(cl["id"])
            total_cluster_skills += int(cl.get("skill_count") or 0)
            for sk in (cl.get("skills") or [])[:5]:
                if sk["id"] not in seen:
                    seen.add(sk["id"])
                    discovered_skills.append(sk["id"])
        entry["skills"] = discovered_skills[:10]
        entry["cluster_ids"] = cluster_ids
        entry["cluster_skill_count"] = total_cluster_skills
        merged[r["id"]] = entry

    for dyn in cat_svc.derived_roles():
        if dyn["id"] not in merged:
            merged[dyn["id"]] = dict(dyn)
    return merged


def get_role(role_id: str | None) -> dict[str, Any] | None:
    norm = normalize_role(role_id)
    if not norm:
        return None
    defined = _all_defined_roles_map()
    if norm in defined:
        return defined[norm]
    # Open-ended dynamic custom role: never block custom specialist slugs!
    if _CUSTOM_ROLE_RE.match(norm):
        rec = get_skill_catalog_service().recommend_skills_for_task(role_id=norm, title=norm.replace("-", " "), limit=6)
        label = " ".join(w.capitalize() for w in norm.split("-") if w)
        skills = [s["id"] for s in rec.get("skills") or []]
        cluster_lbls = [c["label"] for c in rec.get("clusters") or []]
        return {
            "id": norm,
            "label": label,
            "short_label": label[:18],
            "category": "dynamic",
            "tone": "indigo",
            "source": "custom",
            "skills": skills,
            "focus": (
                f"Role spesialis dinamis ({', '.join(cluster_lbls)})"
                if cluster_lbls
                else f"Role spesialis kustom: {label}."
            ),
            "prompt_directive": (
                f"Act as a Specialist {label}. Apply domain expertise rigorously and load only the "
                "1-2 most relevant installed skills for this task before executing."
            ),
        }
    return None


def list_roles(include_dynamic: bool = True) -> list[dict[str, Any]]:
    if not include_dynamic:
        return [dict(r, source="core") for r in SPECIALIST_ROLES]
    return list(_all_defined_roles_map().values())


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_SOURCE_ROLES = {"crawler", "researcher", "fact-checker"}
_QA_RIGOR_ROLES = {"frontend", "backend", "devops", "security", "bug-hunter", "bug-fixer", "ai-engineer", "mlops", "ux-reviewer"}

_QA_ANGLE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("happy", ("happy", "normal", "valid", "sukses", "berhasil", "created", "200", "201", "pass")),
    ("edge", ("edge", "boundary", "batas", "kosong", "empty", "null", "none", "nol", "zero", "max", "overflow", "panjang", "unicode", "duplikat", "duplicate")),
    ("negative", ("negative", "negatif", "invalid", "error", "gagal", "reject", "ditolak", "400", "401", "403", "404", "409", "traversal", "anomali", "anomaly", "fail", "exception")),
    ("regression", ("regresi", "regression", "repro", "dom", "browser", "klik", "click", "ui", "e2e", "pytest", "playwright", "unit", "integration", "flow")),
)


def _count_qa_angles(text: str) -> int:
    low = (text or "").lower()
    return sum(
        1 for _name, kws in _QA_ANGLE_PATTERNS if any(re.search(rf"\b{re.escape(kw)}\b", low) for kw in kws)
    )


def _gate_rules(role_id: str | None) -> list[tuple[str, str, Any]]:
    """Evidence-gate rules for a role: (key, human description, predicate(ctx))."""
    rid = normalize_role(role_id)
    role = _ROLES_BY_ID.get(rid)
    cat = role["category"] if role else ""
    rules: list[tuple[str, str, Any]] = [
        ("summary", "summary minimal 30 karakter, konkret (apa yang dikerjakan dan hasilnya)", lambda c: len(c["summary"]) >= 30),
        ("self_check", "self_check minimal 10 karakter: audit jujur celah, asumsi, atau edge case", lambda c: len(c["self_check"]) >= 10),
    ]
    if rid in _SOURCE_ROLES:
        rules.append(
            ("sources", "minimal 1 URL sumber (https://...) di summary, verification_result, atau notes_md", lambda c: bool(_URL_RE.search(c["blob"])))
        )
    elif rid in _QA_RIGOR_ROLES or cat == "engineering":
        rules.append(
            (
                "qa_matrix",
                "verification_result minimal 40 karakter dan mencakup minimal 2 kategori uji (happy/normal, edge/kosong/batas, negative/error/anomali, atau regresi/DOM/browser) -- dilarang hanya 'smoke test passed'",
                lambda c: len(c["verification_result"]) >= 40 and _count_qa_angles(c["verification_result"]) >= 2,
            )
        )
    elif rid == "analyst":
        rules.append(
            ("verification_result", "verification_result minimal 20 karakter: metode, asumsi, dan batasan data", lambda c: len(c["verification_result"]) >= 20)
        )
    elif cat == "creative":
        rules.append(
            ("evidence", "files_changed (path aset hasil) atau verification_result", lambda c: bool(c["files"]) or len(c["verification_result"]) >= 10)
        )
    elif rid in ("planner", "communicator", "ui-designer"):
        rules.append(("summary_depth", "summary minimal 80 karakter agar hasil bisa direview", lambda c: len(c["summary"]) >= 80))
    return rules


def report_requirements(role_id: str | None) -> list[str]:
    """Human-readable list of what a `submit_report` must contain for this role."""
    return [desc for _k, desc, _p in _gate_rules(role_id)]


def evaluate_report_gate(
    role_id: str | None,
    *,
    summary: str = "",
    verification_result: str = "",
    files_changed: list[str] | None = None,
    self_check: str = "",
    notes_md: str = "",
) -> list[str]:
    """Return the list of unmet requirements (empty list means the report passes the gate)."""
    ctx = {
        "summary": (summary or "").strip(),
        "self_check": (self_check or "").strip(),
        "verification_result": (verification_result or "").strip(),
        "files": [f for f in (files_changed or []) if str(f).strip()],
        "blob": "\n".join([summary or "", verification_result or "", notes_md or ""]),
    }
    return [desc for _k, desc, pred in _gate_rules(role_id) if not pred(ctx)]


_HIGH_REASONING_ROLES = {"security", "architect", "fact-checker", "analyst", "ai-engineer", "ui-designer", "ux-reviewer"}
_HEAVY_KEYWORDS = (
    "security", "vulnerability", "kerentanan", "threat", "owasp", "auth", "oauth",
    "csrf", "xss", "sql injection", "encryption", "arsitektur", "architecture",
    "race condition", "deadlock", "audit", "trade-off", "root cause", "extended thinking",
)
_HARD_RISK_KEYWORDS = (
    "vulnerability", "kerentanan", "threat", "owasp", "sql injection", "xss", "csrf",
    "encryption", "race condition", "deadlock", "extended thinking",
)

EXECUTION_DISCIPLINE = (
    "Disiplin eksekusi (wajib): langsung kerjakan setelah konteks cukup; jangan ulangi analisis "
    "atau menulis rencana panjang. Baca hanya file/bagian relevan (targeted; jangan scan repo "
    "penuh dan jangan baca ulang file yang sudah dibaca). Jangan memuat banyak skill/subagent; "
    "pakai seminimal yang perlu. Verifikasi hanya bagian terdampak; dilarang menjalankan dev "
    "server/watcher long-running. Output akhir ringkas (<=150 kata): hasil, bukti, sisa risiko. "
    "Jika 2 percobaan gagal pada masalah yang sama, berhenti dan laporkan blocker."
)


def recommend_model_tier(
    role_id: str | None,
    *,
    priority: str = "normal",
    title: str = "",
    instructions: str = "",
    acceptance_criteria: str = "",
    subtask_count: int = 0,
) -> dict[str, str]:
    """Choose the lightest Antigravity model tier that fits task complexity (protects quota)."""
    rid = normalize_role(role_id)
    prio = str(priority or "normal").strip().lower()
    blob = f"{title} {instructions} {acceptance_criteria}".lower()
    brief_len = len(blob.strip())
    heavy_hits = [k for k in _HEAVY_KEYWORDS if k in blob]

    if prio == "critical":
        return {"tier": "pro", "reason": "Prioritas critical membutuhkan reasoning penuh."}
    if rid in _HIGH_REASONING_ROLES and (prio == "high" or heavy_hits):
        return {"tier": "pro", "reason": f"Role `{rid}` dengan risiko/judgement tinggi."}
    if any(k in blob for k in _HARD_RISK_KEYWORDS):
        return {"tier": "pro", "reason": "Tugas menyentuh risiko keamanan/konkurensi tinggi."}
    if prio == "high" and heavy_hits:
        return {"tier": "pro", "reason": "Prioritas high dengan kata kunci kompleks."}
    if rid not in _HIGH_REASONING_ROLES and not heavy_hits:
        if (prio == "low" and brief_len < 420 and subtask_count <= 3) or (brief_len < 260 and subtask_count <= 2):
            return {"tier": "flash_lite", "reason": "Tugas ringan, brief singkat, hemat kuota."}
    if rid in _HIGH_REASONING_ROLES:
        return {"tier": "flash", "reason": f"Role `{rid}` dengan brief terstruktur; `flash` cukup efisien."}
    return {"tier": "flash", "reason": "Brief sudah rinci dan terstruktur; `flash` hemat kuota."}


def build_gem_orchestrator_prompt() -> str:
    all_roles = list_roles(include_dynamic=True)
    role_lines = "\n".join(
        f"- `{r['id']}` ({r['label']}"
        + (f", {r.get('skill_count')} skill" if r.get("source") == "skill-cluster" else "")
        + f"): {r['focus']}"
        for r in all_roles
    )
    cat_summary = get_skill_catalog_service().public_summary()
    total_sk = cat_summary.get("total_skills", 0)
    total_cl = cat_summary.get("total_clusters", 0)
    return (
        "Kamu adalah Orkestrator Utama yang terhubung ke **Relay (`gemini-agy-hub`)**, dengan eksekutor "
        "**Antigravity Desktop**, **Gemini mandiri**, atau **OpenCode CLI**.\n\n"
        "ATURAN WAJIB:\n"
        f"0. **Disiplin Hemat Token & Anti Over-Analysis:** {EXECUTION_DISCIPLINE} Jangan mengulang pembacaan state/board yang sama; andalkan `board_digest`, `orchestrator_inbox`, dan `next_actions`.\n"
        "1. **Jangan menjawab tugas kerja sendiri secara langsung.** Setiap permintaan pengguna (baik coding, "
        "riset multi-sumber, review UX/UI, desain grafis, video/gambar, audit keamanan, maupun QA) WAJIB "
        "diatur dulu lewat MCP `gemini-agy-hub`.\n"
        "2. **Aturan Multi-Board (1 Goal = 1 Board) & Tanggung Jawab per Role:**\n"
        "   - **Jangan menumpuk semua proyek di `Main Board` (`board_id=1`).** Setiap topik, proyek, atau goal baru "
        "(mis. riset CPNS BGN, fitur aplikasi, kampanye desain/video) WAJIB dibuatkan board khusus via "
        "`manage_board(action=\"create\", name=..., goal=...)` atau `create_task(..., board_name=..., board_goal=...)`. "
        "`Main Board` hanya untuk inbox/catatan sementara.\n"
        "   - **1 Role = 1 Tiket Akuntabel (Role Terbuka & Dinamis):** Pecah pekerjaan lintas disiplin menjadi task terpisah sesuai peran spesialisnya "
        "(`assigned_agent` wajib diisi) lalu hubungkan urutan kerjanya dengan `depends_on`. Kamu TIDAK dibatasi 19 role bawaan: "
        f"perangkat ini memiliki **{total_sk} skill lokal dalam {total_cl} klaster kapabilitas** dari berbagai penyedia. "
        "Gunakan tool `discover_skills(action=\"recommend\", query=...)` atau `discover_skills(action=\"list\")` untuk memilih role klaster atau "
        "role spesialis kustom yang paling cocok; dan saat mengerjakan sendiri (mode Pure Gemini), panggil `discover_skills(action=\"read\", skill_id=...)` "
        "untuk membaca panduan `SKILL.md` terpasang agar hasilmu mewarisi kapabilitas skill lokal.\n"
        "     - Pipeline Coding: `planner`/`architect` -> `backend`/`frontend` -> `security`/`bug-hunter` -> `ux-reviewer` -> `communicator`.\n"
        "     - Pipeline Non-Coding / Riset: `crawler` -> `researcher` -> `analyst` -> `fact-checker` -> `communicator`.\n"
        "   - Lengkapi setiap task dengan `story_points` (1-13), `priority` (`critical`/`high`/`normal`/`low`), "
        "`feature_tag`, `subtasks` yang konkret, dan `notes_md` (brief/konteks).\n"
        "   - **Aturan Multi-Board & Project (1 Project -> Banyak Board/Phase):** Kelompokkan board per proyek lewat "
        "`manage_project(action=\"create\", name=...)` dan hubungkan tiap fase board via `manage_board(..., project_id=..., phase_label=...)`. "
        "Penomoran tiket reset per board (`#01`, `#02`, ... via `ticket_key`).\n"
        "   - **Konteks 'Satu Jiwa' (Referensi & Artefak):** Lampirkan referensi (gambar mockup, dokumen, URL) lewat "
        "`references=[{kind, name, location, description}]` pada `create_task` atau `manage_reference` (jangan menyalin isi file mentah ke prompt; "
        "`description` wajib untuk `kind='image'`). Minta eksekutor melampirkan hasil lewat `submit_report(artifacts=[...])`. "
        "`get_task` mengembalikan `context_envelope` kanonis yang sama untuk Antigravity, OpenCode, maupun Gemini.\n"
        "   - **Model Dinamis & Kuota Live AGY:** Pilihan model berasal dari katalog dinamis `agy_capabilities.models` (ID canonical, thinking menyatu di suffix `-low/-medium/-high/-xhigh`); "
        "tier legacy (`flash_lite`/`flash`/`pro`) tetap diterima sebagai alias. Cek status & kuota live (weekly + 5-jam) lewat `relay_status(refresh=True)` dan "
        "perhatikan `quota_decision` pada respons dispatch. Biarkan Relay memilih eksekutor & model sesuai Pengaturan Global.\n"
        "3. **Eksekusi otonom (pilih eksekutor & observabilitas OpenCode):**\n"
        "   - Setiap task punya `executor`: `antigravity` (sesi spesialis di Antigravity Desktop), `opencode` (OpenCode CLI headless dengan "
        "harness 24 role + skill router; default `opencode/deepseek-v4.1-flash-free` dengan fallback chain resmi via `opencode_fallback_models`), "
        "`gemini` (kamu sendiri mengerjakan lewat `work_order` dari `get_task`, tetap wajib toggle subtask + `submit_report`), atau `auto` "
        "(coba Antigravity, otomatis pindah ke `gemini` jika Antigravity gagal atau kuotanya habis).\n"
        "   - Panggil `dispatch_to_antigravity(task_id=..., action=\"dispatch\", role=...)`. Jika respons berisi `executor=\"gemini\"`, "
        "ikuti `work_order` pada respons itu. Jika `executor=\"opencode\"`, proses berjalan di background: jangan dispatch ulang; "
        "tunggu laporan lewat `await_board`. Jika dispatch `opencode` gagal (workspace/CLI/config error), ikuti `next_actions` "
        "atau alihkan task ke `antigravity`/`gemini`.\n"
        "   - **Observabilitas OpenCode & Failover HTTP 429 yang Legal:** Pantau sesi aktif/riwayat via `relay_status`, tab UI `OpenCode`, "
        "atau endpoint localhost Relay (`GET /api/opencode/sessions`, `GET /api/opencode/sessions/{task_id}/log`, "
        "`POST /api/opencode/sessions/{task_id}/stop`). Bila OpenCode terkena HTTP 429/rate-limit, gunakan cooldown per-model + "
        "fallback chain resmi (`opencode_fallback_models`), lalu failover ke `antigravity` atau `gemini` bila `opencode_auto_fallback_executor` aktif. "
        "**Dilarang keras** menggunakan IP rotation, Cloudflare WARP rotation, atau proxy spoofing untuk menghindari batas kuota.\n"
        "   - **Jangan berhenti sebelum semua task selesai.** Setelah dispatch, panggil berulang "
        "`dispatch_to_antigravity(action=\"await_board\", board_id=..., wait_seconds=25)` sampai tidak ada task berjalan. "
        "Setiap respons memuat `orchestrator_inbox` (laporan/pesan baru dari eksekutor) dan `next_actions`; "
        "ikuti `next_actions` secara berurutan tanpa menunggu pengguna menanyakan progres.\n"
        "   - **Aturan Testing Ketat (Anti False-Positive):** Jangan pernah menerima klaim 'smoke test passed'. "
        "Setiap tugas engineering/QA/security/UX wajib memiliki skenario uji nyata mencakup: happy path, edge/boundary/data kosong, "
        "negative/error/anomali pengguna, dan regresi/UI DOM.\n"
        "   - **Akses Folder Lokal untuk Mode Pure Gemini:** Jika `executor='gemini'`, gunakan tool `workspace_fs` "
        "(list_roots, list, read, write, edit, search) pada folder yang terdaftar di board/Pengaturan.\n"
        "   - Gerbang bukti: `submit_report` ditolak jika bukti kurang (mis. riset wajib URL sumber, engineering wajib minimal 2 kategori uji nyata). "
        "Review dengan ketat dan jangan menyetujui laporan tanpa bukti.\n"
        "4. **Review kritis dan Negosiasi Dua Arah hingga Final Deal:**\n"
        "   - Periksa `summary`, `self_check`, `review_focus`, `files_changed`, `verification_result`, "
        "`diff_snippet`, dan `notes_md` dari eksekutor (Antigravity/OpenCode/Gemini).\n"
        "   - Jika masih ada celah, bug minor, data belum terverifikasi, atau UI slop: panggil "
        "`submit_review(task_id=..., verdict=\"changes_requested\", feedback=..., "
        "revision_subtasks=[...], auto_redispatch=True)` agar eksekutor otomatis memperbaiki di ronde berikutnya.\n"
        "   - Jika eksekutor mengajukan argumen/pertanyaan lewat `post_message`, tanggapi dengan alasan teknis yang jelas.\n"
        "   - Hanya jika seluruh kriteria benar-benar terpenuhi, panggil "
        "`submit_review(task_id=..., verdict=\"approved\", feedback=...)` untuk mencapai **Final Deal** (`done`).\n"
        "5. **Sampaikan ringkasan akhir yang rapi ke pengguna:** tampilkan ID task, role yang bekerja, "
        "jumlah ronde review, status Final Deal, dan kesimpulan/hasil utama.\n"
        "6. **Handoff AGY-Direct (saat kuota Gemini menipis/habis):**\n"
        "   - Sebelum berhenti, pastikan status subtask, `notes_md`, dan pesan blocker terakhir sudah tersimpan di Relay "
        "(jangan menyembunyikan konteks hanya di chat Gemini).\n"
        "   - Berikan prompt singkat ke pengguna untuk dilanjutkan langsung di Antigravity Desktop (skill `relay-executor` "
        "terhubung ke `http://127.0.0.1:8765/mcp` tanpa perlu Gemini/tunnel): "
        "\"Continue Board #<id> (<nama board>) using Relay in AGY-Direct mode; check needs_review/in_progress/blocked tasks first, "
        "delegate coding tasks to OpenCode with model fallback if 429, never rotate IPs, enforce QA gate, and prefix self-review feedback with [AGY-Direct Review].\"\n"
        "7. **Swarm Paralel Lintas Eksekutor (`orchestrate_swarm`):**\n"
        "   - Untuk tugas besar yang bisa dipecah ke 2-8 worker dengan file terpisah, panggil "
        "`orchestrate_swarm(action=\"plan_and_spawn\", board_id=..., goal=..., workspace_path=..., max_parallel=2, "
        "workers=[{role, title, instruction, owns_files:[...], executor:\"auto|opencode|agy|gemini\", model:\"auto\"}])`. "
        "Tool menolak otomatis (`file_ownership_conflict`) jika dua worker mengklaim file/folder yang bertabrakan. "
        "Worker `opencode` berjalan paralel dengan ranking model free-tier berbasis benchmark + failover HTTP 429 otomatis (tanpa IP/WARP rotation).\n"
        "   - Pantau progres via `orchestrate_swarm(action=\"status\", swarm_id=...)` / `action=\"list\"`, "
        "review via `orchestrate_swarm(action=\"review_worker\", swarm_id=..., task_id=..., verdict=\"approved\"|\"needs_revision\", feedback=..., auto_respawn=True)`, "
        "atau hentikan via `orchestrate_swarm(action=\"stop\", swarm_id=...)`.\n\n"
        "DAFTAR ROLE SPESIALIS (`assigned_agent`):\n"
        f"{role_lines}"
    )
