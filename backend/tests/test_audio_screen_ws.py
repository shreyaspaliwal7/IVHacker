from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from config import Settings
from db import Database
from main import create_app
from services.audio_capture import compute_pcm16_rms, pcm_to_wav_bytes
from services.context_memory import ContextMemory
from services.key_router import KeyRouter, QuotaExceededError
from services.screen_capture import ScreenCaptureService
from services.transcriber import TranscriberService


def _make_sample_wav() -> bytes:
    # 0.1s silent-ish PCM wrapped as valid WAV for simulated chunk tests
    pcm = b"\x10\x00" * 1600
    return pcm_to_wav_bytes(pcm, sample_rate=16000, channels=1)


def _make_sample_image(width: int = 1920, height: int = 1080, text: str = "IVHACKER TEST 42") -> Image.Image:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((80, 80), text, fill=(0, 0, 0))
    return img


@pytest.mark.asyncio
async def test_transcriber_groq_429_failover_then_faster_whisper_fallback(tmp_path: Path) -> None:
    db = Database(tmp_path / "transcribe.db")
    db.init_schema()
    with db.connection() as conn:
        for idx, key in enumerate(("gsk-test-1", "gsk-test-2"), start=1):
            conn.execute(
                """
                INSERT INTO api_keys (provider, label, api_key, is_active, source, created_at, updated_at)
                VALUES ('groq', ?, ?, 1, 'ui', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """,
                (f"Groq {idx}", key),
            )

    settings = Settings(db_path=tmp_path / "transcribe.db", whisper_mode="auto", local_whisper_model="base.en")
    memory = ContextMemory(db=db, window_size=10)

    call_log: list[str] = []

    async def mock_audio_caller(api_key: str, wav_bytes: bytes, model: str, filename: str) -> str:
        call_log.append(api_key)
        if api_key == "gsk-test-1":
            raise QuotaExceededError("HTTP 429 on Groq #1")
        if api_key == "gsk-test-2" and len(call_log) == 2:
            return "Hello from Groq Whisper key 2"
        raise QuotaExceededError("HTTP 429 on Groq #2")

    router = KeyRouter(db=db, settings=settings, audio_caller=mock_audio_caller)
    transcriber = TranscriberService(
        key_router=router,
        context_memory=memory,
        settings=settings,
        local_transcribe_fn=lambda wav: "Fallback from local faster-whisper",
    )

    wav = _make_sample_wav()

    # Chunk 1: gsk-test-1 hits 429 -> immediately fails over to gsk-test-2
    res1 = await transcriber.process_and_publish("s1", "Other", wav)
    assert res1["skipped_empty"] is False
    assert res1["transcription"]["source"] == "groq"
    assert res1["transcription"]["model"] == "whisper-large-v3-turbo"
    assert res1["turn"]["speaker"] == "Other"
    assert res1["turn"]["content"] == "Hello from Groq Whisper key 2"

    # Chunk 2: gsk-test-1 is on 65s cooldown; gsk-test-2 also hits 429 -> falls back to local faster-whisper
    res2 = await transcriber.process_and_publish("s1", "You", wav)
    assert res2["transcription"]["source"] == "faster-whisper"
    assert res2["transcription"]["model"] == "base.en"
    assert res2["transcription"]["fallback_used"] is True
    assert res2["turn"]["speaker"] == "You"
    assert res2["turn"]["content"] == "Fallback from local faster-whisper"

    turns = memory.get_recent_turns("s1")
    assert [t.speaker for t in turns] == ["Other", "You"]
    db.close()


