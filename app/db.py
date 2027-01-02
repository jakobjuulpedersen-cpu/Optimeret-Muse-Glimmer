"""Thread-safe SQLite persistence for Muse Glimmer local web app (Fase 5 migrations)."""
from __future__ import annotations

import json
import pathlib
import re
import sqlite3
import threading
import time
import uuid
from typing import Any


def is_continuation(text: str) -> bool:
    return bool(re.match(r"(?i)^(?:fort?sæt|continue|resume)\b", text.strip()))


class ChatDB:
    def __init__(self, db_path: pathlib.Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()
            self._migrate_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'sandbox',
                workdir TEXT NOT NULL DEFAULT '',
                reasoning_effort TEXT NOT NULL DEFAULT 'low',
                pinned INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                max_context_tokens INTEGER NOT NULL DEFAULT 16384,
                auto_compact_enabled INTEGER NOT NULL DEFAULT 1,
                auto_compact_threshold REAL NOT NULL DEFAULT 0.80,
                mid_stream_compact_enabled INTEGER NOT NULL DEFAULT 1,
                keep_recent_turns INTEGER NOT NULL DEFAULT 2,
                sandbox_expired_note TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                reasoning_content TEXT NOT NULL DEFAULT '',
                tool_calls_json TEXT,
                tool_call_id TEXT,
                tool_name TEXT,
                meta_json TEXT,
                token_count INTEGER,
                created_at REAL NOT NULL,
                FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS compactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                summary_text TEXT NOT NULL,
                compacted_up_to_message_id INTEGER NOT NULL,
                tokens_before INTEGER NOT NULL DEFAULT 0,
                tokens_after INTEGER NOT NULL DEFAULT 0,
                custom_instructions TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages(chat_id, id);
            CREATE INDEX IF NOT EXISTS idx_chats_updated ON chats(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_compactions_chat ON compactions(chat_id, id DESC);

            CREATE TABLE IF NOT EXISTS work_state (
                chat_id TEXT PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def _migrate_schema(self) -> None:
        """Non-destructive migration for databases created before Fase 5."""
        chat_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(chats)").fetchall()}
        migrations = [
            ("chats", "max_context_tokens", "INTEGER NOT NULL DEFAULT 16384"),
            ("chats", "auto_compact_enabled", "INTEGER NOT NULL DEFAULT 1"),
            ("chats", "auto_compact_threshold", "REAL NOT NULL DEFAULT 0.80"),
            ("chats", "mid_stream_compact_enabled", "INTEGER NOT NULL DEFAULT 1"),
            ("chats", "keep_recent_turns", "INTEGER NOT NULL DEFAULT 2"),
            ("chats", "sandbox_expired_note", "TEXT NOT NULL DEFAULT ''"),
        ]
        for table, col, ddl in migrations:
            if col not in chat_cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

        msg_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "token_count" not in msg_cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN token_count INTEGER")
        self._conn.commit()

    def create_chat(
        self,
        title: str = "Ny chat",
        mode: str = "sandbox",
        workdir: str = "",
        reasoning_effort: str = "low",
        max_context_tokens: int = 16384,
    ) -> dict[str, Any]:
        cid = uuid.uuid4().hex[:16]
        now = time.time()
        max_ctx = max(2048, int(max_context_tokens))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chats (
                    id, title, mode, workdir, reasoning_effort, pinned, archived,
                    max_context_tokens, auto_compact_enabled, auto_compact_threshold,
                    mid_stream_compact_enabled, keep_recent_turns, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 0, 0, ?, 1, 0.80, 1, 2, ?, ?)
                """,
                (cid, title, mode, workdir, reasoning_effort, max_ctx, now, now),
            )
            self._conn.commit()
        return self.get_chat(cid, include_messages=False)  # type: ignore[return-value]

    def list_chats(self, query: str = "", archived: bool = False) -> list[dict[str, Any]]:
        q = query.strip()
        with self._lock:
            if q:
                like = f"%{q}%"
                cur = self._conn.execute(
                    """
                    SELECT DISTINCT c.*
                    FROM chats c
                    LEFT JOIN messages m ON m.chat_id = c.id
                    WHERE c.archived = ?
                      AND (c.title LIKE ? OR m.content LIKE ?)
                    ORDER BY c.pinned DESC, c.updated_at DESC
                    """,
                    (1 if archived else 0, like, like),
                )
            else:
                cur = self._conn.execute(
                    """
                    SELECT * FROM chats
                    WHERE archived = ?
                    ORDER BY pinned DESC, updated_at DESC
                    """,
                    (1 if archived else 0,),
                )
            return [dict(r) for r in cur.fetchall()]

    def get_chat(self, chat_id: str, include_messages: bool = True) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if not row:
                return None
            out = dict(row)
            if include_messages:
                msgs = self._conn.execute(
                    "SELECT * FROM messages WHERE chat_id = ? ORDER BY id ASC",
                    (chat_id,),
                ).fetchall()
                out["messages"] = [self._row_to_msg(m) for m in msgs]
                comps = self._conn.execute(
                    "SELECT * FROM compactions WHERE chat_id = ? ORDER BY id ASC",
                    (chat_id,),
                ).fetchall()
                out["compactions"] = [dict(c) for c in comps]
            return out

    def model_context(self, chat_id: str) -> dict[str, Any] | None:
        """Read only the active prompt. UI history and manual compaction keep the full view."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()
            if row is None:
                return None
            chat = dict(row)
            comp = self._conn.execute(
                "SELECT * FROM compactions WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,)
            ).fetchone()
            cut = comp["compacted_up_to_message_id"] if comp else 0
            chat["compactions"] = [dict(comp)] if comp else []
            rows = self._conn.execute(
                """SELECT id, role, content, tool_calls_json, tool_call_id, tool_name, token_count
                   FROM messages WHERE chat_id=? AND id>? ORDER BY id""", (chat_id, cut))
            chat["messages"] = [self._row_to_msg(r) for r in rows]
            chat["total_message_count"] = self._conn.execute(
                "SELECT count(*) FROM messages WHERE chat_id=?", (chat_id,)
            ).fetchone()[0] if cut else len(chat["messages"])
            return chat

    def last_request(self, chat_id: str) -> str:
        # Keep follow-up instructions together with the task they modified.
        parts = []
        with self._lock:
            for row in self._conn.execute(
                "SELECT content, meta_json FROM messages WHERE chat_id=? AND role='user' ORDER BY id DESC",
                (chat_id,),
            ):
                meta = json.loads(row["meta_json"] or "{}")
                if meta.get("auto_verify"):
                    continue
                if meta.get("steering"):
                    parts.append(row["content"])
                elif not is_continuation(row["content"]):
                    parts.append(row["content"])
                    break
        return "\n".join(reversed(parts))

    @staticmethod
    def _row_to_msg(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["tool_calls"] = json.loads(d.pop("tool_calls_json")) if d.get("tool_calls_json") else None
        d["meta"] = json.loads(d.pop("meta_json")) if d.get("meta_json") else {}
        return d

    def update_chat(self, chat_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "title", "mode", "workdir", "reasoning_effort", "pinned", "archived",
            "max_context_tokens", "auto_compact_enabled", "auto_compact_threshold",
            "mid_stream_compact_enabled", "keep_recent_turns", "sandbox_expired_note",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_chat(chat_id, include_messages=False)
        if "pinned" in updates:
            updates["pinned"] = 1 if updates["pinned"] else 0
        if "archived" in updates:
            updates["archived"] = 1 if updates["archived"] else 0
        if "auto_compact_enabled" in updates:
            updates["auto_compact_enabled"] = 1 if updates["auto_compact_enabled"] else 0
        if "mid_stream_compact_enabled" in updates:
            updates["mid_stream_compact_enabled"] = 1 if updates["mid_stream_compact_enabled"] else 0
        if "mode" in updates and updates["mode"] not in ("chat", "sandbox", "host"):
            raise ValueError("Invalid mode")
        if "reasoning_effort" in updates and updates["reasoning_effort"] not in ("low", "medium", "high", "xhigh"):
            raise ValueError("Invalid reasoning_effort")
        if "max_context_tokens" in updates:
            updates["max_context_tokens"] = max(2048, int(updates["max_context_tokens"]))
        if "auto_compact_threshold" in updates:
            th = float(updates["auto_compact_threshold"])
            if th > 1.0:
                th = th / 100.0
            updates["auto_compact_threshold"] = round(max(0.50, min(0.95, th)), 3)
        if "keep_recent_turns" in updates:
            updates["keep_recent_turns"] = max(1, min(10, int(updates["keep_recent_turns"])))
        updates["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [chat_id]
        with self._lock:
            cur = self._conn.execute(f"UPDATE chats SET {cols} WHERE id = ?", vals)
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_chat(chat_id, include_messages=False)

    def delete_chat(self, chat_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str = "",
        reasoning_content: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        tool_name: str | None = None,
        meta: dict[str, Any] | None = None,
        token_count: int | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        tc_json = json.dumps(tool_calls) if tool_calls else None
        meta_json = json.dumps(meta) if meta else None
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO messages (
                    chat_id, role, content, reasoning_content,
                    tool_calls_json, tool_call_id, tool_name, meta_json, token_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (chat_id, role, content, reasoning_content, tc_json, tool_call_id, tool_name, meta_json, token_count, now),
            )
            self._conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._row_to_msg(row)

    def set_message_token_count(self, message_id: int, token_count: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE messages SET token_count = ? WHERE id = ?", (int(token_count), int(message_id)))
            self._conn.commit()

    def get_latest_compaction(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM compactions WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_compactions(self, chat_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM compactions WHERE chat_id = ? ORDER BY id ASC",
                (chat_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_compaction(self, compaction_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM compactions WHERE id = ?", (int(compaction_id),)).fetchone()
            return dict(row) if row else None

    def add_compaction(
        self,
        chat_id: str,
        summary_text: str,
        compacted_up_to_message_id: int,
        tokens_before: int,
        tokens_after: int,
        custom_instructions: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO compactions (
                    chat_id, summary_text, compacted_up_to_message_id,
                    tokens_before, tokens_after, custom_instructions, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (chat_id, summary_text, int(compacted_up_to_message_id), int(tokens_before), int(tokens_after), custom_instructions, now),
            )
            self._conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM compactions WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_compaction(self, compaction_id: int, summary_text: str, tokens_after: int | None = None) -> dict[str, Any] | None:
        with self._lock:
            if tokens_after is not None:
                cur = self._conn.execute(
                    "UPDATE compactions SET summary_text = ?, tokens_after = ? WHERE id = ?",
                    (summary_text, int(tokens_after), int(compaction_id)),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE compactions SET summary_text = ? WHERE id = ?",
                    (summary_text, int(compaction_id)),
                )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            row = self._conn.execute("SELECT * FROM compactions WHERE id = ?", (int(compaction_id),)).fetchone()
            return dict(row) if row else None

    def delete_compaction(self, compaction_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM compactions WHERE id = ?", (int(compaction_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def set_sandbox_expired_note(self, chat_id: str, note: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE chats SET sandbox_expired_note = ? WHERE id = ?", (note, chat_id))
            self._conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    def save_work(self, cid, progress):
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO work_state SELECT id, ? FROM chats WHERE id=?",
                               (json.dumps(progress, ensure_ascii=False), cid))
            self._conn.commit()

    def work(self, cid):
        with self._lock:
            row = self._conn.execute("SELECT payload FROM work_state WHERE chat_id=?", (cid,)).fetchone()
            return json.loads(row[0]) if row else {}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
