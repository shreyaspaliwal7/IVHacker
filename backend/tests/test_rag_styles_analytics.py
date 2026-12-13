from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path

from docx import Document as DocxDocument
from fastapi.testclient import TestClient

from config import Settings
from db import EMBEDDING_DIM
from main import create_app


def _build_minimal_pdf(lines: list[str]) -> bytes:
    """Constructs a valid single-page PDF readable by pypdf without extra dependencies."""
    escaped_ops = ["BT", "/F1 12 Tf", "50 740 Td"]
    for idx, line in enumerate(lines):
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            escaped_ops.append("0 -18 Td")
        escaped_ops.append(f"({safe}) Tj")
    escaped_ops.append("ET")
    stream_bytes = "\n".join(escaped_ops).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
        + stream_bytes
        + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets:
        buf.write(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    return buf.getvalue()


def _build_sample_docx(paragraphs: list[str]) -> bytes:
    doc = DocxDocument()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _deterministic_embed(texts: list[str]) -> list[list[float]]:
    """Fast local bag-of-words hashed 384-d unit vectors for deterministic sqlite-vec tests."""
    vectors: list[list[float]] = []
    for text in texts:
        vec = [0.0] * EMBEDDING_DIM
        tokens = [tok.strip(".,:;!?()[]{}").lower() for tok in text.split()]
        for tok in tokens:
            if not tok:
                continue
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:2], "big") % EMBEDDING_DIM
            sign = 1.0 if (digest[2] % 2 == 0) else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


