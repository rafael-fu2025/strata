"""SQLite + portable JSON/Markdown persistence for Strata workflows, memory, and chat history."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from strata.config import get_data_dir
from strata.models import MemoryItem, ResearchDocument, StudioAsset, WorkflowSkill, utc_now_iso


_VALID_MEMORY_CATEGORIES = {"reminder", "fact", "preference", "workflow_note"}

_BASIC_STOPWORDS = frozenset(
    {
        "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
        "with", "by", "from", "is", "am", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "do", "does", "did", "will", "would", "could", "should",
        "can", "may", "might", "must", "that", "this", "these", "those", "it", "its",
        "my", "your", "our", "their", "me", "you", "we", "they", "i", "im", "please",
        "pls", "just", "now", "hey", "strata", "about", "what", "when", "where", "who",
        "how", "why", "which", "tell", "know", "some", "any", "so", "if", "as", "into",
        "then", "than", "too", "very", "here", "there", "really", "actually",
    }
)

_WORKFLOW_ACTION_FILLERS = _BASIC_STOPWORDS | frozenset(
    {
        "run", "execute", "start", "launch", "trigger", "play", "replay", "perform",
        "kick", "off", "workflow", "workflows", "macro", "macros", "routine", "routines",
        "skill", "skills", "saved", "use", "get", "go", "ahead", "begin", "activate",
    }
)

_WORKFLOW_MANAGEMENT_INTENT_RE = re.compile(
    r"(?:\b(?:save|create|record|make|add|delete|remove|erase|rename|edit|update|modify|list|show|view|what\s+are)\b"
    r".*\b(?:workflow|workflows|macro|macros|routine|routines|skill|skills)\b)"
    r"|(?:\b(?:workflow|workflows|macro|macros|routine|routines|skill|skills)\b"
    r".*\b(?:save|delete|remove|erase|rename|edit|update|list)\b)"
    r"|(?:^\s*remember\s+how\s+(?:you|i)\s+did\b)",
    re.IGNORECASE,
)

_QUESTION_START_RE = re.compile(
    r"^\s*(?:do\s+you|did\s+you|did\s+i|have\s+i|have\s+you|what|when|where|who|why|how|which|is\s+my|are\s+my|tell\s+me)\b",
    re.IGNORECASE,
)

_POLITE_MODAL_START_RE = re.compile(
    r"^\s*(?:can\s+you|could\s+you|would\s+you|will\s+you)\b",
    re.IGNORECASE,
)

_POLITE_MEMORY_CUE_RE = re.compile(
    r"^\s*(?:can\s+you|could\s+you|would\s+you|will\s+you)\s+(?:please\s+)?"
    r"(?:remember\s+that|remember\s+to|note\s+that|remind\s+me\s+to|keep\s+in\s+mind|call\s+me)\b",
    re.IGNORECASE,
)

_MEMORY_MGMT_REJECT_RE = re.compile(
    r"\b(?:save|create|record|delete|remove|rename|edit|list|show|forget|clear)\b"
    r".*\b(?:workflow|workflows|macro|macros|routine|routines|skill|skills|memory|memories|reminder|reminders)\b",
    re.IGNORECASE,
)

_DUE_AT_RE = re.compile(
    r"\b((?:today|tomorrow|tonight|next\s+\w+|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|noon|midnight)?|\s+at\s+(?:noon|midnight))?)\b",
    re.IGNORECASE,
)

_META_RECALL_RE = re.compile(
    r"\b(?:what\s+do\s+you\s+(?:remember|know)\s+about\s+me|what\s+have\s+you\s+remembered|"
    r"my\s+(?:memories|preferences|reminders|saved\s+facts|profile)|list\s+(?:my\s+)?(?:memories|preferences|reminders)|"
    r"anything\s+(?:you\s+)?remember)\b",
    re.IGNORECASE,
)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "workflow"


def _tokenize(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def _normalize_phrase(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _stem_token(tok: str) -> str:
    t = tok.lower().strip()
    if len(t) <= 3:
        return t
    if len(t) >= 6 and t.endswith("ingly"):
        return t[:-5]
    if len(t) >= 5 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) >= 5 and t.endswith("ied"):
        return t[:-3] + "y"
    if len(t) >= 5 and t.endswith("ing"):
        return t[:-3]
    if len(t) >= 5 and t.endswith("ed"):
        return t[:-2]
    if len(t) >= 4 and t.endswith("es") and not t.endswith(("aes", "ees", "oes")):
        return t[:-2] if t.endswith(("ses", "xes", "zes", "ches", "shes")) else t[:-1]
    if len(t) >= 4 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _extract_tokens(text: str, *, stopwords: frozenset[str] = _BASIC_STOPWORDS, min_len: int = 2) -> list[str]:
    raw = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) >= min_len]
    filtered = [w for w in raw if w not in stopwords]
    return filtered or raw


def _token_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if _stem_token(a) == _stem_token(b):
        return 0.95
    if len(a) >= 4 and len(b) >= 4 and a[:4] == b[:4]:
        ratio = SequenceMatcher(None, a, b).ratio()
        if ratio >= 0.68:
            return 0.85
    if len(a) >= 4 and len(b) >= 4:
        ratio = SequenceMatcher(None, a, b).ratio()
        if ratio >= 0.82:
            return 0.80
    return 0.0


def _soft_recall(source_tokens: set[str], target_tokens: set[str]) -> float:
    if not source_tokens or not target_tokens:
        return 0.0
    total = 0.0
    for s in source_tokens:
        if s in target_tokens:
            total += 1.0
        else:
            best = max((_token_similarity(s, t) for t in target_tokens), default=0.0)
            total += best
    return total / len(source_tokens)


def _soft_jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    matched = 0.0
    for tok in a:
        if tok in b:
            matched += 1.0
        else:
            matched += max((_token_similarity(tok, other) for other in b), default=0.0)
    denom = len(a) + len(b) - matched
    return matched / denom if denom > 0 else 0.0


def _recency_decay(updated_at: str, half_life_days: float = 30.0) -> float:
    try:
        dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_days = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
        return float(0.5 ** (age_days / max(half_life_days, 1.0)))
    except Exception:
        return 0.5


def _coerce_memory_category(category: str) -> str:
    cat = (category or "fact").strip().lower()
    if cat in _VALID_MEMORY_CATEGORIES:
        return cat
    if cat in {"correction", "rule", "style", "setting", "habit"}:
        return "preference"
    if cat in {"task", "todo", "schedule", "event", "alarm"}:
        return "reminder"
    if cat in {"workflow", "skill", "procedure"}:
        return "workflow_note"
    return "fact"


class StrataMemoryStore:
    """Stores distilled workflow blueprints (skills), reminders/facts, research docs, and chat history."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = get_data_dir(data_dir)
        self.db_path = self.data_dir / "strata.db"
        self.workflows_dir = self.data_dir / "workflows"
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    slug TEXT UNIQUE NOT NULL,
                    description TEXT NOT NULL,
                    triggers_json TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    key TEXT UNIQUE NOT NULL,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL,
                    due_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    route TEXT,
                    metadata_json TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS research_docs (
                    id TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    markdown TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS studio_assets (
                    id TEXT PRIMARY KEY,
                    prompt TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    rendered_path TEXT NOT NULL,
                    adjustments_json TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    # --- Workflows (Distilled Reusable Skills) ---

    def save_workflow(
        self,
        name: str,
        description: str,
        steps: list[dict[str, Any]],
        triggers: list[str] | None = None,
    ) -> WorkflowSkill:
        slug = _slugify(name)
        now = utc_now_iso()
        trigger_list = triggers or [name.lower()]

        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM workflows WHERE slug = ?", (slug,)).fetchone()
            if existing:
                skill = WorkflowSkill(
                    id=existing["id"],
                    name=name,
                    slug=slug,
                    description=description,
                    triggers=trigger_list,
                    steps=steps,
                    use_count=existing["use_count"],
                    created_at=existing["created_at"],
                    updated_at=now,
                )
                conn.execute(
                    """
                    UPDATE workflows
                    SET name=?, description=?, triggers_json=?, steps_json=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        skill.name,
                        skill.description,
                        json.dumps(skill.triggers),
                        json.dumps(skill.steps),
                        skill.updated_at,
                        skill.id,
                    ),
                )
            else:
                skill = WorkflowSkill(
                    name=name,
                    slug=slug,
                    description=description,
                    triggers=trigger_list,
                    steps=steps,
                    created_at=now,
                    updated_at=now,
                )
                conn.execute(
                    """
                    INSERT INTO workflows (id, name, slug, description, triggers_json, steps_json, use_count, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        skill.id,
                        skill.name,
                        skill.slug,
                        skill.description,
                        json.dumps(skill.triggers),
                        json.dumps(skill.steps),
                        skill.use_count,
                        skill.created_at,
                        skill.updated_at,
                    ),
                )

        self._export_workflow_markdown(skill)
        return skill

    def _export_workflow_markdown(self, skill: WorkflowSkill) -> Path:
        """Writes a portable Markdown skill blueprint to ~/.strata/workflows/<slug>.md."""
        md_lines = [
            "---",
            f"id: {skill.id}",
            f"name: {skill.name}",
            f"slug: {skill.slug}",
            f"triggers: {json.dumps(skill.triggers)}",
            "---",
            "",
            f"# {skill.name}",
            "",
            skill.description,
            "",
            "## Steps",
            "",
        ]
        for idx, step in enumerate(skill.steps, start=1):
            desc = step.get("description") or step.get("kind") or "step"
            md_lines.append(f"{idx}. **{step.get('kind', 'action')}**: {desc}")
        md_path = self.workflows_dir / f"{skill.slug}.md"
        md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return md_path

    def list_workflows(self) -> list[WorkflowSkill]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM workflows ORDER BY updated_at DESC").fetchall()
        return [
            WorkflowSkill(
                id=r["id"],
                name=r["name"],
                slug=r["slug"],
                description=r["description"],
                triggers=json.loads(r["triggers_json"]),
                steps=json.loads(r["steps_json"]),
                use_count=r["use_count"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def delete_workflow(self, workflow_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT slug FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM workflows WHERE id = ?", (workflow_id,))
        md_path = self.workflows_dir / f"{row['slug']}.md"
        if md_path.exists():
            md_path.unlink()
        return True

    def record_workflow_use(self, workflow_id: str) -> None:
        """Increments a workflow's usage count and refreshes updated_at."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE workflows SET use_count = use_count + 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), workflow_id),
            )

    def match_workflow_scored(self, query: str) -> tuple[WorkflowSkill | None, float]:
        """Scores saved workflows against natural user phrasing without mutating use_count.

        Returns `(best_workflow, confidence_score)` where score is in `0.0..1.0`.
        Returns `(None, 0.0)` for empty queries or workflow-management intents
        (e.g. save/create/delete/rename/list workflow) so management commands never replay.
        """
        raw_query = (query or "").strip()
        if not raw_query or _WORKFLOW_MANAGEMENT_INTENT_RE.search(raw_query):
            return None, 0.0

        workflows = self.list_workflows()
        if not workflows:
            return None, 0.0

        q_norm = _normalize_phrase(raw_query)
        q_core_list = _extract_tokens(raw_query, stopwords=_WORKFLOW_ACTION_FILLERS, min_len=2)
        q_core = set(q_core_list)
        if not q_core:
            return None, 0.0

        best_wf: WorkflowSkill | None = None
        best_score = 0.0

        for wf in workflows:
            candidates = [wf.name, *(wf.triggers or [])]
            phrase_score = 0.0
            best_phrase_matched = 0.0

            for cand in candidates:
                c_norm = _normalize_phrase(cand)
                if not c_norm:
                    continue
                c_core = set(_extract_tokens(cand, stopwords=_WORKFLOW_ACTION_FILLERS, min_len=2))
                if not c_core:
                    c_core = set(_extract_tokens(cand, stopwords=_BASIC_STOPWORDS, min_len=2))
                if not c_core:
                    continue

                if c_norm == q_norm:
                    cand_score = 1.0
                    matched_cnt = float(len(c_core))
                elif re.search(rf"(?:^|\s){re.escape(c_norm)}(?:\s|$)", q_norm):
                    cand_score = 0.96 if (" " in c_norm or len(c_norm) >= 5) else 0.80
                    matched_cnt = float(len(c_core))
                elif len(q_norm) >= 5 and re.search(rf"(?:^|\s){re.escape(q_norm)}(?:\s|$)", c_norm):
                    cand_score = max(0.74, 0.92 * (len(q_norm) / max(len(c_norm), 1)))
                    matched_cnt = float(len(q_core))
                else:
                    recall_c = _soft_recall(c_core, q_core)
                    jaccard = _soft_jaccard(q_core, c_core)
                    matched_cnt = recall_c * len(c_core)
                    seq_sorted = SequenceMatcher(
                        None,
                        " ".join(sorted(q_core)),
                        " ".join(sorted(c_core)),
                    ).ratio()
                    seq_raw = SequenceMatcher(None, q_norm, c_norm).ratio()
                    seq_best = max(seq_sorted, seq_raw)

                    if recall_c > 0.0:
                        cand_score = 0.55 * recall_c + 0.25 * jaccard + 0.20 * seq_best
                        # Prevent single incidental token from auto-triggering a multi-word workflow
                        if len(c_core) >= 2 and matched_cnt < 1.45:
                            cand_score = min(cand_score, 0.44)
                    elif seq_best >= 0.72:
                        # Pure speech-to-text typo fallback
                        cand_score = 0.82 * seq_best
                    else:
                        cand_score = 0.0

                if cand_score > phrase_score:
                    phrase_score = cand_score
                    best_phrase_matched = matched_cnt

            # Description + step summary semantic overlap so natural task descriptions match
            step_parts: list[str] = [wf.description or ""]
            for step in wf.steps or []:
                if isinstance(step, dict):
                    if step.get("description"):
                        step_parts.append(str(step["description"]))
                    params = step.get("params")
                    if isinstance(params, dict):
                        for val in params.values():
                            if isinstance(val, str) and val.strip():
                                step_parts.append(val.strip())
                elif isinstance(step, str):
                    step_parts.append(step)
            ds_tokens = set(_extract_tokens(" ".join(step_parts), stopwords=_WORKFLOW_ACTION_FILLERS, min_len=2))

            ds_score = 0.0
            if ds_tokens:
                ds_recall_q = _soft_recall(q_core, ds_tokens)
                ds_recall_d = _soft_recall(ds_tokens, q_core)
                ds_jaccard = _soft_jaccard(q_core, ds_tokens)
                ds_matched = ds_recall_q * len(q_core)
                if ds_matched >= 1.75:
                    ds_score = 0.55 * ds_recall_q + 0.30 * ds_recall_d + 0.15 * ds_jaccard
                elif ds_matched > 0.0 and len(q_core) == 1 and len(ds_tokens) <= 2:
                    ds_score = 0.50 * ds_recall_q
                elif ds_matched > 0.0:
                    ds_score = min(0.32, 0.40 * ds_jaccard)

            synergy = 0.08 if (phrase_score >= 0.35 and ds_score >= 0.35 and best_phrase_matched >= 1.0) else 0.0
            combined = max(
                phrase_score,
                0.88 * ds_score,
                0.75 * phrase_score + 0.25 * ds_score + synergy,
            )
            score = round(min(1.0, max(0.0, combined)), 4)

            if score > best_score:
                best_score = score
                best_wf = wf

        if best_wf is None or best_score <= 0.0:
            return None, 0.0
        return best_wf, best_score

    def match_workflow(self, user_text: str, min_overlap: float = 0.45) -> WorkflowSkill | None:
        """Matches a user prompt against saved workflows and increments use_count on hit."""
        wf, score = self.match_workflow_scored(user_text)
        if wf is not None and score >= min_overlap:
            self.record_workflow_use(wf.id)
            wf.use_count += 1
            return wf
        return None

    # --- Persistent Memory & Reminders ---

    def upsert_memory(
        self,
        key: str,
        content: str,
        category: str = "fact",
        due_at: str | None = None,
    ) -> MemoryItem:
        norm_key = _slugify(key)
        safe_category = _coerce_memory_category(category)
        now = utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM memories WHERE key = ?", (norm_key,)).fetchone()
            if existing:
                item = MemoryItem(
                    id=existing["id"],
                    key=norm_key,
                    content=content,
                    category=safe_category,  # type: ignore[arg-type]
                    due_at=due_at,
                    created_at=existing["created_at"],
                    updated_at=now,
                )
                conn.execute(
                    "UPDATE memories SET content=?, category=?, due_at=?, updated_at=? WHERE id=?",
                    (item.content, item.category, item.due_at, item.updated_at, item.id),
                )
            else:
                item = MemoryItem(
                    key=norm_key,
                    content=content,
                    category=safe_category,  # type: ignore[arg-type]
                    due_at=due_at,
                    created_at=now,
                    updated_at=now,
                )
                conn.execute(
                    """
                    INSERT INTO memories (id, key, content, category, due_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (item.id, item.key, item.content, item.category, item.due_at, item.created_at, item.updated_at),
                )
        return item

    def list_memories(self, category: str | None = None) -> list[MemoryItem]:
        with self._connect() as conn:
            if category:
                safe_cat = _coerce_memory_category(category)
                rows = conn.execute(
                    "SELECT * FROM memories WHERE category = ? ORDER BY updated_at DESC",
                    (safe_cat,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memories ORDER BY updated_at DESC").fetchall()
        return [
            MemoryItem(
                id=r["id"],
                key=r["key"],
                content=r["content"],
                category=_coerce_memory_category(r["category"]),  # type: ignore[arg-type]
                due_at=r["due_at"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def recall_relevant(self, query: str, limit: int = 6) -> list[MemoryItem]:
        """Smart token/stem/fuzzy + category/tag + recency recall across persisted memories."""
        cap = max(1, int(limit))
        items = self.list_memories()
        if not items:
            return []

        def _cat_weight(item: MemoryItem) -> float:
            if item.key.startswith("correction-") or " instead" in item.content.lower():
                return 1.30
            if item.category == "preference":
                return 1.20
            if item.category == "reminder":
                return 1.12
            if item.category == "workflow_note":
                return 1.08
            return 1.00

        raw_query = (query or "").strip()
        q_norm = _normalize_phrase(raw_query)

        # Empty query or broad meta-recall ("what do you remember about me?", "my preferences")
        if not q_norm or _META_RECALL_RE.search(raw_query):
            ask_reminders = bool(re.search(r"\b(reminder|reminders|due|schedule)\b", q_norm))
            ask_prefs = bool(re.search(r"\b(prefer|preference|preferences|rules|always|never)\b", q_norm))

            def _meta_score(it: MemoryItem) -> tuple[float, str]:
                w = _cat_weight(it)
                if ask_reminders and it.category == "reminder":
                    w *= 1.6
                elif ask_prefs and it.category == "preference":
                    w *= 1.6
                return (w * (0.75 + 0.25 * _recency_decay(it.updated_at)), it.updated_at)

            ranked = sorted(items, key=_meta_score, reverse=True)
            return ranked[:cap]

        q_tokens = set(_extract_tokens(raw_query, stopwords=_BASIC_STOPWORDS, min_len=2))
        if not q_tokens:
            return items[:cap]

        # Detect lightweight semantic slot intent from query phrasing
        ask_name = bool(re.search(r"\b(name|call\s+me|who\s+am\s+i|called)\b", q_norm))
        ask_schedule = bool(re.search(r"\b(time|when|due|deadline|schedule|remind|reminder|today|tomorrow|friday|monday|tuesday|wednesday|thursday|saturday|sunday)\b", q_norm))
        ask_pref = bool(re.search(r"\b(prefer|preference|favorite|favourite|always|never|style|theme|mode|default|like)\b", q_norm))
        ask_tz = bool(re.search(r"\b(timezone|time\s+zone|tz)\b", q_norm))
        ask_email = bool(re.search(r"\b(email|e-mail|address)\b", q_norm))
        ask_location = bool(re.search(r"\b(live|location|city|based|country)\b", q_norm))
        ask_work = bool(re.search(r"\b(work|job|role|title|company|occupation)\b", q_norm))

        q_word_list = q_norm.split()
        q_bigrams = [f"{q_word_list[i]} {q_word_list[i + 1]}" for i in range(len(q_word_list) - 1)]

        scored: list[tuple[float, str, MemoryItem]] = []
        for item in items:
            hay_text = f"{item.key.replace('-', ' ')} {item.content} {item.category} {item.due_at or ''}"
            hay_norm = _normalize_phrase(hay_text)
            m_tokens = set(_extract_tokens(hay_text, stopwords=_BASIC_STOPWORDS, min_len=2))
            if not m_tokens:
                continue

            q_rec = _soft_recall(q_tokens, m_tokens)
            m_rec = _soft_recall(m_tokens, q_tokens)

            phrase_bonus = 0.0
            key_phrase = item.key.replace("-", " ").strip()
            if len(key_phrase) >= 4 and key_phrase in q_norm:
                phrase_bonus += 0.35
            elif len(q_norm) >= 4 and q_norm in hay_norm:
                phrase_bonus += 0.35
            elif any(bg in hay_norm for bg in q_bigrams if len(bg) >= 6):
                phrase_bonus += 0.20

            slot_bonus = 0.0
            if ask_name and (item.key == "user-name" or "name" in hay_norm or "call me" in hay_norm):
                slot_bonus += 0.65
            if ask_tz and (item.key == "user-timezone" or "timezone" in hay_norm or "time zone" in hay_norm):
                slot_bonus += 0.65
            if ask_email and (item.key == "user-email" or "@" in item.content or "email" in hay_norm):
                slot_bonus += 0.65
            if ask_location and (item.key == "user-location" or "live in" in hay_norm or "based in" in hay_norm):
                slot_bonus += 0.50
            if ask_work and (item.key == "user-work" or "work" in hay_norm or "role" in hay_norm):
                slot_bonus += 0.50
            if ask_schedule and (item.category == "reminder" or bool(item.due_at)):
                slot_bonus += 0.22
            if ask_pref and item.category == "preference":
                slot_bonus += 0.14

            base_rel = 0.62 * q_rec + 0.23 * m_rec + phrase_bonus + slot_bonus
            # Require genuine lexical or semantic slot relevance so unrelated queries stay clean
            if base_rel < 0.20:
                continue
            if q_rec == 0.0 and phrase_bonus == 0.0 and slot_bonus < 0.45:
                continue

            recency_mult = 0.80 + 0.20 * _recency_decay(item.updated_at, half_life_days=30.0)
            final_score = base_rel * _cat_weight(item) * recency_mult
            scored.append((final_score, item.updated_at, item))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [item for _, _, item in scored[:cap]]

    def auto_extract_memory(self, user_text: str) -> MemoryItem | None:
        """Detects natural user memory/preference/correction cues and upserts cleanly without duplicates."""
        text = " ".join((user_text or "").strip().split())
        if len(text) < 6:
            return None

        # Never extract memories from questions or memory/workflow management commands
        if text.endswith("?"):
            return None
        if _QUESTION_START_RE.match(text):
            return None
        if _POLITE_MODAL_START_RE.match(text) and not _POLITE_MEMORY_CUE_RE.match(text):
            return None
        if _MEMORY_MGMT_REJECT_RE.search(text) or re.match(r"^\s*remember\s+how\s+(?:you|i)\s+did\b", text, re.I):
            return None

        canonical_key: str | None = None
        category = "fact"
        content = ""
        due_at: str | None = None
        is_correction = False

        # 1. User identity / name slot
        m_name = re.search(
            r"\b(?:my\s+name\s+is|call\s+me|you\s+can\s+call\s+me|please\s+call\s+me|i(?:'m|\s+am)\s+called)\s+"
            r"([A-Za-z][A-Za-z0-9 .'-]{0,40}?)(?:[.!;,]|$|\s+(?:and|please|from\s+now\s+on)\b)",
            text,
            re.IGNORECASE,
        )
        if m_name:
            name_val = m_name.group(1).strip(" .,'\"-")
            if len(name_val) >= 2:
                canonical_key = "user-name"
                category = "fact"
                content = f"User's name is {name_val}"

        # 2. Well-known personal slots (timezone, email, location, work)
        if not content:
            m_tz = re.search(r"\bmy\s+(?:time\s*zone|tz)\s+is\s+([^.!;\n]{2,60})", text, re.IGNORECASE)
            m_email = re.search(r"\bmy\s+e-?mail(?:\s+address)?\s+is\s+([^\s,;!]+@[^\s,;!]+)", text, re.IGNORECASE)
            m_loc = re.search(r"\b(?:i\s+live\s+in|i(?:'m|\s+am)\s+(?:based|located)\s+in)\s+([^.!;\n]{2,60})", text, re.IGNORECASE)
            m_work = re.search(r"\b(?:i\s+work\s+(?:as|at)|my\s+(?:job|role|title)\s+is)\s+([^.!;\n]{2,80})", text, re.IGNORECASE)
            if m_tz:
                canonical_key = "user-timezone"
                category = "fact"
                content = f"User's timezone is {m_tz.group(1).strip(' .')}"
            elif m_email:
                canonical_key = "user-email"
                category = "fact"
                content = f"User's email is {m_email.group(1).strip(' .')}"
            elif m_loc:
                canonical_key = "user-location"
                category = "fact"
                content = f"User is located in {m_loc.group(1).strip(' .')}"
            elif m_work:
                canonical_key = "user-work"
                category = "fact"
                content = text.strip(" .")

        # 3. Canonical favorite / preferred / default <slot> is <value>
        if not content:
            m_fav = re.search(
                r"\bmy\s+(?:favorite|favourite|preferred|default)\s+([a-z0-9 _-]{2,28}?)\s+(?:is|are)\s+([^.!;\n]{2,120})",
                text,
                re.IGNORECASE,
            )
            if m_fav:
                slot = _slugify(m_fav.group(1))
                val = m_fav.group(2).strip(" .")
                if slot and len(val) >= 2:
                    canonical_key = f"preferred-{slot}"
                    category = "preference"
                    content = f"My preferred {m_fav.group(1).strip().lower()} is {val}"

        # 4. Explicit remember / note / keep in mind
        if not content:
            m_rem = re.search(
                r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
                r"(?:remember\s+that|remember:|note\s+that|make\s+a\s+note\s+that|keep\s+in\s+mind(?:\s+that)?|"
                r"don'?t\s+forget(?:\s+that)?|save\s+that)\s*[:, -]?\s*(.+)",
                text,
                re.IGNORECASE,
            )
            if m_rem:
                payload = m_rem.group(1).strip(" .")
                if len(payload) >= 4:
                    content = payload
                    due_m = _DUE_AT_RE.search(payload)
                    if re.search(r"\b(prefer|always|never|favorite|favourite|instead|rather|concise|brief|verbose)\b", payload, re.I):
                        category = "preference"
                    elif due_m:
                        category = "reminder"
                        due_at = due_m.group(1)
                    else:
                        category = "fact"

        # 5. Explicit reminder cue ("remind me to ...", "remember to ...")
        if not content:
            m_remind = re.search(
                r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?(?:remind\s+me\s+to|remember\s+to)\s+(.+)",
                text,
                re.IGNORECASE,
            )
            if m_remind:
                payload = m_remind.group(1).strip(" .")
                if len(payload) >= 4:
                    content = payload
                    category = "reminder"
                    due_m = _DUE_AT_RE.search(payload)
                    due_at = due_m.group(1) if due_m else None

        # 6. Correction / superseding cue ("actually, use X instead of Y", "from now on, ...")
        if not content:
            m_corr = re.search(
                r"\b(?:(?:no,?\s+)?actually|correction|from\s+now\s+on|going\s+forward)\s*[:,]?\s+"
                r"((?:i\s+prefer|i\s+use|use|always\s+use|never\s+use|always|never|reply|respond|switch\s+to|keep|make|format).+)",
                text,
                re.IGNORECASE,
            )
            if m_corr:
                payload = m_corr.group(1).strip(" .")
                if len(payload) >= 4:
                    content = payload
                    category = "preference"
                    is_correction = True

        # 7. Preference & rule cues ("I prefer ...", "always use ...", "never ...", "don't ever ...")
        if not content:
            m_pref = re.search(
                r"\b(i\s+(?:much\s+|always\s+)?prefer\s+.+|i\s+usually\s+use\s+.+|i\s+like\s+to\s+use\s+.+|i\s+like\s+my\s+.+)",
                text,
                re.IGNORECASE,
            )
            m_rule = re.search(
                r"(?:^|[.!?;]\s*)(?:please\s+)?("
                r"always\s+(?:use|keep|open|reply|respond|answer|speak|write|format|save|prefer|show|ask|confirm|start|run|put|set)\s+.+|"
                r"never\s+(?:use|close|delete|send|post|open|speak|auto|click|touch|modify|overwrite|remove|quit|exit)\s+.+|"
                r"don'?t\s+ever\s+.+)",
                text,
                re.IGNORECASE,
            )
            if m_pref:
                payload = m_pref.group(1).strip(" .")
                if len(payload) >= 6:
                    content = payload
                    category = "preference"
            elif m_rule:
                payload = m_rule.group(1).strip(" .")
                if len(payload) >= 6:
                    content = payload
                    category = "preference"

        if not content or len(content) < 4:
            return None

        content = content[:280].strip()

        # Deduplicate / supersede in-place (Mem0 pattern)
        resolved_key = canonical_key
        if not resolved_key:
            new_tokens = set(_extract_tokens(content, stopwords=_BASIC_STOPWORDS, min_len=2))
            new_norm = _normalize_phrase(content)
            best_existing_key: str | None = None
            best_sim = 0.0

            for existing in self.list_memories():
                if existing.category != category and not ({existing.category, category} <= {"fact", "preference"}):
                    continue
                ex_norm = _normalize_phrase(existing.content)
                if ex_norm == new_norm:
                    best_existing_key = existing.key
                    best_sim = 1.0
                    break
                ex_tokens = set(_extract_tokens(existing.content, stopwords=_BASIC_STOPWORDS, min_len=2))
                jacc = _soft_jaccard(new_tokens, ex_tokens)
                seq = SequenceMatcher(None, new_norm, ex_norm).ratio()
                sim = max(jacc, seq if seq >= 0.80 else 0.0)
                if sim > best_sim:
                    best_sim = sim
                    best_existing_key = existing.key

            if best_existing_key and best_sim >= 0.55:
                resolved_key = best_existing_key
            else:
                key_tokens = _extract_tokens(content, stopwords=_BASIC_STOPWORDS, min_len=2)[:6]
                base_slug = _slugify(" ".join(key_tokens) if key_tokens else content[:40])[:44]
                resolved_key = f"correction-{base_slug}" if is_correction else base_slug

        return self.upsert_memory(
            key=resolved_key,
            content=content,
            category=category,
            due_at=due_at,
        )

    def build_live_context_block(
        self,
        max_memories: int = 12,
        max_workflows: int = 12,
        max_recent_turns: int = 8,
    ) -> str:
        """Builds a clean, compact prompt context block for Gemini Live / Custom AI sessions.

        Includes:
        (a) Persistent user memories & preferences (corrections/preferences prioritized)
        (b) Saved workflows with exact names, triggers, descriptions, and step summaries
        (c) Recent chat turns for cross-session continuity
        """
        sections: list[str] = []

        # (a) Persistent memories & preferences
        if max_memories > 0:
            all_memories = self.list_memories()
            if all_memories:
                def _mem_priority(it: MemoryItem) -> tuple[int, str]:
                    if it.key.startswith("correction-"):
                        prio = 4
                    elif it.category == "preference":
                        prio = 3
                    elif it.category == "reminder":
                        prio = 2
                    elif it.key == "user-name":
                        prio = 3
                    else:
                        prio = 1
                    return (prio, it.updated_at)

                top_memories = sorted(all_memories, key=_mem_priority, reverse=True)[:max_memories]
                mem_lines = ["[User Memories & Preferences]"]
                for m in top_memories:
                    due_str = f" (due: {m.due_at})" if m.due_at else ""
                    snippet = " ".join(m.content.split())
                    if len(snippet) > 140:
                        snippet = snippet[:137] + "..."
                    mem_lines.append(f"- [{m.category}] {snippet}{due_str}")
                sections.append("\n".join(mem_lines))

        # (b) Saved workflows
        if max_workflows > 0:
            workflows = self.list_workflows()[:max_workflows]
            if workflows:
                wf_lines = ["[Saved Workflows]"]
                for wf in workflows:
                    triggers_str = ", ".join(wf.triggers[:4]) if wf.triggers else wf.name.lower()
                    desc = " ".join((wf.description or "").split())
                    if len(desc) > 90:
                        desc = desc[:87] + "..."
                    step_bits: list[str] = []
                    for idx, st in enumerate((wf.steps or [])[:4], start=1):
                        if isinstance(st, dict):
                            st_desc = str(st.get("description") or st.get("kind") or "step").strip()
                        else:
                            st_desc = str(st).strip()
                        if len(st_desc) > 45:
                            st_desc = st_desc[:42] + "..."
                        step_bits.append(f"{idx}. {st_desc}")
                    if len(wf.steps or []) > 4:
                        step_bits.append(f"+{len(wf.steps) - 4} more")
                    steps_str = "; ".join(step_bits) if step_bits else "none"
                    wf_lines.append(
                        f"- \"{wf.name}\" | triggers: {triggers_str} | {desc} | steps: {steps_str}"
                    )
                sections.append("\n".join(wf_lines))

        # (c) Recent chat turns
        if max_recent_turns > 0:
            recent = self.get_chat_history(limit=max_recent_turns)
            if recent:
                chat_lines = ["[Recent Conversation]"]
                for turn in recent:
                    role = str(turn.get("role") or "user").strip()
                    body = " ".join(str(turn.get("content") or "").split())
                    if not body:
                        continue
                    if len(body) > 140:
                        body = body[:137] + "..."
                    chat_lines.append(f"- {role}: {body}")
                if len(chat_lines) > 1:
                    sections.append("\n".join(chat_lines))

        if not sections:
            return ""
        return "PERSISTENT STRATA CONTEXT:\n" + "\n\n".join(sections)

    def search_memories(self, query: str) -> list[MemoryItem]:
        if not (query or "").strip():
            return self.list_memories()[:5]
        return self.recall_relevant(query, limit=10)

    def delete_memory(self, memory_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    # --- Chat History ---

    def append_chat(self, role: str, content: str, route: str = "", metadata: dict[str, Any] | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO chat_history (role, content, route, metadata_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (role, content, route, json.dumps(metadata or {}), utc_now_iso()),
            )

    def get_chat_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content, route, metadata_json, created_at FROM chat_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "role": r["role"],
                "content": r["content"],
                "route": r["route"],
                "metadata": json.loads(r["metadata_json"] or "{}"),
                "created_at": r["created_at"],
            }
            for r in reversed(rows)
        ]

    # --- Research Docs ---

    def save_research_doc(self, doc: ResearchDocument) -> ResearchDocument:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO research_docs (id, query, title, url, markdown, source, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (doc.id, doc.query, doc.title, doc.url, doc.markdown, doc.source, doc.created_at),
            )
        return doc

    def list_research_docs(self, limit: int = 30) -> list[ResearchDocument]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM research_docs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [ResearchDocument(**dict(r)) for r in rows]

    # --- Studio Assets ---

    def save_studio_asset(self, asset: StudioAsset) -> StudioAsset:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO studio_assets
                (id, prompt, provider, original_path, rendered_path, adjustments_json, width, height, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset.id,
                    asset.prompt,
                    asset.provider,
                    asset.original_path,
                    asset.rendered_path,
                    asset.adjustments.model_dump_json(),
                    asset.width,
                    asset.height,
                    asset.created_at,
                ),
            )
        return asset

    def list_studio_assets(self, limit: int = 30) -> list[StudioAsset]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM studio_assets ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        out: list[StudioAsset] = []
        for r in rows:
            data = dict(r)
            data["adjustments"] = json.loads(data.pop("adjustments_json"))
            out.append(StudioAsset(**data))
        return out

    def get_studio_asset(self, asset_id: str) -> StudioAsset | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM studio_assets WHERE id = ?", (asset_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["adjustments"] = json.loads(data.pop("adjustments_json"))
        return StudioAsset(**data)