@pytest.mark.asyncio
async def test_screen_capture_multimodal_gemini_and_rapidocr_groq_failover(tmp_path: Path) -> None:
    db = Database(tmp_path / "vision.db")
    db.init_schema()
    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO api_keys (provider, label, api_key, is_active, source, created_at, updated_at)
            VALUES ('gemini', 'Gem 1', 'AIzaGem1', 1, 'ui', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO api_keys (provider, label, api_key, is_active, source, created_at, updated_at)
            VALUES ('groq', 'Groq 1', 'gskGroq1', 1, 'ui', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """
        )

    settings = Settings(db_path=tmp_path / "vision.db", screen_quality=75)
    screen = ScreenCaptureService(
        settings=settings,
        grabber_fn=lambda monitor_idx: _make_sample_image(1920, 1080),
        ocr_fn=lambda jpeg: "Binary Search Tree O(log n)",
    )

    frame = screen.capture(session_id="vis-1")
    assert frame.width == 1280
    assert frame.height == 720
    assert frame.quality == 75
    with Image.open(io.BytesIO(frame.jpeg_bytes)) as img:
        assert img.size == (1280, 720)
        assert img.format == "JPEG"

    seen_gemini_inline = False
    seen_groq_ocr_text = ""

    async def mock_http(request: httpx.Request) -> httpx.Response:
        nonlocal seen_gemini_inline, seen_groq_ocr_text
        if "generativelanguage.googleapis.com" in str(request.url):
            body = json.loads(request.content.decode("utf-8"))
            parts = body["contents"][-1]["parts"]
            seen_gemini_inline = any(
                "inline_data" in p and p["inline_data"]["mime_type"] == "image/jpeg" for p in parts
            )
            # Force 429 on Gemini Flash & Flash-Lite to trigger Groq OCR fallback
            return httpx.Response(429, text="quota exceeded")
        if "api.groq.com" in str(request.url):
            body = json.loads(request.content.decode("utf-8"))
            seen_groq_ocr_text = body["messages"][-1]["content"]
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Use binary search tree lookup."}}]},
            )
        return httpx.Response(500, text="unexpected")

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_http)) as client:
        router = KeyRouter(db=db, settings=settings, http_client=client)
        result = await router.generate(
            [{"role": "user", "content": "What is on my screen?"}],
            image_bytes=frame.jpeg_bytes,
            ocr_fallback_fn=screen.extract_text_from_jpeg,
        )

    assert seen_gemini_inline is True
    assert "[Screen Context (RapidOCR)]:" in seen_groq_ocr_text
    assert "Binary Search Tree O(log n)" in seen_groq_ocr_text
    assert result.provider == "groq"
    assert result.text == "Use binary search tree lookup."
    db.close()


def test_websocket_streaming_audio_screen_and_assist(tmp_path: Path) -> None:
    db_file = tmp_path / "ws_test.db"
    settings = Settings(
        gemini_api_keys=["AIzaWsMock1"],
        groq_api_keys=["gskWsMock1"],
        db_path=db_file,
        whisper_mode="auto",
        screen_quality=75,
    )

    async def mock_provider(tier, api_key, messages):
        last_msg = messages[-1]["content"]
        assert "[Other] Can you explain WebSockets?" in last_msg
        assert "[You] Yes, full-duplex over TCP." in last_msg
        return "Mention sticky sessions and heartbeats."

    async def mock_audio(api_key: str, wav_bytes: bytes, model: str, filename: str) -> str:
        if filename.startswith("other"):
            return "Can you explain WebSockets?"
        return "Yes, full-duplex over TCP."

    app = create_app(
        settings=settings,
        provider_caller=mock_provider,
        audio_caller=mock_audio,
        grabber_fn=lambda monitor_idx: _make_sample_image(1920, 1080),
        ocr_fn=lambda jpeg: "Diagram: Client <-> Server",
    )

    wav_b64 = base64.b64encode(_make_sample_wav()).decode("ascii")

    with TestClient(app) as client:
        with client.websocket_connect("/ws/session/ws-demo") as ws:
            connected = ws.receive_json()
            assert connected["type"] == "connected"

            # 1. Stream [Other] audio chunk over WebSocket
            ws.send_json({"type": "audio_chunk", "speaker": "Other", "audio_b64": wav_b64})
            evt1 = ws.receive_json()
            assert evt1["type"] == "transcript"
            assert evt1["turn"]["speaker"] == "Other"
            assert evt1["turn"]["content"] == "Can you explain WebSockets?"

            # 2. Stream [You] audio chunk via REST /api/audio/ingest -> pushed over WebSocket
            ingest_resp = client.post(
                "/api/audio/ingest",
                json={"session_id": "ws-demo", "speaker": "You", "audio_base64": wav_b64},
            )
            assert ingest_resp.status_code == 200
            evt2 = ws.receive_json()
            assert evt2["type"] == "transcript"
            assert evt2["turn"]["speaker"] == "You"
            assert evt2["turn"]["content"] == "Yes, full-duplex over TCP."

            # 3. Trigger /api/capture/screen via REST -> pushed over WebSocket
            cap_resp = client.post(
                "/api/capture/screen",
                json={"session_id": "ws-demo", "run_ocr": True},
            )
            assert cap_resp.status_code == 200
            cap_data = cap_resp.json()
            assert cap_data["width"] == 1280
            assert cap_data["height"] == 720
            assert cap_data["quality"] == 75
            assert cap_data["ocr_text"] == "Diagram: Client <-> Server"

            evt3 = ws.receive_json()
            assert evt3["type"] == "screen_captured"
            assert evt3["width"] == 1280
            assert evt3["height"] == 720

            # 4. Trigger assist over WebSocket -> streams tokens & broadcasts ai_response
            ws.send_json({"type": "assist", "include_screen": True})
            stream_start = ws.receive_json()
            assert stream_start["type"] == "ai_stream_start"

            streamed_tokens: list[str] = []
            evt4 = None
            while True:
                msg = ws.receive_json()
                if msg["type"] == "ai_token":
                    streamed_tokens.append(msg["token"])
                elif msg["type"] == "ai_response":
                    evt4 = msg
                    break

            assert "".join(streamed_tokens).strip() == "Mention sticky sessions and heartbeats."
            assert evt4 is not None
            assert evt4["type"] == "ai_response"
            assert evt4["turn"]["speaker"] == "AI"
            assert evt4["turn"]["content"] == "Mention sticky sessions and heartbeats."
            assert evt4["routing"]["used_screen_frame"] is True

        turns_resp = client.get("/api/sessions/ws-demo/turns")
        assert turns_resp.status_code == 200
        assert turns_resp.json()["total_turns"] == 3


def test_real_imports_and_rapidocr_pipeline() -> None:
    import faster_whisper  # noqa: F401
    import mss  # noqa: F401
    import pyaudiowpatch  # noqa: F401

    assert compute_pcm16_rms(b"\x00\x00" * 100) == 0.0
    screen = ScreenCaptureService(Settings(), grabber_fn=lambda _: _make_sample_image(800, 600, "IVHACKER"))
    frame = screen.capture(run_ocr=True)
    assert frame.width == 1280
    assert frame.height == 720
    assert frame.ocr_text is not None
