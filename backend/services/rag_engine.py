from __future__ import annotations

import io
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import sqlite_vec
from docx import Document as DocxDocument
from pypdf import PdfReader

from db import EMBEDDING_DIM, Database, utc_now_iso

SUPPORTED_EXTENSIONS = {"pdf", "docx", "txt", "md"}
EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"

EmbedFn = Callable[[list[str]], list[list[float]]]


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: int
    document_id: int
    filename: str
    chunk_index: int
    content: str
    distance: float


@dataclass(frozen=True)
class RagSearchResult:
    chunks: list[RetrievedChunk]
    retrieval_ms: float


def extract_document_text(filename: str, raw_bytes: bytes) -> tuple[str, str]:
    """Parses PDF, DOCX, TXT, or MD bytes into (file_type, extracted_text)."""
    ext = Path(filename).suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '.{ext or 'unknown'}'. Supported types: PDF, DOCX, TXT, MD."
        )

    if ext == "pdf":
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(p for p in pages if p)
    elif ext == "docx":
        doc = DocxDocument(io.BytesIO(raw_bytes))
        parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        text = "\n".join(parts)
    else:
        text = raw_bytes.decode("utf-8", errors="replace")

    cleaned = re.sub(r"\r\n?", "\n", text).strip()
    if not cleaned:
        raise ValueError(f"No readable text extracted from '{filename}'.")
    return ext, cleaned


