"""Persistent conversations, messages and attachment text in SQLite (standard library only).

One short-lived connection per call keeps the store safe to use from FastAPI's worker threads. The database lives in
data/ (git-ignored, mounted as a volume in Docker). There are no accounts: every conversation belongs to the anonymous
owner cookie of the browser that started it (see app.py). All reads and writes go through `ConversationStore.scoped`, so
no query can forget the owner. Only a hash of the cookie is stored.
"""

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

from devops_copilot import config

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TITLE_CHARS = 60
SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
    owner TEXT NOT NULL DEFAULT '');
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
    if message.startswith("Diagnose this failure:"):
        return "CI failure"
    first = next((line.strip() for line in message.splitlines() if line.strip()), "New chat")
    first = re.sub(r"\s+", " ", first.strip("`# "))
    return first if len(first) <= TITLE_CHARS else first[: TITLE_CHARS - 1].rstrip() + "…"


class NotOwnerError(LookupError):
    """The conversation id is already used by another owner."""


def owner_key(cookie: str) -> str:
    """What is stored for an owner cookie: a hash, so a leaked database does not give access to live sessions."""
    return hashlib.sha256(cookie.encode()).hexdigest()


class ConversationStore:
    """The database file: schema, migration and retention. Use `scoped(owner)` for conversations and files."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._migrate()

    def _migrate(self) -> None:
        with closing(self._connect()) as db, db:
            columns = [row["name"] for row in db.execute("PRAGMA table_info(conversations)")]
            if columns and "owner" not in columns:
                self._backup(db)
                # Chats saved before owners existed keep the empty owner: nobody can prove they are theirs, so they
                # stay hidden until the normal retention period removes them.
                db.execute("ALTER TABLE conversations ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
            db.executescript(SCHEMA)
            db.execute("CREATE INDEX IF NOT EXISTS conversations_by_owner ON conversations(owner, updated)")

    def _backup(self, db: sqlite3.Connection) -> None:
        """A consistent copy next to the database (sqlite's backup API also covers pages still in the WAL file)."""
        target = self.path.with_name(f"{self.path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        with closing(sqlite3.connect(target)) as copy:
            db.backup(copy)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    def _run(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock, closing(self._connect()) as db, db:
            return db.execute(sql, params).fetchall()

    def ping(self) -> None:
        """Raises sqlite3.Error when the database cannot be read."""
        self._run("SELECT 1 FROM conversations LIMIT 1")

    def purge_older_than(self, days: int, now: float) -> int:
        with self._lock, closing(self._connect()) as db, db:
            return db.execute("DELETE FROM conversations WHERE updated < ?", (now - days * 86400,)).rowcount

    def scoped(self, owner: str) -> "OwnerStore":
        return OwnerStore(self, owner)


class OwnerStore:
    """One owner's conversations and attachments. Other owners' data looks exactly like missing data."""

    def __init__(self, base: ConversationStore, owner: str):
        if not owner:
            raise ValueError("an owner is required")
        self.owner = owner
        self._lock, self._connect, self._run = base._lock, base._connect, base._run

    # --- conversations ---

    def available(self, conversation_id: str) -> bool:
        """True when this owner may write to the id: it is theirs, or not used yet."""
        rows = self._run("SELECT owner FROM conversations WHERE id = ?", (conversation_id,))
        return not rows or rows[0]["owner"] == self.owner

    def _claim(self, db: sqlite3.Connection, conversation_id: str, now: float) -> None:
        """Create the conversation if needed. Raises NotOwnerError when somebody else owns the id."""
        db.execute(
            "INSERT OR IGNORE INTO conversations (id, title, created, updated, owner) VALUES (?, 'New chat', ?, ?, ?)",
            (conversation_id, now, now, self.owner),
        )
        row = db.execute("SELECT owner FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if row["owner"] != self.owner:
            raise NotOwnerError(conversation_id)

    def add_turn(self, conversation_id: str, user_text: str, model_text: str, meta: dict, now: float) -> None:
        """Store a finished user/model exchange atomically; the first user message becomes the title."""
        with self._lock, closing(self._connect()) as db, db:
            self._claim(db, conversation_id, now)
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
            "SELECT m.role, m.text FROM messages m JOIN conversations c ON c.id = m.conversation_id "
            "WHERE c.id = ? AND c.owner = ? ORDER BY m.id DESC LIMIT ?",
            (conversation_id, self.owner, config.HISTORY_MESSAGES),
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
        rows = self._run(
            "SELECT id, title, updated FROM conversations WHERE owner = ? ORDER BY updated DESC LIMIT ?",
            (self.owner, limit),
        )
        return [{"id": r["id"], "title": r["title"], "updated": r["updated"]} for r in rows]

    def get_conversation(self, conversation_id: str) -> dict | None:
        head = self._run(
            "SELECT id, title, updated FROM conversations WHERE id = ? AND owner = ?", (conversation_id, self.owner)
        )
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
            return (
                db.execute(
                    "DELETE FROM conversations WHERE id = ? AND owner = ?", (conversation_id, self.owner)
                ).rowcount
                > 0
            )

    # --- attachments ---

    def add_file(self, conversation_id: str, extracted, now: float) -> str:
        file_id = uuid.uuid4().hex[:16]
        with self._lock, closing(self._connect()) as db, db:
            self._claim(db, conversation_id, now)
            db.execute(
                "INSERT INTO files (id, conversation_id, name, kind, language, text, chars, truncated, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    file_id, conversation_id, extracted.name, extracted.kind, extracted.language, extracted.text,
                    extracted.chars, int(extracted.truncated), now,
                ),
            )  # fmt: skip
        return file_id

    def count_files(self, conversation_id: str) -> int:
        rows = self._run(
            "SELECT COUNT(*) AS n FROM files f JOIN conversations c ON c.id = f.conversation_id "
            "WHERE c.id = ? AND c.owner = ?",
            (conversation_id, self.owner),
        )
        return rows[0]["n"]

    def get_files(self, conversation_id: str, file_ids: list[str]) -> list[dict]:
        """Attachments of this conversation, in the requested order. Unknown ids are ignored."""
        if not file_ids:
            return []
        marks = ",".join("?" * len(file_ids))
        rows = self._run(
            f"SELECT f.id, f.name, f.kind, f.language, f.text, f.chars, f.truncated FROM files f "
            f"JOIN conversations c ON c.id = f.conversation_id WHERE c.id = ? AND c.owner = ? AND f.id IN ({marks})",
            (conversation_id, self.owner, *file_ids),
        )
        by_id = {r["id"]: {**dict(r), "truncated": bool(r["truncated"])} for r in rows}
        return [by_id[i] for i in file_ids if i in by_id]
