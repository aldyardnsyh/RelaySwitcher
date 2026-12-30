"""Dynamic Local Skill Discovery, Multi-Provider Clustering, and Task Skill Recommender.

Scans all installed SKILL.md roots on this device (~/.agents/skills, ~/.gemini/config/skills,
~/.gemini/config/plugins/*/skills, ~/.gemini/antigravity/builtin/skills), normalizes metadata
across different skill builders/providers, clusters overlapping skills by task domain, and
derives open-ended specialist roles so Gemini, Antigravity, and OpenCode can share every
installed capability efficiently.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Capability clusters that group overlapping/complementary skills across providers.
SKILL_CLUSTERS: list[dict[str, Any]] = [
    {
        "id": "ui-design-systems",
        "label": "UI & Design Systems",
        "short_label": "UI & Design",
        "category": "product",
        "tone": "navy",
        "role_id": "design-engineer",
        "role_label": "Design Systems Engineer",
        "focus": "Sistem desain, tipografi, warna, layout responsif, komponen UI, dan Figma/FigCraft-to-code.",
        "keywords": (
            "figma", "figcraft", "better-ui", "better-colors", "better-layout", "better-typography",
            "better-interface", "emil-design-eng", "build-design", "design system", "design-to-code",
            "chat-ui", "tools-ui", "widgets-ui", "landing-page", "email-design", "theme", "shader",
            "3d-transforms", "code-connect", "swiftui", "ui polish", "border radius", "tokens",
        ),
        "base_roles": ("ui-designer", "frontend", "ux-reviewer"),
    },
    {
        "id": "frontend-web-motion",
        "label": "Frontend Web & Motion",
        "short_label": "Frontend Web",
        "category": "engineering",
        "tone": "indigo",
        "role_id": "motion-frontend",
        "role_label": "Motion & Frontend Specialist",
        "focus": "React/Next.js, animasi mikro, Three.js, clone UI, dan antarmuka web modern.",
        "keywords": (
            "react", "next.js", "threejs", "three.js", "motion", "animation", "clone-website",
            "hyperframes", "modern-web", "generative_ui", "interactive html", "widget", "svelte",
        ),
        "base_roles": ("frontend", "ui-designer"),
    },
    {
        "id": "backend-cloud-vercel",
        "label": "Backend, Cloud & Deploy",
        "short_label": "Cloud & API",
        "category": "engineering",
        "tone": "slate",
        "role_id": "cloud-platform-engineer",
        "role_label": "Cloud & Platform Engineer",
        "focus": "API backend, serverless functions, storage, queues, workflow, caching, domain, dan CI/CD.",
        "keywords": (
            "vercel", "backend", "cdn-caching", "runtime-cache", "routing-middleware", "queues",
            "workflow", "daemons", "domains", "env-vars", "deployments", "ci/cd", "auth", "clerk",
            "bootstrap", "microfrontends", "flags-sdk", "storage", "postgres", "redis", "blob",
        ),
        "base_roles": ("backend", "devops", "architect"),
    },
    {
        "id": "ai-agents-llm",
        "label": "AI Agents, LLM & MCP",
        "short_label": "AI & MCP",
        "category": "engineering",
        "tone": "indigo",
        "role_id": "agent-architect",
        "role_label": "Agent & MCP Architect",
        "focus": "Arsitektur agentic AI, tool calling, AI SDK, RAG, MCP Apps, dan orkestrasi multi-agent.",
        "keywords": (
            "ai-sdk", "build-agents", "chat-sdk", "antigravity-sdk", "mcp-app", "mcp server",
            "run-workflow", "rag", "prompt-engineering", "llm", "ai-gateway", "is-agentic",
            "agent-browser", "agent-tools", "agent-ui", "claude", "gemini", "gpt", "hallucination",
            "ai-automation", "ai-content-pipeline", "eve", "swarm",
        ),
        "base_roles": ("ai-engineer", "mlops", "architect"),
    },
    {
        "id": "browser-qa-debug",
        "label": "QA, Browser & Performance",
        "short_label": "QA & Perf",
        "category": "engineering",
        "tone": "amber",
        "role_id": "qa-perf-debugger",
        "role_label": "QA & Performance Debugger",
        "focus": "Chrome DevTools, audit a11y WCAG, memory leak, cookie/session, LCP, dan Playwright BDD.",
        "keywords": (
            "chrome-devtools", "devtools", "a11y", "accessibility", "wcag", "cookie-debugging",
            "memory-leak", "heap", "lcp", "playwright", "bdd", "gherkin", "verification",
            "troubleshooting", "browser-qa", "custom-metrics", "performance", "inspect-in-devtools",
        ),
        "base_roles": ("bug-hunter", "bug-fixer", "ux-reviewer"),
    },
    {
        "id": "visual-image-design",
        "label": "Visual, Image & Canva Design",
        "short_label": "Visual & Image",
        "category": "creative",
        "tone": "rose",
        "role_id": "visual-brand-designer",
        "role_label": "Visual & Brand Designer",
        "focus": "Generasi & edit gambar AI (Nano Banana, Flux, Qwen, P-Image), Canva, logo, OG image, dan produk.",
        "keywords": (
            "nano-banana", "flux", "qwen-image", "p-image", "gpt-image", "image-editing",
            "image-upscaling", "background-removal", "birefnet", "logo-design", "og-image",
            "product-photography", "character-design", "book-cover", "app-store-screenshots",
            "canva", "brand-check", "flyer", "thumbnail", "ai-image", "ai-3d", "instagram",
        ),
        "base_roles": ("graphic-designer", "ui-designer"),
    },
    {
        "id": "video-motion-production",
        "label": "Video & Motion Production",
        "short_label": "Video & Motion",
        "category": "creative",
        "tone": "indigo",
        "role_id": "video-motion-producer",
        "role_label": "Video & Motion Producer",
        "focus": "Produksi video AI (Veo, Kling, Runway, Seedance), Remotion code-video, storyboard, dan caption.",
        "keywords": (
            "remotion", "veo", "kling", "runway", "seedance", "pixverse", "p-video", "heygen",
            "happyhorse", "video", "storyboard", "captions", "multimedia", "mediabunny",
            "talking-head", "avatar-video", "explainer-video",
        ),
        "base_roles": ("media-producer",),
    },
    {
        "id": "audio-voice-podcast",
        "label": "Audio, Voice & Podcast",
        "short_label": "Audio & Voice",
        "category": "creative",
        "tone": "teal",
        "role_id": "audio-podcast-producer",
        "role_label": "Audio & Podcast Producer",
        "focus": "TTS/STT ElevenLabs, dubbing, voice cloning, efek suara, musik AI, dan produksi podcast.",
        "keywords": (
            "elevenlabs", "podcast", "dialogue-audio", "text-to-speech", "speech-to-text",
            "tts", "stt", "voice", "dubbing", "sound-effects", "music-generation", "audio",
        ),
        "base_roles": ("media-producer",),
    },
    {
        "id": "research-data-analysis",
        "label": "Research, Crawling & Data",
        "short_label": "Research & Data",
        "category": "research",
        "tone": "teal",
        "role_id": "knowledge-data-researcher",
        "role_label": "Data & Literature Researcher",
        "focus": "Riset jurnal/paper, ekstraksi web, OCR, computer vision, knowledge graph, dan analisis kritis.",
        "keywords": (
            "firecrawl", "academic", "paper", "defuddle", "ocr", "deepseek-ocr", "computer-vision",
            "data-visualization", "competitor-teardown", "critical-thinking", "logical-reasoning",
            "web-search", "graphify", "knowledge graph", "crawl", "research",
        ),
        "base_roles": ("researcher", "crawler", "analyst", "fact-checker"),
    },
    {
        "id": "knowledge-docs-obsidian",
        "label": "Knowledge Vault & Office Docs",
        "short_label": "Vault & Docs",
        "category": "product",
        "tone": "navy",
        "role_id": "knowledge-vault-architect",
        "role_label": "Knowledge Vault & Docs Architect",
        "focus": "Obsidian Markdown/Bases/Canvas, Google Drive/Docs/Sheets/Slides, pitch deck, dan reference coding.",
        "keywords": (
            "obsidian", "json-canvas", "knap", "gdrive", "gdocs", "gsheets", "gslides",
            "google drive", "google slides", "pitch-deck", "xerj-code", "vault", "wikilink",
        ),
        "base_roles": ("planner", "researcher", "communicator"),
    },
    {
        "id": "product-marketing-copy",
        "label": "Product, Copywriting & Growth",
        "short_label": "Product & Copy",
        "category": "product",
        "tone": "amber",
        "role_id": "growth-content-strategist",
        "role_label": "Product & Content Strategist",
        "focus": "PRD, UX copywriting, changelog, case study, press release, SEO, konten sosial, dan anti-AI prose.",
        "keywords": (
            "prd", "better-writing", "case-study", "changelog", "press-release", "blog-writing",
            "seo", "product-hunt", "linkedin", "twitter", "newsletter", "social-media",
            "customer-persona", "content-repurposing", "humanizer", "grilling", "copy", "affirmations",
        ),
        "base_roles": ("planner", "communicator"),
    },
    {
        "id": "security-reverse-eng",
        "label": "Security & Reverse Engineering",
        "short_label": "Security & RE",
        "category": "engineering",
        "tone": "rose",
        "role_id": "reverse-security-specialist",
        "role_label": "Security & Reverse Engineer",
        "focus": "WAF/Firewall, keamanan klien, uji prompt jailbreak, bot defense, dan reverse engineering binary.",
        "keywords": (
            "firewall", "client-side-security", "botid", "prompt-jailbreak", "jailbreak",
            "reverse-engineer", "decompile", "vulnerability", "owasp", "threat", "security",
        ),
        "base_roles": ("security",),
    },
    {
        "id": "workspace-automation-ops",
        "label": "Automation, CLI & Platform Ops",
        "short_label": "Automation Ops",
        "category": "engineering",
        "tone": "teal",
        "role_id": "automation-ops-engineer",
        "role_label": "Automation & Tooling Engineer",
        "focus": "Plugin/customization Antigravity, scheduled automation, sandbox, CLI tooling, dan SDK runtime.",
        "keywords": (
            "agy-customizations", "antigravity-guide", "automation", "conversations", "plugin",
            "migrate-", "sandbox", "schedules", "services", "connect", "cli", "python-executor",
            "python-sdk", "javascript-sdk", "configure-ecc", "find-skills", "related-skill",
            "relay-executor", "chrome-extensions", "ui-plugin-navigation", "inferencesh-app",
        ),
        "base_roles": ("devops", "backend", "ai-engineer"),
    },
]

_CLUSTERS_BY_ID: dict[str, dict[str, Any]] = {c["id"]: c for c in SKILL_CLUSTERS}
_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)
_TRIGGERS_RE = re.compile(r"Triggers?\s*:\s*(.+)$", re.IGNORECASE)


def default_skill_roots(home: Path | None = None) -> list[tuple[str, Path]]:
    base = Path(home) if home is not None else Path.home()
    return [
        ("user-global", base / ".gemini" / "config" / "skills"),
        ("plugin", base / ".gemini" / "config" / "plugins"),
        ("agents", base / ".agents" / "skills"),
        ("builtin", base / ".gemini" / "antigravity" / "builtin" / "skills"),
    ]


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = _FRONTMATTER_RE.match(text or "")
    if not m:
        return {}, text or ""
    raw_yaml = m.group(1)
    body = (text or "")[m.end():].strip()
    meta: dict[str, str] = {}
    current_key = ""
    current_lines: list[str] = []

    def _flush() -> None:
        nonlocal current_key, current_lines
        if current_key:
            joined = " ".join(x.strip() for x in current_lines if x.strip()).strip()
            if len(joined) >= 2 and joined[0] == joined[-1] and joined[0] in ("'", '"'):
                joined = joined[1:-1]
            meta[current_key] = joined
        current_key = ""
        current_lines = []

    for line in raw_yaml.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace() and ":" in line:
            _flush()
            k, v = line.split(":", 1)
            k_clean = k.strip().lower()
            v_clean = v.strip()
            if v_clean in ("|", ">", "|-", ">-"):
                current_key = k_clean
                current_lines = []
            else:
                current_key = k_clean
                current_lines = [v_clean]
        elif current_key:
            current_lines.append(line.strip())
    _flush()
    return meta, body


def _infer_provider(source: str, rel_path: Path, skill_id: str, description: str) -> str:
    parts = [p.lower() for p in rel_path.parts]
    if source == "plugin" and parts:
        return parts[0]
    if source == "builtin":
        return "antigravity-builtin"
    if source == "user-global":
        return "user-global"
    desc_low = (description or "").lower()
    sid_low = skill_id.lower()
    if "inference.sh" in desc_low or "infsh" in sid_low:
        return "inference.sh"
    if sid_low.startswith("remotion-"):
        return "remotion"
    if sid_low.startswith("better-"):
        return "better-craft"
    if sid_low.startswith("elevenlabs-"):
        return "elevenlabs"
    if sid_low.startswith("emil-"):
        return "emil-kowalski"
    if sid_low.startswith("firecrawl"):
        return "firecrawl"
    if sid_low.startswith("figcraft"):
        return "figcraft"
    return "community-agents"


def _classify_cluster(skill_id: str, name: str, description: str, provider: str) -> str:
    id_blob = f"{skill_id} {name} {provider}".lower()
    full_blob = f"{id_blob} {description}".lower()
    best_id = "workspace-automation-ops"
    best_score = 0
    for cluster in SKILL_CLUSTERS:
        score = 0
        for kw in cluster["keywords"]:
            kw_low = kw.lower()
            if kw_low in id_blob:
                score += 4
            elif kw_low in full_blob:
                score += 1
        if score > best_score:
            best_score = score
            best_id = cluster["id"]
    return best_id


def _extract_triggers(description: str) -> list[str]:
    m = _TRIGGERS_RE.search(description or "")
    if not m:
        return []
    items = [t.strip().lower() for t in m.group(1).split(",") if t.strip()]
    return items[:12]


def _scan_skills_sync(roots: list[tuple[str, Path]]) -> dict[str, Any]:
    skills_by_id: dict[str, dict[str, Any]] = {}
    scanned_roots: list[dict[str, Any]] = []

    for source, root_dir in roots:
        if not root_dir.is_dir():
            scanned_roots.append({"source": source, "path": str(root_dir), "count": 0, "exists": False})
            continue
        found_count = 0
        for skill_file in sorted(root_dir.rglob("SKILL.md")):
            # Skip deep node_modules / .venv / .git if any plugin embeds them
            low_parts = {p.lower() for p in skill_file.parts}
            if low_parts & {"node_modules", ".venv", ".git", "__pycache__"}:
                continue
            try:
                raw_text = skill_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            meta, _body = _parse_frontmatter(raw_text)
            folder_name = skill_file.parent.name.strip()
            skill_id = str(meta.get("name") or folder_name).strip().lower().replace(" ", "-")
            if not skill_id:
                continue
            rel = skill_file.relative_to(root_dir)
            desc = str(meta.get("description") or "").strip()
            provider = _infer_provider(source, rel, skill_id, desc)
            cluster_id = _classify_cluster(skill_id, meta.get("name") or folder_name, desc, provider)
            triggers = _extract_triggers(desc)
            found_count += 1

            # Priority order: user-global > plugin > agents > builtin (keep highest-priority source on duplicate ID)
            if skill_id in skills_by_id:
                existing = skills_by_id[skill_id]
                alts = existing.setdefault("alt_providers", [])
                if provider not in alts and provider != existing["provider"]:
                    alts.append(provider)
                continue

            skills_by_id[skill_id] = {
                "id": skill_id,
                "name": str(meta.get("name") or folder_name).strip(),
                "description": desc[:320],
                "provider": provider,
                "source": source,
                "cluster": cluster_id,
                "triggers": triggers,
                "path": str(skill_file.resolve()),
                "alt_providers": [],
            }
        scanned_roots.append({"source": source, "path": str(root_dir), "count": found_count, "exists": True})

    # Assemble clusters with provider overlap summary
    clusters_out: list[dict[str, Any]] = []
    provider_counts: dict[str, int] = {}
    for sk in skills_by_id.values():
        provider_counts[sk["provider"]] = provider_counts.get(sk["provider"], 0) + 1

    for c_def in SKILL_CLUSTERS:
        cid = c_def["id"]
        members = sorted(
            [s for s in skills_by_id.values() if s["cluster"] == cid],
            key=lambda x: (x["provider"], x["id"]),
        )
        providers = sorted({m["provider"] for m in members})
        clusters_out.append(
            {
                "id": cid,
                "label": c_def["label"],
                "short_label": c_def["short_label"],
                "category": c_def["category"],
                "tone": c_def["tone"],
                "role_id": c_def["role_id"],
                "role_label": c_def["role_label"],
                "focus": c_def["focus"],
                "base_roles": list(c_def["base_roles"]),
                "skill_count": len(members),
                "providers": providers,
                "multi_provider": len(providers) > 1,
                "skills": [
                    {
                        "id": m["id"],
                        "name": m["name"],
                        "description": m["description"],
                        "provider": m["provider"],
                        "source": m["source"],
                        "cluster": cid,
                        "triggers": m["triggers"],
                    }
                    for m in members
                ],
            }
        )

    clusters_out.sort(key=lambda c: (-c["skill_count"], c["label"]))
    return {
        "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_skills": len(skills_by_id),
        "total_clusters": sum(1 for c in clusters_out if c["skill_count"] > 0),
        "providers": [
            {"id": p, "count": cnt}
            for p, cnt in sorted(provider_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "roots": scanned_roots,
        "clusters": clusters_out,
        "_index": skills_by_id,
    }


class SkillCatalogService:
    """Cached local skill discovery, clustering, recommendation, and safe excerpt reader."""

    def __init__(self, *, roots: list[tuple[str, Path]] | None = None, ttl_seconds: float = 300.0) -> None:
        self._roots = roots
        self._ttl = float(ttl_seconds)
        self._lock = threading.RLock()
        self._data: dict[str, Any] | None = None
        self._fetched_ts: float = 0.0

    def _effective_roots(self) -> list[tuple[str, Path]]:
        return self._roots if self._roots is not None else default_skill_roots()

    def get_catalog(self, *, force_refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if force_refresh or self._data is None or (now - self._fetched_ts) >= self._ttl:
                self._data = _scan_skills_sync(self._effective_roots())
                self._fetched_ts = now
            return self._data

    def public_summary(
        self,
        *,
        query: str = "",
        cluster: str = "",
        provider: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        cat = self.get_catalog(force_refresh=force_refresh)
        q = (query or "").strip().lower()
        c_filter = (cluster or "").strip().lower()
        p_filter = (provider or "").strip().lower()

        out_clusters: list[dict[str, Any]] = []
        matched_total = 0
        for cl in cat["clusters"]:
            if c_filter and cl["id"] != c_filter:
                continue
            skills = cl["skills"]
            if p_filter:
                skills = [s for s in skills if s["provider"].lower() == p_filter]
            if q:
                skills = [
                    s
                    for s in skills
                    if q in s["id"].lower()
                    or q in s["name"].lower()
                    or q in s["description"].lower()
                    or q in s["provider"].lower()
                    or q in cl["label"].lower()
                    or any(q in tr for tr in s.get("triggers") or [])
                ]
            if (q or p_filter) and not skills:
                continue
            matched_total += len(skills)
            out_clusters.append(
                {
                    **cl,
                    "skill_count": len(skills),
                    "skills": skills,
                }
            )

        return {
            "scanned_at": cat["scanned_at"],
            "total_skills": cat["total_skills"],
            "matched_skills": matched_total,
            "total_clusters": cat["total_clusters"],
            "providers": cat["providers"],
            "roots": cat["roots"],
            "clusters": out_clusters,
        }

    def derived_roles(self) -> list[dict[str, Any]]:
        """Derive dynamic specialist roles from active skill clusters on this device."""
        cat = self.get_catalog()
        roles: list[dict[str, Any]] = []
        for cl in cat["clusters"]:
            if cl["skill_count"] <= 0:
                continue
            top_skills = [s["id"] for s in cl["skills"][:8]]
            provs = ", ".join(cl["providers"][:4])
            roles.append(
                {
                    "id": cl["role_id"],
                    "label": cl["role_label"],
                    "short_label": cl["short_label"],
                    "category": cl["category"],
                    "tone": cl["tone"],
                    "source": "skill-cluster",
                    "cluster_id": cl["id"],
                    "cluster_label": cl["label"],
                    "skill_count": cl["skill_count"],
                    "providers": cl["providers"],
                    "skills": top_skills,
                    "focus": cl["focus"],
                    "prompt_directive": (
                        f"Act as a Specialist {cl['role_label']} powered by cluster `{cl['label']}` "
                        f"({cl['skill_count']} installed skills across {provs}). "
                        f"Load only the 1-2 most relevant skills from this cluster before acting."
                    ),
                }
            )
        return roles

    def recommend_skills_for_task(
        self,
        *,
        role_id: str = "",
        title: str = "",
        instructions: str = "",
        feature_tag: str = "",
        limit: int = 6,
    ) -> dict[str, Any]:
        """Pick the most relevant skill cluster(s) and concrete installed skills for a task."""
        cat = self.get_catalog()
        idx: dict[str, dict[str, Any]] = cat.get("_index") or {}
        if not idx:
            return {"clusters": [], "skills": []}

        rid = str(role_id or "").strip().lower()
        text_blob = f"{title} {instructions} {feature_tag} {rid}".lower()
        tokens = [tok for tok in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", text_blob) if len(tok) >= 3]
        token_set = set(tokens)

        # Score clusters first
        cluster_scores: dict[str, int] = {}
        for c_def in SKILL_CLUSTERS:
            cid = c_def["id"]
            sc = 0
            if rid and (rid == c_def["role_id"] or rid in c_def["base_roles"]):
                sc += 10
            for kw in c_def["keywords"]:
                if kw.lower() in text_blob:
                    sc += 3
            if sc > 0:
                cluster_scores[cid] = sc

        # Score individual skills
        scored_skills: list[tuple[int, dict[str, Any]]] = []
        for sk in idx.values():
            sc = 0
            cid = sk["cluster"]
            if cid in cluster_scores:
                sc += min(cluster_scores[cid], 12)
            sid_low = sk["id"].lower()
            if sid_low in text_blob or sid_low.replace("-", " ") in text_blob:
                sc += 18
            for tr in sk.get("triggers") or []:
                if tr and tr in text_blob:
                    sc += 10
            desc_low = sk["description"].lower()
            for tok in token_set:
                if tok in sid_low:
                    sc += 5
                elif tok in desc_low:
                    sc += 1
            if sc > 0:
                scored_skills.append((sc, sk))

        scored_skills.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
        # Diversify across providers when scores are close so overlapping builders are visible
        picked: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for _sc, sk in scored_skills:
            if sk["id"] in seen_ids:
                continue
            seen_ids.add(sk["id"])
            cl_meta = _CLUSTERS_BY_ID.get(sk["cluster"]) or {}
            picked.append(
                {
                    "id": sk["id"],
                    "name": sk["name"],
                    "provider": sk["provider"],
                    "cluster": sk["cluster"],
                    "cluster_label": cl_meta.get("label", sk["cluster"]),
                    "description": sk["description"][:180],
                }
            )
            if len(picked) >= max(1, min(int(limit), 12)):
                break

        top_cluster_ids = sorted(cluster_scores.keys(), key=lambda k: -cluster_scores[k])[:3]
        top_clusters = [
            {
                "id": cid,
                "label": _CLUSTERS_BY_ID[cid]["label"],
                "role_id": _CLUSTERS_BY_ID[cid]["role_id"],
            }
            for cid in top_cluster_ids
            if cid in _CLUSTERS_BY_ID
        ]
        return {"clusters": top_clusters, "skills": picked}

    def read_skill_excerpt(self, skill_id: str, max_chars: int = 3500) -> dict[str, Any]:
        """Safely read an installed skill's SKILL.md excerpt by exact catalog ID (no arbitrary path access)."""
        cat = self.get_catalog()
        idx: dict[str, dict[str, Any]] = cat.get("_index") or {}
        key = str(skill_id or "").strip().lower()
        sk = idx.get(key)
        if not sk:
            return {"ok": False, "error": f"Skill '{skill_id}' tidak ditemukan di katalog lokal."}
        path = Path(sk["path"])
        if not path.is_file():
            return {"ok": False, "error": f"File SKILL.md untuk '{skill_id}' tidak ditemukan."}
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"ok": False, "error": f"Gagal membaca SKILL.md: {exc}"}
        _meta, body = _parse_frontmatter(raw)
        lim = max(500, min(int(max_chars or 3500), 8000))
        truncated = len(body) > lim
        excerpt = body[:lim].rstrip() + ("\n...[terpotong]" if truncated else "")
        return {
            "ok": True,
            "skill": {
                "id": sk["id"],
                "name": sk["name"],
                "provider": sk["provider"],
                "source": sk["source"],
                "cluster": sk["cluster"],
                "description": sk["description"],
            },
            "excerpt": excerpt,
            "truncated": truncated,
        }


_default_catalog = SkillCatalogService()


def get_skill_catalog_service() -> SkillCatalogService:
    return _default_catalog
