from __future__ import annotations

import base64
import time
from dataclasses import asdict

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from db import Database, utc_now_iso
from routers.collaboration import validate_share_token
from services.context_memory import ContextMemory, Speaker
from services.key_router import AllProvidersFailedError, KeyRouter
from services.prompt_builder import PromptBuilder, STYLE_TEMPLATES
from services.screen_capture import ScreenCaptureService
from services.transcriber import TranscriberService
from services.ws_hub import WebSocketHub

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/session/{session_id}")
async def session_websocket(
    websocket: WebSocket,
    session_id: str,
    token: str | None = Query(default=None),
) -> None:
    ws_hub: WebSocketHub = websocket.app.state.ws_hub
    db: Database = websocket.app.state.db
    memory: ContextMemory = websocket.app.state.context_memory
    transcriber: TranscriberService = websocket.app.state.transcriber
    screen_capture: ScreenCaptureService = websocket.app.state.screen_capture
    key_router: KeyRouter = websocket.app.state.key_router
    prompt_builder: PromptBuilder = websocket.app.state.prompt_builder

    collaborator_mode = False
    if token is not None:
        if not validate_share_token(db, session_id, token):
            await websocket.close(code=4403, reason="Invalid or revoked share token")
            return
        collaborator_mode = True

    session = memory.ensure_session(session_id)
    await ws_hub.connect(session_id, websocket)

    try:
        recent = memory.get_recent_turns(session_id)
        with db.connection() as conn:
            hint_rows = conn.execute(
                "SELECT id, session_id, sender_name, content, created_at FROM helper_hints WHERE session_id = ? ORDER BY id ASC",
                (session_id.strip(),),
            ).fetchall()

        await websocket.send_json(
            {
                "type": "connected",
                "role": "collaborator" if collaborator_mode else "presenter",
                "session": session,
                "recent_turns": [asdict(t) for t in recent],
                "hints": [dict(r) for r in hint_rows],
            }
        )

        while True:
            message = await websocket.receive_json()
            msg_type = str(message.get("type", "")).strip()

            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if msg_type == "helper_hint":
                sender_name = str(message.get("sender_name", "Collaborator")).strip() or "Collaborator"
                content = str(message.get("content", "")).strip()
                if not content:
                    await websocket.send_json({"type": "error", "detail": "Hint content cannot be empty"})
                    continue
                now = utc_now_iso()
                with db.connection() as conn:
                    cur = conn.execute(
                        "INSERT INTO helper_hints (session_id, sender_name, content, created_at) VALUES (?, ?, ?, ?)",
                        (session_id.strip(), sender_name, content, now),
                    )
                    row = conn.execute(
                        "SELECT id, session_id, sender_name, content, created_at FROM helper_hints WHERE id = ?",
                        (cur.lastrowid,),
                    ).fetchone()
                await ws_hub.broadcast(
                    session_id,
                    {"type": "helper_hint", "session_id": session_id, "hint": dict(row)},
                )
                continue

            if collaborator_mode:
                await websocket.send_json(
                    {"type": "error", "detail": "Collaborator connection is read + helper_hint only"}
                )
                continue

            if msg_type == "set_style":
                raw_style = str(message.get("style", "")).strip()
                canonical = next(
                    (s for s in STYLE_TEMPLATES if s.lower() == raw_style.lower()),
                    None,
                )
                if not canonical:
                    await websocket.send_json(
                        {"type": "error", "detail": f"Unknown style: {raw_style!r}"}
                    )
                    continue
                memory.set_session_style(session_id, canonical)
                await ws_hub.broadcast(
                    session_id,
                    {"type": "style_updated", "session_id": session_id, "active_style": canonical},
                )
                continue

            if msg_type == "audio_chunk":
                raw_speaker = str(message.get("speaker", "Other"))
                speaker: Speaker = "You" if raw_speaker == "You" else "Other"
                audio_b64 = str(message.get("audio_b64", "")).strip()
                if not audio_b64:
                    await websocket.send_json({"type": "error", "detail": "Missing audio_b64"})
                    continue
                wav_bytes = base64.b64decode(audio_b64)
                result = await transcriber.process_and_publish(
                    session_id=session_id,
                    speaker=speaker,
                    wav_bytes=wav_bytes,
                    ws_hub=ws_hub,
                )
                if result["skipped_empty"]:
                    await websocket.send_json({"type": "transcript_skipped", "speaker": speaker})
                continue

            if msg_type == "capture_screen":
                monitor_index = int(message.get("monitor_index", 1))
                run_ocr = bool(message.get("run_ocr", False))
                frame = screen_capture.capture(
                    session_id=session_id,
                    monitor_index=monitor_index,
                    run_ocr=run_ocr,
                )
                await ws_hub.broadcast(
                    session_id,
                    {
                        "type": "screen_captured",
                        "session_id": session_id,
                        "width": frame.width,
                        "height": frame.height,
                        "quality": frame.quality,
                        "byte_size": len(frame.jpeg_bytes),
                        "captured_at": frame.captured_at,
                        "ocr_text": frame.ocr_text,
                    },
                )
                continue

            if msg_type == "assist":
                instruction = message.get("instruction")
                style_override = message.get("style")
                include_screen = bool(message.get("include_screen", True))
                latest_frame = screen_capture.get_latest_frame(session_id) if include_screen else None

                assembled = prompt_builder.build_prompt(
                    session_id=session_id,
                    style_name=style_override,
                    current_question=instruction,
                    has_screen_context=latest_frame is not None,
                    screen_ocr_hint=latest_frame.ocr_text if latest_frame else None,
                )

                await ws_hub.broadcast(
                    session_id,
                    {
                        "type": "ai_stream_start",
                        "session_id": session_id,
                        "style": assembled.style_name,
                        "rag_chunks_count": len(assembled.rag_chunks),
                        "rag_retrieval_ms": assembled.rag_retrieval_ms,
                    },
                )

                t0 = time.perf_counter()
                final_result = None
                try:
                    async for chunk in key_router.generate_stream(
                        assembled.messages,
                        image_bytes=latest_frame.jpeg_bytes if latest_frame else None,
                        ocr_fallback_fn=screen_capture.extract_text_from_jpeg if latest_frame else None,
                    ):
                        if chunk.token:
                            await ws_hub.broadcast(
                                session_id,
                                {
                                    "type": "ai_token",
                                    "session_id": session_id,
                                    "token": chunk.token,
                                },
                            )
                        if chunk.done and chunk.result is not None:
                            final_result = chunk.result
                except AllProvidersFailedError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    continue

                if final_result is None:
                    await websocket.send_json({"type": "error", "detail": "Empty stream completion"})
                    continue

                latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000.0)))
                saved_turn = memory.add_turn(
                    session_id=session_id,
                    speaker="AI",
                    content=final_result.text,
                    provider=final_result.provider,
                    model=final_result.model,
                    key_id=final_result.key_id,
                    latency_ms=latency_ms,
                )
                await ws_hub.broadcast(
                    session_id,
                    {
                        "type": "ai_response",
                        "session_id": session_id,
                        "turn": asdict(saved_turn),
                        "style": assembled.style_name,
                        "latency_ms": latency_ms,
                        "rag_retrieval_ms": assembled.rag_retrieval_ms,
                        "rag_chunks": [asdict(c) for c in assembled.rag_chunks],
                        "routing": {
                            "tier_id": final_result.tier_id,
                            "tier_display_name": final_result.tier_display_name,
                            "provider": final_result.provider,
                            "model": final_result.model,
                            "key_label": final_result.key_label,
                            "used_screen_frame": latest_frame is not None,
                        },
                    },
                )
                continue

            await websocket.send_json({"type": "error", "detail": f"Unknown message type: {msg_type}"})
    except WebSocketDisconnect:
        await ws_hub.disconnect(session_id, websocket)
    except Exception:
        await ws_hub.disconnect(session_id, websocket)
