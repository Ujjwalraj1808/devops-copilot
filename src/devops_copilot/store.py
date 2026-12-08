"""Persistent conversations, messages and attachment text in SQLite (standard library only).

One short-lived connection per call keeps the store safe to use from FastAPI's worker threads. The database lives in
data/ (git-ignored, mounted as a volume in Docker). There is no user authentication: whoever knows a conversation id
can read it, so the app is meant for a single user or a trusted network (see README).
"""

import json
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

from devops_copilot import config

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TITLE_CHARS = 60
SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'model')),
    text TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    name TEXT NOT NULL, kind TEXT NOT NULL, language TEXT NOT NULL DEFAULT '', text TEXT NOT NULL,
    chars INTEGER NOT NULL, truncated INTEGER NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS files_by_conversation ON files(conversation_id);
"""


def make_title(message: str) -> str:
    if message.startswith("Analyze this workflow"):
        return "Workflow analysis"
    first = next((line.strip() for line in message.splitlines() if line.strip()), "New chat")
    first = re.sub(r"\s+", " ", first.strip("`# "))
    return first if len(first) <= TITLE_CHARS else first[: TITLE_CHARS - 1].rstrip() + "…"


class ConversationStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    def _run(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock, closing(self._connect()) as db, db:
            return db.execute(sql, params).fetchall()

    # --- conversations ---

    def ensure(self, conversation_id: str, now: float) -> None:
        self._run(
            "INSERT OR IGNORE INTO conversations (id, title, created, updated) VALUES (?, 'New chat', ?, ?)",
            (conversation_id, now, now),
        )

    def add_turn(self, conversation_id: str, user_text: str, model_text: str, meta: dict, now: float) -> None:
        """Store a finished user/model exchange atomically; the first user message becomes the title."""
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO conversations (id, title, created, updated) VALUES (?, 'New chat', ?, ?)",
                (conversation_id, now, now),
            )
            first = db.execute(
                "SELECT 1 FROM messages WHERE conversation_id = ? LIMIT 1", (conversation_id,)
            ).fetchone()
            if first is None:
                db.execute("UPDATE conversations SET title = ? WHERE id = ?", (make_title(user_text), conversation_id))
            db.execute(
                "INSERT INTO messages (conversation_id, role, text, meta, created) VALUES (?, 'user', ?, ?, ?)",
                (conversation_id, user_text, json.dumps({"files": meta.get("files", [])}), now),
            )
            db.execute(
                "INSERT INTO messages (conversation_id, role, text, meta, created) VALUES (?, 'model', ?, ?, ?)",
                (conversation_id, model_text, json.dumps({k: v for k, v in meta.items() if k != "files"}), now),
            )
            db.execute("UPDATE conversations SET updated = ? WHERE id = ?", (now, conversation_id))

    def history(self, conversation_id: str) -> list[dict]:
        """Recent messages as [{"role", "text"}], newest HISTORY_MESSAGES within HISTORY_CHAR_BUDGET characters."""
        rows = self._run(
            "SELECT role, text FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (conversation_id, config.HISTORY_MESSAGES),
        )
        kept: list[dict] = []
        used = 0
        for row in rows:  # newest first
            used += len(row["text"])
            if kept and used > config.HISTORY_CHAR_BUDGET:
                break
            kept.append({"role": row["role"], "text": row["text"]})
        kept.reverse()
        while kept and kept[0]["role"] != "user":  # a context window must start with a user turn
            kept.pop(0)
        return kept

    def list_conversations(self, limit: int = 100) -> list[dict]:
        rows = self._run("SELECT id, title, updated FROM conversations ORDER BY updated DESC LIMIT ?", (limit,))
        return [{"id": r["id"], "title": r["title"], "updated": r["updated"]} for r in rows]

    def get_conversation(self, conversation_id: str) -> dict | None:
        head = self._run("SELECT id, title, updated FROM conversations WHERE id = ?", (conversation_id,))
        if not head:
            return None
        messages = self._run(
            "SELECT role, text, meta, created FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)
        )
        files = self._run(
            "SELECT id, name, kind, chars, truncated FROM files WHERE conversation_id = ? ORDER BY created",
            (conversation_id,),
        )
        return {
            "id": head[0]["id"],
            "title": head[0]["title"],
            "updated": head[0]["updated"],
            "messages": [
                {"role": m["role"], "text": m["text"], "meta": json.loads(m["meta"]), "created": m["created"]}
                for m in messages
            ],
            "files": [{**dict(f), "truncated": bool(f["truncated"])} for f in files],
        }

    def delete(self, conversation_id: str) -> bool:
        with self._lock, closing(self._connect()) as db, db:
            return db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,)).rowcount > 0

    def purge_older_than(self, days: int, now: float) -> int:
        with self._lock, closing(self._connect()) as db, db:
            return db.execute("DELETE FROM conversations WHERE updated < ?", (now - days * 86400,)).rowcount

    # --- attachments ---

    def add_file(self, conversation_id: str, extracted, now: float) -> str:
        self.ensure(conversation_id, now)
        file_id = uuid.uuid4().hex[:16]
        self._run(
            "INSERT INTO files (id, conversation_id, name, kind, language, text, chars, truncated, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                file_id, conversation_id, extracted.name, extracted.kind, extracted.language, extracted.text,
                extracted.chars, int(extracted.truncated), now,
            ),
        )  # fmt: skip
        return file_id

    def count_files(self, conversation_id: str) -> int:
        return self._run("SELECT COUNT(*) AS n FROM files WHERE conversation_id = ?", (conversation_id,))[0]["n"]

    def get_files(self, conversation_id: str, file_ids: list[str]) -> list[dict]:
        """Attachments of this conversation, in the requested order. Unknown ids are ignored."""
        if not file_ids:
            return []
        marks = ",".join("?" * len(file_ids))
        rows = self._run(
            f"SELECT id, name, kind, language, text, chars, truncated FROM files "
            f"WHERE conversation_id = ? AND id IN ({marks})",
            (conversation_id, *file_ids),
        )
        by_id = {r["id"]: {**dict(r), "truncated": bool(r["truncated"])} for r in rows}
        return [by_id[i] for i in file_ids if i in by_id]
