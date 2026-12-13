from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import Settings, load_settings
from db import Database, seed_env_keys
from routers.capture import router as capture_router
from routers.collaboration import router as collaboration_router
from routers.documents import router as documents_router
from routers.keys import router as keys_router
from routers.sessions import router as sessions_router
from routers.ws import router as ws_router
from services.audio_capture import AudioCaptureService
from services.context_memory import ContextMemory
from services.key_router import AudioCaller, KeyRouter, ProviderCaller, StreamCaller
from services.prompt_builder import PromptBuilder
from services.rag_engine import EmbedFn, RagEngine
from services.screen_capture import GrabMonitorFn, OcrFn, ScreenCaptureService
from services.supabase_sync import SupabaseSyncService
from services.transcriber import LocalTranscribeFn, TranscriberService
from services.ws_hub import WebSocketHub


def create_app(
    settings: Settings | None = None,
    *,
    db_path: str | None = None,
    provider_caller: ProviderCaller | None = None,
    stream_caller: StreamCaller | None = None,
    audio_caller: AudioCaller | None = None,
    local_transcribe_fn: LocalTranscribeFn | None = None,
    grabber_fn: GrabMonitorFn | None = None,
    ocr_fn: OcrFn | None = None,
    embed_fn: EmbedFn | None = None,
) -> FastAPI:
    resolved_settings = settings or load_settings()
    target_db_path = db_path if db_path is not None else resolved_settings.db_path
    db = Database(target_db_path)
    db.init_schema()
    seed_env_keys(db, resolved_settings)

    key_router = KeyRouter(
        db=db,
        settings=resolved_settings,
        provider_caller=provider_caller,
        stream_caller=stream_caller,
        audio_caller=audio_caller,
    )
    context_memory = ContextMemory(db=db, window_size=10)
    rag_engine = RagEngine(db=db, embed_fn=embed_fn)
    prompt_builder = PromptBuilder(context_memory=context_memory, rag_engine=rag_engine)
    ws_hub = WebSocketHub()
    transcriber = TranscriberService(
        key_router=key_router,
        context_memory=context_memory,
        settings=resolved_settings,
        local_transcribe_fn=local_transcribe_fn,
    )
    screen_capture = ScreenCaptureService(
        settings=resolved_settings,
        grabber_fn=grabber_fn,
        ocr_fn=ocr_fn,
    )
    audio_capture = AudioCaptureService(chunk_seconds=resolved_settings.audio_chunk_seconds)
    supabase_sync = SupabaseSyncService(settings=resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        app.state.audio_capture.stop()
        app.state.db.close()

    app = FastAPI(
        title="IVHacker API",
        version="0.3.0",
        description="Local-first meeting copilot API with round-robin key rotation, WASAPI audio transcription, screen OCR, sqlite-vec RAG, prompt styles, and stateless 10-turn memory.",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.db = db
    app.state.key_router = key_router
    app.state.context_memory = context_memory
    app.state.rag_engine = rag_engine
    app.state.prompt_builder = prompt_builder
    app.state.ws_hub = ws_hub
    app.state.transcriber = transcriber
    app.state.screen_capture = screen_capture
    app.state.audio_capture = audio_capture
    app.state.supabase_sync = supabase_sync

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_origin_regex=r"^(https?://(localhost|127\.0\.0\.1|tauri\.localhost)(:\d+)?|tauri://localhost)$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(keys_router)
    app.include_router(sessions_router)
    app.include_router(capture_router)
    app.include_router(documents_router)
    app.include_router(collaboration_router)
    app.include_router(ws_router)

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "ollama_base_url": resolved_settings.ollama_base_url,
            "ollama_model": resolved_settings.ollama_model,
            "whisper_mode": resolved_settings.whisper_mode,
            "screen_quality": resolved_settings.screen_quality,
            "audio_running": audio_capture.is_running,
            "supabase_configured": bool(
                resolved_settings.supabase_url and resolved_settings.supabase_anon_key
            ),
        }

    return app


app = create_app()