def test_pdf_docx_upload_sqlite_vec_rag_style_switching_and_analytics(tmp_path: Path) -> None:
    db_file = tmp_path / "rag_test.db"
    settings = Settings(gemini_api_keys=["AIzaRagMock1"], db_path=db_file)

    seen_prompts: list[str] = []

    async def mock_provider(tier, api_key, messages):
        prompt_text = messages[-1]["content"]
        seen_prompts.append(prompt_text)

        # Verify strict assembly order on every call
        idx_style = prompt_text.index("[Active Style Instructions]")
        idx_rag = prompt_text.index("[Top 3 RAG Document Chunks]")
        idx_turns = prompt_text.index("[Last 10 Conversation Turns]")
        idx_question = prompt_text.index("[Current Question & Screen Context]")
        assert idx_style < idx_rag < idx_turns < idx_question

        if "Style: STAR Behavioral" in prompt_text:
            return "Situation: Migrated Kafka billing pipeline. Task: Cut latency. Action: Partitioned consumers. Result: 45% faster."
        return "- Built distributed Kafka billing pipeline\n- Reduced p99 latency by 45%"

    app = create_app(
        settings=settings,
        provider_caller=mock_provider,
        embed_fn=_deterministic_embed,
    )

    resume_pdf = _build_minimal_pdf(
        [
            "Shreyas Paliwal - Senior Distributed Systems Engineer",
            "Built distributed Kafka billing pipeline handling 50k events per second.",
            "Reduced p99 processing latency by 45 percent using Rust and SQLite WAL.",
            "Led migration of Python FastAPI microservices to zero-downtime deployments.",
        ]
    )
    notes_docx = _build_sample_docx(
        ["Architecture Notes: Use sqlite-vec for local vector search under 50ms."]
    )

    with TestClient(app) as client:
        # 1. Upload sample resume PDF and DOCX
        up_pdf = client.post(
            "/api/documents/upload",
            files={"file": ("resume.pdf", resume_pdf, "application/pdf")},
        )
        assert up_pdf.status_code == 201
        pdf_meta = up_pdf.json()
        assert pdf_meta["filename"] == "resume.pdf"
        assert pdf_meta["file_type"] == "pdf"
        assert pdf_meta["chunk_count"] >= 1

        up_docx = client.post(
            "/api/documents/upload",
            files={
                "file": (
                    "notes.docx",
                    notes_docx,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert up_docx.status_code == 201
        assert up_docx.json()["file_type"] == "docx"

        # Unsupported extension rejected
        bad_up = client.post(
            "/api/documents/upload",
            files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
        )
        assert bad_up.status_code == 400

        # Top-3 sqlite-vec search under 50ms
        search_resp = client.post(
            "/api/documents/search",
            json={"query": "Kafka billing pipeline latency", "top_k": 3},
        )
        assert search_resp.status_code == 200
        search_data = search_resp.json()
        assert search_data["retrieval_ms"] < 50.0
        assert len(search_data["chunks"]) >= 1
        assert any("Kafka" in c["content"] for c in search_data["chunks"])

        # 2. Create session & log [Other] + [You] conversation turns
        session_id = "interview-rag-1"
        client.post("/api/sessions", json={"id": session_id, "title": "Staff Backend Interview"})
        client.post(
            f"/api/sessions/{session_id}/turns",
            json={"speaker": "Other", "content": "Tell me about your Kafka pipeline latency work."},  # 8 words
        )
        client.post(
            f"/api/sessions/{session_id}/turns",
            json={"speaker": "You", "content": "Sure let me walk through that."},  # 6 words
        )

        # Default style: Short Bullets
        assist_bullets = client.post(f"/api/sessions/{session_id}/assist", json={})
        assert assist_bullets.status_code == 200
        b_data = assist_bullets.json()
        assert b_data["style"] == "Short Bullets"
        assert "Style: Short Bullets" in seen_prompts[0]
        assert "Kafka billing pipeline" in seen_prompts[0]
        assert b_data["latency_ms"] >= 1
        first_ai_turn_id = b_data["turn"]["id"]

        # Pin the first AI response
        pin_resp = client.patch(
            f"/api/sessions/{session_id}/turns/{first_ai_turn_id}/pin",
            json={"is_pinned": True},
        )
        assert pin_resp.status_code == 200
        assert pin_resp.json()["is_pinned"] is True

        # Switch style to STAR Behavioral and stream response over WebSocket
        with client.websocket_connect(f"/ws/session/{session_id}") as ws:
            _ = ws.receive_json()  # connected

            ws.send_json({"type": "set_style", "style": "STAR Behavioral"})
            style_evt = ws.receive_json()
            assert style_evt["type"] == "style_updated"
            assert style_evt["active_style"] == "STAR Behavioral"

            ws.send_json(
                {
                    "type": "assist",
                    "instruction": "Give a behavioral answer about the Kafka migration.",
                }
            )
            stream_start = ws.receive_json()
            assert stream_start["type"] == "ai_stream_start"
            assert stream_start["style"] == "STAR Behavioral"

            tokens: list[str] = []
            final_evt = None
            while True:
                msg = ws.receive_json()
                if msg["type"] == "ai_token":
                    tokens.append(msg["token"])
                elif msg["type"] == "ai_response":
                    final_evt = msg
                    break

            assert "".join(tokens).strip().startswith("Situation:")
            assert final_evt is not None
            assert final_evt["style"] == "STAR Behavioral"
            assert "Style: STAR Behavioral" in seen_prompts[1]
            assert final_evt["latency_ms"] >= 1

        # 3. Verify /api/sessions and /api/sessions/{id} analytics
        list_resp = client.get("/api/sessions")
        assert list_resp.status_code == 200
        sessions_list = list_resp.json()
        assert len(sessions_list) == 1
        assert sessions_list[0]["active_style"] == "STAR Behavioral"
        assert sessions_list[0]["pinned_count"] == 1
        assert sessions_list[0]["turn_count"] == 4

        detail_resp = client.get(f"/api/sessions/{session_id}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        analytics = detail["analytics"]
        assert analytics["total_turns"] == 4
        assert analytics["you_turns"] == 1
        assert analytics["other_turns"] == 1
        assert analytics["ai_turns"] == 2
        assert analytics["you_words"] == 6
        assert analytics["other_words"] == 8
        assert analytics["talk_percent"] == 42.9  # 6 / 14 = 42.857%
        assert analytics["listen_percent"] == 57.1
        assert analytics["pinned_count"] == 1
        assert analytics["avg_latency_ms"] >= 1
        assert len(detail["pinned_responses"]) == 1
        assert detail["pinned_responses"][0]["id"] == first_ai_turn_id
        assert len(detail["transcript"]) == 4

        # 4. Verify chunk preview, per-meeting document toggles, and sync status
        chunks_resp = client.get(f"/api/documents/{pdf_meta['id']}/chunks")
        assert chunks_resp.status_code == 200
        assert len(chunks_resp.json()) >= 1

        toggle_resp = client.patch(
            f"/api/sessions/{session_id}/documents/{pdf_meta['id']}",
            json={"is_active": False},
        )
        assert toggle_resp.status_code == 200
        assert toggle_resp.json()["session_active"] is False

        scoped_search = client.post(
            "/api/documents/search",
            json={"query": "Kafka billing pipeline", "top_k": 3, "session_id": session_id},
        )
        assert scoped_search.status_code == 200
        assert all(c["document_id"] != pdf_meta["id"] for c in scoped_search.json()["chunks"])

        sync_status = client.get("/api/sync/status")
        assert sync_status.status_code == 200
        assert sync_status.json()["configured"] is False

        sync_resp = client.post(f"/api/sessions/{session_id}/sync")
        assert sync_resp.status_code == 200
        assert sync_resp.json()["synced"] is False
        assert sync_resp.json()["mode"] == "local-sqlite-only"


def test_styles_endpoint_and_fastembed_import() -> None:
    import fastembed  # noqa: F401
    import pypdf  # noqa: F401
    import sqlite_vec  # noqa: F401

    app = create_app(db_path=":memory:", embed_fn=_deterministic_embed)
    with TestClient(app) as client:
        resp = client.get("/api/styles")
        assert resp.status_code == 200
        names = [s["name"] for s in resp.json()]
        assert names == [
            "Short Bullets",
            "STAR Behavioral",
            "Technical Deep-Dive",
            "Code Walkthrough",
        ]
