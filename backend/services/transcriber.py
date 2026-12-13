from __future__ import annotations

import asyncio
import io
import threading
from dataclasses import asdict, dataclass
from typing import Callable

from config import Settings
from services.context_memory import ContextMemory, Speaker
from services.key_router import AllProvidersFailedError, KeyRouter
from services.ws_hub import WebSocketHub

LocalTranscribeFn = Callable[[bytes], str]


@dataclass(frozen=True)
class TranscriptSegment:
    speaker: Speaker
    text: str
    source: str  # "groq" | "faster-whisper"
    model: str
    key_id: int | None
    key_label: str | None
    fallback_used: bool


class TranscriberService:
    """
    Streams 3-second rolling audio chunks to Groq whisper-large-v3-turbo via KeyRouter,
    automatically falling back to local faster-whisper (base.en) on rate limits or local mode.
    """

    def __init__(
        self,
        *,
        key_router: KeyRouter,
        context_memory: ContextMemory,
        settings: Settings,
        local_transcribe_fn: LocalTranscribeFn | None = None,
    ) -> None:
        self.key_router = key_router
        self.context_memory = context_memory
        self.settings = settings
        self._local_transcribe_fn = local_transcribe_fn
        self._whisper_model: object | None = None
        self._model_lock = threading.Lock()

    def _get_local_model(self) -> object:
        with self._model_lock:
            if self._whisper_model is None:
                from faster_whisper import WhisperModel

                self._whisper_model = WhisperModel(
                    self.settings.local_whisper_model,
                    device="cpu",
                    compute_type="int8",
                )
            return self._whisper_model

    def _transcribe_local_sync(self, wav_bytes: bytes) -> str:
        if self._local_transcribe_fn is not None:
            return self._local_transcribe_fn(wav_bytes).strip()

        model = self._get_local_model()
        segments, _ = model.transcribe(  # type: ignore[attr-defined]
            io.BytesIO(wav_bytes),
            beam_size=1,
            vad_filter=True,
        )
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    async def transcribe_chunk(self, wav_bytes: bytes, *, speaker: Speaker) -> TranscriptSegment:
        mode = self.settings.whisper_mode
        if mode != "local":
            try:
                res = await self.key_router.transcribe_groq(
                    wav_bytes,
                    filename=f"{speaker.lower()}_chunk.wav",
                    model="whisper-large-v3-turbo",
                )
                return TranscriptSegment(
                    speaker=speaker,
                    text=res.text.strip(),
                    source="groq",
                    model=res.model,
                    key_id=res.key_id,
                    key_label=res.key_label,
                    fallback_used=False,
                )
            except AllProvidersFailedError:
                pass

        local_text = await asyncio.to_thread(self._transcribe_local_sync, wav_bytes)
        return TranscriptSegment(
            speaker=speaker,
            text=local_text,
            source="faster-whisper",
            model=self.settings.local_whisper_model,
            key_id=None,
            key_label="local",
            fallback_used=(mode != "local"),
        )

    async def process_and_publish(
        self,
        session_id: str,
        speaker: Speaker,
        wav_bytes: bytes,
        ws_hub: WebSocketHub | None = None,
    ) -> dict[str, object]:
        segment = await self.transcribe_chunk(wav_bytes, speaker=speaker)
        if not segment.text:
            return {
                "skipped_empty": True,
                "turn": None,
                "transcription": asdict(segment),
            }

        turn = self.context_memory.add_turn(
            session_id=session_id,
            speaker=speaker,
            content=segment.text,
            provider=segment.source,
            model=segment.model,
            key_id=segment.key_id,
        )
        payload = {
            "type": "transcript",
            "session_id": session_id,
            "turn": asdict(turn),
            "transcription": asdict(segment),
        }
        if ws_hub is not None:
            await ws_hub.broadcast(session_id, payload)

        return {
            "skipped_empty": False,
            "turn": asdict(turn),
            "transcription": asdict(segment),
        }
