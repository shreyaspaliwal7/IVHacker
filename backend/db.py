from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import sqlite_vec

from config import Settings

EMBEDDING_DIM = 384


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def mask_api_key(api_key: str) -> str:
    cleaned = api_key.strip()
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}...{cleaned[-4:]}"


SCHEMA_SQL = f"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspace_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    member_email TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK(role IN ('Admin', 'Member')),
    status TEXT NOT NULL DEFAULT 'invited' CHECK(status IN ('invited', 'active')),
    invited_by TEXT DEFAULT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(workspace_id, member_email)
);

CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL CHECK(provider IN ('gemini', 'groq')),
    label TEXT NOT NULL DEFAULT '',
    api_key TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'ui' CHECK(source IN ('ui', 'env')),
    workspace_id TEXT DEFAULT NULL REFERENCES workspaces(id) ON DELETE SET NULL,
    cooldown_until REAL DEFAULT NULL,
    last_error TEXT DEFAULT NULL,
    last_test_status TEXT DEFAULT NULL,
    last_test_message TEXT DEFAULT NULL,
    last_tested_at TEXT DEFAULT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(provider, api_key)
);

CREATE TABLE IF NOT EXISTS key_tier_cooldowns (
    key_id INTEGER NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
    tier TEXT NOT NULL,
    cooldown_until REAL NOT NULL,
    last_error TEXT DEFAULT NULL,
    PRIMARY KEY (key_id, tier)
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'Live Meeting',
    active_style TEXT NOT NULL DEFAULT 'Short Bullets',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    speaker TEXT NOT NULL CHECK(speaker IN ('You', 'Other', 'AI')),
    content TEXT NOT NULL,
    provider TEXT DEFAULT NULL,
    model TEXT DEFAULT NULL,
    key_id INTEGER DEFAULT NULL,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER DEFAULT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_turns_session_id_id
    ON session_turns(session_id, id);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    file_type TEXT NOT NULL CHECK(file_type IN ('pdf', 'docx', 'txt', 'md')),
    chunk_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    workspace_id TEXT DEFAULT NULL REFERENCES workspaces(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_share_tokens (
    token TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS helper_hints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    sender_name TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_documents (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    is_active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (session_id, document_id)
);

CREATE TABLE IF NOT EXISTS document_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_document_chunks_doc_id
    ON document_chunks(document_id, chunk_index);

CREATE VIRTUAL TABLE IF NOT EXISTS vec_document_chunks USING vec0(
    chunk_id INTEGER PRIMARY KEY,
    embedding float[{EMBEDDING_DIM}]
);
"""


class Database:
    """Thread-safe SQLite + sqlite-vec database wrapper supporting file and :memory: databases."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._memory_conn: sqlite3.Connection | None = None
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        conn.execute("PRAGMA foreign_keys = ON;")
        if self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self.db_path == ":memory:":
                if self._memory_conn is None:
                    self._memory_conn = self._create_connection()
                try:
                    yield self._memory_conn
                    self._memory_conn.commit()
                except Exception:
                    self._memory_conn.rollback()
                    raise
            else:
                conn = self._create_connection()
                try:
                    yield conn
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()

    def init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_columns(conn)

    @staticmethod
    def _migrate_columns(conn: sqlite3.Connection) -> None:
        session_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "active_style" not in session_cols:
            conn.execute(
                "ALTER TABLE sessions ADD COLUMN active_style TEXT NOT NULL DEFAULT 'Short Bullets'"
            )

        turn_cols = {row["name"] for row in conn.execute("PRAGMA table_info(session_turns)").fetchall()}
        if "is_pinned" not in turn_cols:
            conn.execute("ALTER TABLE session_turns ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0")
        if "latency_ms" not in turn_cols:
            conn.execute("ALTER TABLE session_turns ADD COLUMN latency_ms INTEGER DEFAULT NULL")

        doc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "is_active" not in doc_cols:
            conn.execute("ALTER TABLE documents ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
        if "workspace_id" not in doc_cols:
            conn.execute("ALTER TABLE documents ADD COLUMN workspace_id TEXT DEFAULT NULL")

        key_cols = {row["name"] for row in conn.execute("PRAGMA table_info(api_keys)").fetchall()}
        if "workspace_id" not in key_cols:
            conn.execute("ALTER TABLE api_keys ADD COLUMN workspace_id TEXT DEFAULT NULL")

    def close(self) -> None:
        with self._lock:
            if self._memory_conn is not None:
                self._memory_conn.close()
                self._memory_conn = None


def seed_env_keys(db: Database, settings: Settings) -> int:
    """Idempotently inserts keys configured in .env into the SQLite api_keys table."""
    now = utc_now_iso()
    inserted = 0
    pairs: list[tuple[str, str, str]] = []
    for idx, key in enumerate(settings.gemini_api_keys, start=1):
        pairs.append(("gemini", f"Env Gemini #{idx}", key))
    for idx, key in enumerate(settings.groq_api_keys, start=1):
        pairs.append(("groq", f"Env Groq #{idx}", key))

    if not pairs:
        return 0

    with db.connection() as conn:
        for provider, label, api_key in pairs:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO api_keys (
                    provider, label, api_key, is_active, source, created_at, updated_at
                ) VALUES (?, ?, ?, 1, 'env', ?, ?)
                """,
                (provider, label, api_key, now, now),
            )
            inserted += cur.rowcount
    return inserted
