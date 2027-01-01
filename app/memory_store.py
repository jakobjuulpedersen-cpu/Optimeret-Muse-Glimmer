"""Searchable SQLite FTS5 long-term memory with strict 200-token pinned cap (Fase 8.5)."""
from __future__ import annotations

import pathlib
import sqlite3
import threading
import time
from typing import Any

PINNED_MAX_TOKENS = 200



class MemoryStore:
    def __init__(self, db_path: pathlib.Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.has_fts5 = False
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._init_schema()

    def close(self):
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                pinned INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        try:
            self._conn.executescript(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_notes_fts USING fts5(
                    title, tags, content, content='memory_notes', content_rowid='id'
                );
                CREATE TRIGGER IF NOT EXISTS memory_notes_ai AFTER INSERT ON memory_notes BEGIN
                    INSERT INTO memory_notes_fts(rowid, title, tags, content)
                    VALUES (new.id, new.title, new.tags, new.content);
                END;
                CREATE TRIGGER IF NOT EXISTS memory_notes_ad AFTER DELETE ON memory_notes BEGIN
                    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, title, tags, content)
                    VALUES ('delete', old.id, old.title, old.tags, old.content);
                END;
                CREATE TRIGGER IF NOT EXISTS memory_notes_au AFTER UPDATE ON memory_notes BEGIN
                    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, title, tags, content)
                    VALUES ('delete', old.id, old.title, old.tags, old.content);
                    INSERT INTO memory_notes_fts(rowid, title, tags, content)
                    VALUES (new.id, new.title, new.tags, new.content);
                END;
                """
            )
            self.has_fts5 = True
        except sqlite3.OperationalError:
            self.has_fts5 = False
        self._conn.commit()

    def add_note(self, title: str, content: str, *, tags: str = "", pinned: bool = False) -> dict[str, Any]:
        now = time.time()
        t = " ".join((title or "Note").split())[:120]
        c = (content or "").strip()[:4000]
        tg = " ".join((tags or "").split())[:200]
        if not c:
            raise ValueError("content must not be empty")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO memory_notes (title, tags, content, pinned, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (t, tg, c, 1 if pinned else 0, now, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM memory_notes WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_note(self, note_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"title", "tags", "content", "pinned"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_note(note_id)
        if "pinned" in updates:
            updates["pinned"] = 1 if updates["pinned"] else 0
        if "title" in updates:
            updates["title"] = " ".join(str(updates["title"]).split())[:120]
        if "tags" in updates:
            updates["tags"] = " ".join(str(updates["tags"]).split())[:200]
        if "content" in updates:
            updates["content"] = str(updates["content"]).strip()[:4000]
            if not updates["content"]:
                raise ValueError("content must not be empty")
        updates["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [int(note_id)]
        with self._lock:
            cur = self._conn.execute(f"UPDATE memory_notes SET {cols} WHERE id = ?", vals)
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_note(note_id)

    def get_note(self, note_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memory_notes WHERE id = ?", (int(note_id),)).fetchone()
            return dict(row) if row else None

    def delete_note(self, note_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memory_notes WHERE id = ?", (int(note_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def list_notes(self, *, pinned_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if pinned_only:
                rows = self._conn.execute(
                    "SELECT * FROM memory_notes WHERE pinned = 1 ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM memory_notes ORDER BY pinned DESC, updated_at DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return self.list_notes()[:limit]
        lim = max(1, min(int(limit), 20))
        with self._lock:
            if self.has_fts5:
                # Safe FTS5 query quoting every whitespace-separated term
                terms = [t.replace('"', "").strip() for t in q.split() if t.strip()]
                if terms:
                    fts_q = " OR ".join(f'"{t}"*' for t in terms[:8])
                    try:
                        rows = self._conn.execute(
                            """
                            SELECT m.* FROM memory_notes_fts f
                            JOIN memory_notes m ON m.id = f.rowid
                            WHERE memory_notes_fts MATCH ?
                            ORDER BY bm25(memory_notes_fts), m.updated_at DESC
                            LIMIT ?
                            """,
                            (fts_q, lim),
                        ).fetchall()
                        return [dict(r) for r in rows]
                    except sqlite3.OperationalError:
                        pass
            like = f"%{q}%"
            rows = self._conn.execute(
                """
                SELECT * FROM memory_notes
                WHERE title LIKE ? OR tags LIKE ? OR content LIKE ?
                ORDER BY pinned DESC, updated_at DESC
                LIMIT ?
                """,
                (like, like, like, lim),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_pinned_block(self, *, max_tokens: int = PINNED_MAX_TOKENS, token_counter: Any = None) -> str:
        """Strictly capped <= 200 tokens pinned user preferences block for system prompt."""
        notes = self.list_notes(pinned_only=True)
        if not notes:
            return ""
        count = token_counter or (lambda text: len(text.encode("utf-8")))
        lines = []
        for n in notes:
            text = " ".join(n["content"].split())[:180]
            title = n["title"]
            item = "- " + (text if text.startswith(title) else f"{title}: {text}")
            while item and count("\n".join(lines + [item])) > max_tokens:
                if lines:
                    return "\n".join(lines)
                item = item[:len(item) * 3 // 4]
            if item:
                lines.append(item)
        return "\n".join(lines)