def chunk_text(text: str, *, chunk_size: int = 600, overlap: int = 100) -> list[str]:
    """Splits document text into overlapping chunks suitable for dense embedding retrieval."""
    normalized = re.sub(r"[ \t]+", " ", text)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    if not normalized:
        return []
    if len(normalized) <= chunk_size:
        return [normalized]

    chunks: list[str] = []
    start = 0
    length = len(normalized)
    step_overlap = min(overlap, chunk_size // 2)

    while start < length:
        end = min(length, start + chunk_size)
        if end < length:
            split_at = max(
                normalized.rfind("\n\n", start + chunk_size // 2, end),
                normalized.rfind(". ", start + chunk_size // 2, end),
                normalized.rfind(" ", start + chunk_size // 2, end),
            )
            if split_at > start:
                end = split_at + (1 if normalized[split_at] == "." else 0)
        piece = normalized[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= length:
            break
        start = max(start + 1, end - step_overlap)
    return chunks


class RagEngine:
    """
    Local CPU RAG engine using fastembed (BAAI/bge-small-en-v1.5) and sqlite-vec
    for sub-50ms top-3 chunk retrieval.
    """

    def __init__(
        self,
        db: Database,
        *,
        model_name: str = EMBEDDING_MODEL_NAME,
        embed_fn: EmbedFn | None = None,
    ) -> None:
        self.db = db
        self.model_name = model_name
        self._embed_fn = embed_fn
        self._embedder: object | None = None
        self._model_lock = threading.Lock()

    def _get_embedder(self) -> object:
        with self._model_lock:
            if self._embedder is None:
                from fastembed import TextEmbedding

                self._embedder = TextEmbedding(model_name=self.model_name)
            return self._embedder

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self._embed_fn is not None:
            vectors = self._embed_fn(texts)
        else:
            embedder = self._get_embedder()
            vectors = [vec.tolist() for vec in embedder.embed(texts)]  # type: ignore[attr-defined]

        for vec in vectors:
            if len(vec) != EMBEDDING_DIM:
                raise ValueError(f"Expected {EMBEDDING_DIM}-dim embedding, got {len(vec)}")
        return vectors

    def ingest_document(self, filename: str, raw_bytes: bytes) -> dict[str, object]:
        file_type, text = extract_document_text(filename, raw_bytes)
        chunks = chunk_text(text)
        vectors = self.embed_texts(chunks)
        now = utc_now_iso()

        with self.db.connection() as conn:
            doc_cur = conn.execute(
                """
                INSERT INTO documents (filename, file_type, chunk_count, char_count, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (filename, file_type, len(chunks), len(text), now),
            )
            document_id = int(doc_cur.lastrowid)

            for idx, (chunk_str, vec) in enumerate(zip(chunks, vectors)):
                chunk_cur = conn.execute(
                    """
                    INSERT INTO document_chunks (document_id, chunk_index, content, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (document_id, idx, chunk_str, now),
                )
                chunk_id = int(chunk_cur.lastrowid)
                conn.execute(
                    "INSERT INTO vec_document_chunks (chunk_id, embedding) VALUES (?, ?)",
                    (chunk_id, sqlite_vec.serialize_float32(vec)),
                )

        return {
            "id": document_id,
            "filename": filename,
            "file_type": file_type,
            "chunk_count": len(chunks),
            "char_count": len(text),
            "is_active": True,
            "session_active": True,
            "created_at": now,
        }

    def list_documents(self, session_id: str | None = None) -> list[dict[str, object]]:
        with self.db.connection() as conn:
            if session_id and session_id.strip():
                rows = conn.execute(
                    """
                    SELECT
                        d.id,
                        d.filename,
                        d.file_type,
                        d.chunk_count,
                        d.char_count,
                        d.is_active,
                        COALESCE(sd.is_active, d.is_active) AS session_active,
                        d.created_at
                    FROM documents d
                    LEFT JOIN session_documents sd
                        ON sd.document_id = d.id AND sd.session_id = ?
                    ORDER BY d.id DESC
                    """,
                    (session_id.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT
                        id,
                        filename,
                        file_type,
                        chunk_count,
                        char_count,
                        is_active,
                        is_active AS session_active,
                        created_at
                    FROM documents
                    ORDER BY id DESC
                    """
                ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "filename": str(r["filename"]),
                "file_type": str(r["file_type"]),
                "chunk_count": int(r["chunk_count"]),
                "char_count": int(r["char_count"]),
                "is_active": bool(r["is_active"]),
                "session_active": bool(r["session_active"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_document_chunks(self, document_id: int) -> list[dict[str, object]] | None:
        with self.db.connection() as conn:
            exists = conn.execute("SELECT id FROM documents WHERE id = ?", (document_id,)).fetchone()
            if not exists:
                return None
            rows = conn.execute(
                """
                SELECT id, document_id, chunk_index, content, created_at
                FROM document_chunks
                WHERE document_id = ?
                ORDER BY chunk_index ASC
                """,
                (document_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_document_active(self, document_id: int, is_active: bool) -> dict[str, object] | None:
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE documents SET is_active = ? WHERE id = ?",
                (int(is_active), document_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT id, filename, file_type, chunk_count, char_count, is_active, created_at FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
        return {
            "id": int(row["id"]),
            "filename": str(row["filename"]),
            "file_type": str(row["file_type"]),
            "chunk_count": int(row["chunk_count"]),
            "char_count": int(row["char_count"]),
            "is_active": bool(row["is_active"]),
            "session_active": bool(row["is_active"]),
            "created_at": str(row["created_at"]),
        }

    def set_session_document_active(
        self,
        session_id: str,
        document_id: int,
        is_active: bool,
    ) -> dict[str, object] | None:
        cleaned_session = session_id.strip()
        now = utc_now_iso()
        with self.db.connection() as conn:
            doc = conn.execute("SELECT id FROM documents WHERE id = ?", (document_id,)).fetchone()
            if not doc:
                return None
            conn.execute(
                """
                INSERT OR IGNORE INTO sessions (id, title, active_style, created_at, updated_at)
                VALUES (?, 'Live Meeting', 'Short Bullets', ?, ?)
                """,
                (cleaned_session, now, now),
            )
            conn.execute(
                """
                INSERT INTO session_documents (session_id, document_id, is_active)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id, document_id) DO UPDATE SET
                    is_active = excluded.is_active
                """,
                (cleaned_session, document_id, int(is_active)),
            )
        docs = self.list_documents(session_id=cleaned_session)
        return next((d for d in docs if int(d["id"]) == document_id), None)

    def delete_document(self, document_id: int) -> bool:
        with self.db.connection() as conn:
            chunk_rows = conn.execute(
                "SELECT id FROM document_chunks WHERE document_id = ?",
                (document_id,),
            ).fetchall()
            for row in chunk_rows:
                conn.execute("DELETE FROM vec_document_chunks WHERE chunk_id = ?", (int(row["id"]),))
            cur = conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        return cur.rowcount > 0

    def has_chunks(self) -> bool:
        with self.db.connection() as conn:
            row = conn.execute("SELECT 1 FROM document_chunks LIMIT 1").fetchone()
        return row is not None

    def search_top_k(
        self,
        query: str,
        *,
        top_k: int = 3,
        session_id: str | None = None,
    ) -> RagSearchResult:
        cleaned = query.strip()
        if not cleaned or not self.has_chunks():
            return RagSearchResult(chunks=[], retrieval_ms=0.0)

        query_vec = self.embed_texts([cleaned])[0]
        serialized = sqlite_vec.serialize_float32(query_vec)

        t0 = time.perf_counter()
        with self.db.connection() as conn:
            total_chunks = int(conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0])
            if total_chunks == 0:
                return RagSearchResult(chunks=[], retrieval_ms=0.0)
            knn_k = min(total_chunks, max(top_k * 5, 15))
            if session_id and session_id.strip():
                rows = conn.execute(
                    """
                    SELECT
                        v.chunk_id,
                        v.distance,
                        c.document_id,
                        c.chunk_index,
                        c.content,
                        d.filename,
                        COALESCE(sd.is_active, d.is_active) AS effective_active
                    FROM vec_document_chunks v
                    JOIN document_chunks c ON c.id = v.chunk_id
                    JOIN documents d ON d.id = c.document_id
                    LEFT JOIN session_documents sd
                        ON sd.document_id = d.id AND sd.session_id = ?
                    WHERE v.embedding MATCH ? AND k = ?
                    ORDER BY v.distance ASC
                    """,
                    (session_id.strip(), serialized, knn_k),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT
                        v.chunk_id,
                        v.distance,
                        c.document_id,
                        c.chunk_index,
                        c.content,
                        d.filename,
                        d.is_active AS effective_active
                    FROM vec_document_chunks v
                    JOIN document_chunks c ON c.id = v.chunk_id
                    JOIN documents d ON d.id = c.document_id
                    WHERE v.embedding MATCH ? AND k = ?
                    ORDER BY v.distance ASC
                    """,
                    (serialized, knn_k),
                ).fetchall()

        active_rows = [r for r in rows if bool(r["effective_active"])][:top_k]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        chunks = [
            RetrievedChunk(
                chunk_id=int(r["chunk_id"]),
                document_id=int(r["document_id"]),
                filename=str(r["filename"]),
                chunk_index=int(r["chunk_index"]),
                content=str(r["content"]),
                distance=float(r["distance"]),
            )
            for r in active_rows
        ]
        return RagSearchResult(chunks=chunks, retrieval_ms=elapsed_ms)
