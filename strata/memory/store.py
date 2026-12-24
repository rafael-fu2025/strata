"""SQLite + portable JSON/Markdown persistence for Strata workflows, memory, and chat history."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from strata.config import get_data_dir
from strata.models import MemoryItem, ResearchDocument, StudioAsset, WorkflowSkill, utc_now_iso


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "workflow"


def _tokenize(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


class StrataMemoryStore:
    """Stores distilled workflow blueprints (skills), reminders/facts, research docs, and chat history."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = get_data_dir(data_dir)
        self.db_path = self.data_dir / "strata.db"
        self.workflows_dir = self.data_dir / "workflows"
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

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

    def match_workflow(self, user_text: str, min_overlap: float = 0.45) -> WorkflowSkill | None:
        """Matches a user prompt against saved workflow triggers using token Jaccard/containment."""
        query_lower = user_text.lower().strip()
        query_tokens = _tokenize(query_lower)
        if not query_tokens:
            return None

        best: tuple[float, WorkflowSkill] | None = None
        for wf in self.list_workflows():
            candidates = [wf.name.lower(), *wf.triggers]
            for cand in candidates:
                if cand and cand in query_lower:
                    score = 1.0
                else:
                    cand_tokens = _tokenize(cand)
                    if not cand_tokens:
                        continue
                    overlap = len(query_tokens & cand_tokens)
                    score = overlap / max(len(cand_tokens), 1)
                if score >= min_overlap and (best is None or score > best[0]):
                    best = (score, wf)

        if best:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE workflows SET use_count = use_count + 1, updated_at = ? WHERE id = ?",
                    (utc_now_iso(), best[1].id),
                )
            best[1].use_count += 1
            return best[1]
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
        now = utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM memories WHERE key = ?", (norm_key,)).fetchone()
            if existing:
                item = MemoryItem(
                    id=existing["id"],
                    key=norm_key,
                    content=content,
                    category=category,  # type: ignore[arg-type]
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
                    category=category,  # type: ignore[arg-type]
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
                rows = conn.execute(
                    "SELECT * FROM memories WHERE category = ? ORDER BY updated_at DESC",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memories ORDER BY updated_at DESC").fetchall()
        return [
            MemoryItem(
                id=r["id"],
                key=r["key"],
                content=r["content"],
                category=r["category"],
                due_at=r["due_at"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def search_memories(self, query: str) -> list[MemoryItem]:
        q_tokens = _tokenize(query)
        items = self.list_memories()
        if not q_tokens:
            return items[:5]
        scored = []
        for item in items:
            hay = _tokenize(f"{item.key} {item.content} {item.due_at or ''}")
            score = len(q_tokens & hay)
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored]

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
