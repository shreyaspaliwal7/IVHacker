from __future__ import annotations

import base64
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, NamedTuple

import httpx

from config import Settings
from db import Database, utc_now_iso

COOLDOWN_SECONDS = 65.0


class TierSpec(NamedTuple):
    tier_id: str
    provider: str
    display_name: str
    model: str


DEFAULT_TIERS: tuple[TierSpec, ...] = (
    TierSpec("gemini_flash", "gemini", "Gemini Flash", "gemini-2.5-flash"),
    TierSpec("gemini_flash_lite", "gemini", "Gemini Flash-Lite", "gemini-2.5-flash-lite"),
    TierSpec("groq_llama_3_3_70b", "groq", "Groq Llama-3.3-70b", "llama-3.3-70b-versatile"),
    TierSpec("ollama_local", "ollama", "Ollama", "llama3.2"),
)


class QuotaExceededError(Exception):
    """Raised when a provider returns HTTP 429 or a quota exhaustion error."""

    def __init__(self, message: str, status_code: int = 429) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProviderRequestError(Exception):
    """Raised when a provider fails with a non-quota error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AllProvidersFailedError(Exception):
    """Raised when every configured key and local fallback fails."""

    def __init__(self, attempts: list[AttemptRecord]) -> None:
        self.attempts = attempts
        summary = "; ".join(
            f"{a.tier_display_name}({a.key_label or 'local'}): {a.error}" for a in attempts
        )
        super().__init__(f"All LLM providers failed: {summary}")


@dataclass(frozen=True)
class AttemptRecord:
    tier_id: str
    tier_display_name: str
    provider: str
    model: str
    key_id: int | None
    key_label: str | None
    outcome: str  # "success" | "rate_limited" | "error"
    error: str | None = None


@dataclass(frozen=True)
class RouterResult:
    text: str
    tier_id: str
    tier_display_name: str
    provider: str
    model: str
    key_id: int | None
    key_label: str | None
    attempts: list[AttemptRecord]


@dataclass(frozen=True)
class KeyTestResult:
    ok: bool
    status: str  # "ok" | "rate_limited" | "error"
    message: str


@dataclass(frozen=True)
class AudioTranscriptionResult:
    text: str
    provider: str
    model: str
    key_id: int | None
    key_label: str | None
    attempts: list[AttemptRecord]


@dataclass(frozen=True)
class StreamChunk:
    token: str
    done: bool = False
    result: RouterResult | None = None


# Signature: (tier, api_key, messages) -> response text
ProviderCaller = Callable[[TierSpec, str | None, list[dict[str, str]]], Awaitable[str]]
# Signature: (tier, api_key, messages) -> AsyncIterator[str]
StreamCaller = Callable[[TierSpec, str | None, list[dict[str, str]]], AsyncIterator[str]]
# Signature: (api_key, wav_bytes, model, filename) -> transcript text
AudioCaller = Callable[[str, bytes, str, str], Awaitable[str]]


def is_quota_error(status_code: int | None, body_text: str = "") -> bool:
    if status_code == 429:
        return True
    lowered = body_text.lower()
    if status_code in (403, 503) and any(
        token in lowered for token in ("resource_exhausted", "quota", "rate_limit", "rate limit")
    ):
        return True
    return False


class KeyRouter:
    """
    Round-robin API key router with 65-second HTTP 429 cooldown and automatic failover:
    Gemini Flash -> Gemini Flash-Lite -> Groq Llama-3.3-70b -> local Ollama fallback.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        cooldown_seconds: float = COOLDOWN_SECONDS,
        clock: Callable[[], float] | None = None,
        provider_caller: ProviderCaller | None = None,
        stream_caller: StreamCaller | None = None,
        audio_caller: AudioCaller | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock or time.time
        self._provider_caller = provider_caller
        self._stream_caller = stream_caller
        self._audio_caller = audio_caller
        self._external_http_client = http_client
        self._rr_lock = threading.Lock()
        self._rr_cursors: dict[str, int] = {}

    def _build_tiers(self) -> list[TierSpec]:
        return [
            TierSpec("gemini_flash", "gemini", "Gemini Flash", "gemini-2.5-flash"),
            TierSpec("gemini_flash_lite", "gemini", "Gemini Flash-Lite", "gemini-2.5-flash-lite"),
            TierSpec("groq_llama_3_3_70b", "groq", "Groq Llama-3.3-70b", "llama-3.3-70b-versatile"),
            TierSpec("ollama_local", "ollama", "Ollama", self.settings.ollama_model),
        ]

    def _get_eligible_keys(self, provider: str, tier_id: str, now: float) -> list[dict[str, object]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT k.id, k.provider, k.label, k.api_key
                FROM api_keys k
                LEFT JOIN key_tier_cooldowns c
                    ON c.key_id = k.id AND c.tier = ?
                WHERE k.provider = ?
                  AND k.is_active = 1
                  AND (c.cooldown_until IS NULL OR c.cooldown_until <= ?)
                ORDER BY k.id ASC
                """,
                (tier_id, provider, now),
            ).fetchall()
            all_active = conn.execute(
                """
                SELECT id, provider, label, api_key
                FROM api_keys
                WHERE provider = ? AND is_active = 1
                ORDER BY id ASC
                """,
                (provider,),
            ).fetchall()

        eligible_ids = {int(r["id"]) for r in rows}
        all_list = [dict(r) for r in all_active]
        if not eligible_ids:
            return []

        with self._rr_lock:
            n = len(all_list)
            start = self._rr_cursors.get(tier_id, 0) % n
            ordered: list[dict[str, object]] = []
            for offset in range(n):
                candidate = all_list[(start + offset) % n]
                if int(candidate["id"]) in eligible_ids:
                    ordered.append(candidate)
            if ordered:
                first_used_idx = next(
                    idx for idx, item in enumerate(all_list) if int(item["id"]) == int(ordered[0]["id"])
                )
                self._rr_cursors[tier_id] = (first_used_idx + 1) % n
            return ordered

    def _mark_rate_limited(self, key_id: int, tier_id: str, error_msg: str) -> float:
        now = self._clock()
        cooldown_until = now + self.cooldown_seconds
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO key_tier_cooldowns (key_id, tier, cooldown_until, last_error)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key_id, tier) DO UPDATE SET
                    cooldown_until = excluded.cooldown_until,
                    last_error = excluded.last_error
                """,
                (key_id, tier_id, cooldown_until, error_msg),
            )
            conn.execute(
                """
                UPDATE api_keys
                SET cooldown_until = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (cooldown_until, error_msg, utc_now_iso(), key_id),
            )
        return cooldown_until

    def _mark_error(self, key_id: int, error_msg: str) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE api_keys SET last_error = ?, updated_at = ? WHERE id = ?",
                (error_msg, utc_now_iso(), key_id),
            )

    def _mark_success(self, key_id: int, tier_id: str) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "DELETE FROM key_tier_cooldowns WHERE key_id = ? AND tier = ?",
                (key_id, tier_id),
            )
            conn.execute(
                """
                UPDATE api_keys
                SET request_count = request_count + 1,
                    last_error = NULL,
                    cooldown_until = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (utc_now_iso(), key_id),
            )

    @staticmethod
    def _inject_ocr_context(messages: list[dict[str, str]], ocr_text: str) -> list[dict[str, str]]:
        cleaned = ocr_text.strip()
        if not cleaned:
            return messages
        updated = [dict(m) for m in messages]
        note = f"\n\n[Screen Context (RapidOCR)]:\n{cleaned}"
        for idx in range(len(updated) - 1, -1, -1):
            if updated[idx].get("role") == "user":
                updated[idx]["content"] = f"{updated[idx]['content']}{note}"
                return updated
        updated.append({"role": "user", "content": note.strip()})
        return updated

    async def generate(
        self,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
        ocr_fallback_fn: Callable[[bytes], str] | None = None,
    ) -> RouterResult:
        attempts: list[AttemptRecord] = []
        tiers = self._build_tiers()
        cached_ocr_messages: list[dict[str, str]] | None = None

        def get_text_only_messages() -> list[dict[str, str]]:
            nonlocal cached_ocr_messages
            if cached_ocr_messages is not None:
                return cached_ocr_messages
            if image_bytes is not None and ocr_fallback_fn is not None:
                ocr_text = ocr_fallback_fn(image_bytes)
                cached_ocr_messages = self._inject_ocr_context(messages, ocr_text)
            else:
                cached_ocr_messages = messages
            return cached_ocr_messages

        for tier in tiers:
            if tier.provider == "ollama":
                try:
                    text = await self._invoke_tier(tier, None, get_text_only_messages())
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            outcome="success",
                        )
                    )
                    return RouterResult(
                        text=text,
                        tier_id=tier.tier_id,
                        tier_display_name=tier.display_name,
                        provider=tier.provider,
                        model=tier.model,
                        key_id=None,
                        key_label="local",
                        attempts=attempts,
                    )
                except Exception as exc:
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            outcome="error",
                            error=str(exc),
                        )
                    )
                    continue

            candidates = self._get_eligible_keys(tier.provider, tier.tier_id, self._clock())
            tier_messages = messages if tier.provider == "gemini" else get_text_only_messages()
            tier_image = image_bytes if tier.provider == "gemini" else None

            for key_row in candidates:
                key_id = int(key_row["id"])
                key_label = str(key_row["label"] or f"{tier.provider}#{key_id}")
                api_key = str(key_row["api_key"])
                try:
                    text = await self._invoke_tier(
                        tier,
                        api_key,
                        tier_messages,
                        image_bytes=tier_image,
                        image_mime_type=image_mime_type,
                    )
                    self._mark_success(key_id, tier.tier_id)
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="success",
                        )
                    )
                    return RouterResult(
                        text=text,
                        tier_id=tier.tier_id,
                        tier_display_name=tier.display_name,
                        provider=tier.provider,
                        model=tier.model,
                        key_id=key_id,
                        key_label=key_label,
                        attempts=attempts,
                    )
                except QuotaExceededError as exc:
                    self._mark_rate_limited(key_id, tier.tier_id, str(exc))
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="rate_limited",
                            error=str(exc),
                        )
                    )
                except Exception as exc:
                    self._mark_error(key_id, str(exc))
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="error",
                            error=str(exc),
                        )
                    )

        raise AllProvidersFailedError(attempts)

    async def generate_stream(
        self,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
        ocr_fallback_fn: Callable[[bytes], str] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Streams token chunks across the round-robin failover chain."""
        attempts: list[AttemptRecord] = []
        tiers = self._build_tiers()
        cached_ocr_messages: list[dict[str, str]] | None = None

        def get_text_only_messages() -> list[dict[str, str]]:
            nonlocal cached_ocr_messages
            if cached_ocr_messages is not None:
                return cached_ocr_messages
            if image_bytes is not None and ocr_fallback_fn is not None:
                ocr_text = ocr_fallback_fn(image_bytes)
                cached_ocr_messages = self._inject_ocr_context(messages, ocr_text)
            else:
                cached_ocr_messages = messages
            return cached_ocr_messages

        for tier in tiers:
            if tier.provider == "ollama":
                emitted: list[str] = []
                try:
                    async for token in self._invoke_tier_stream(tier, None, get_text_only_messages()):
                        emitted.append(token)
                        yield StreamChunk(token=token, done=False)
                    full_text = "".join(emitted).strip()
                    if not full_text:
                        raise ProviderRequestError(f"Empty Ollama stream from {tier.model}")
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            outcome="success",
                        )
                    )
                    yield StreamChunk(
                        token="",
                        done=True,
                        result=RouterResult(
                            text=full_text,
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            attempts=attempts,
                        ),
                    )
                    return
                except Exception as exc:
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            outcome="error",
                            error=str(exc),
                        )
                    )
                    continue

            candidates = self._get_eligible_keys(tier.provider, tier.tier_id, self._clock())
            tier_messages = messages if tier.provider == "gemini" else get_text_only_messages()
            tier_image = image_bytes if tier.provider == "gemini" else None

            for key_row in candidates:
                key_id = int(key_row["id"])
                key_label = str(key_row["label"] or f"{tier.provider}#{key_id}")
                api_key = str(key_row["api_key"])
                emitted = []
                try:
                    async for token in self._invoke_tier_stream(
                        tier,
                        api_key,
                        tier_messages,
                        image_bytes=tier_image,
                        image_mime_type=image_mime_type,
                    ):
                        emitted.append(token)
                        yield StreamChunk(token=token, done=False)

                    full_text = "".join(emitted).strip()
                    if not full_text:
                        raise ProviderRequestError(f"Empty stream from {tier.model}")
                    self._mark_success(key_id, tier.tier_id)
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="success",
                        )
                    )
                    yield StreamChunk(
                        token="",
                        done=True,
                        result=RouterResult(
                            text=full_text,
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            attempts=attempts,
                        ),
                    )
                    return
                except QuotaExceededError as exc:
                    self._mark_rate_limited(key_id, tier.tier_id, str(exc))
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="rate_limited",
                            error=str(exc),
                        )
                    )
                except Exception as exc:
                    self._mark_error(key_id, str(exc))
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="error",
                            error=str(exc),
                        )
                    )

        raise AllProvidersFailedError(attempts)

    async def _invoke_tier_stream(
        self,
        tier: TierSpec,
        api_key: str | None,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> AsyncIterator[str]:
        if self._stream_caller is not None:
            async for chunk in self._stream_caller(tier, api_key, messages):
                if chunk:
                    yield chunk
            return

        if self._provider_caller is not None:
            text = await self._provider_caller(tier, api_key, messages)
            for piece in re.findall(r"\S+\s*", text):
                yield piece
            return

        if self._external_http_client is not None:
            async for chunk in self._http_stream_tier(
                self._external_http_client,
                tier,
                api_key,
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            ):
                yield chunk
            return

        async with httpx.AsyncClient(timeout=45.0) as client:
            async for chunk in self._http_stream_tier(
                client,
                tier,
                api_key,
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            ):
                yield chunk

    async def _http_stream_tier(
        self,
        client: httpx.AsyncClient,
        tier: TierSpec,
        api_key: str | None,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> AsyncIterator[str]:
        if tier.provider == "gemini":
            payload = self._build_gemini_payload(
                messages, image_bytes=image_bytes, image_mime_type=image_mime_type
            )
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{tier.model}:streamGenerateContent"
            async with client.stream(
                "POST", url, params={"key": api_key or "", "alt": "sse"}, json=payload
            ) as resp:
                if is_quota_error(resp.status_code):
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {tier.model}", resp.status_code)
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderRequestError(
                        f"HTTP {resp.status_code} on {tier.model}: {body[:240]}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    data = json.loads(raw)
                    for cand in data.get("candidates") or []:
                        for part in cand.get("content", {}).get("parts", []):
                            txt = part.get("text", "")
                            if txt:
                                yield txt
            return

        if tier.provider == "groq":
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {"Authorization": f"Bearer {api_key or ''}"}
            payload = {"model": tier.model, "messages": messages, "temperature": 0.3, "stream": True}
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if is_quota_error(resp.status_code):
                    await resp.aread()
                    raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {tier.model}", resp.status_code)
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderRequestError(
                        f"HTTP {resp.status_code} on {tier.model}: {body[:240]}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    data = json.loads(raw)
                    for choice in data.get("choices") or []:
                        delta = choice.get("delta", {}).get("content", "")
                        if delta:
                            yield str(delta)
            return

        if tier.provider == "ollama":
            url = f"{self.settings.ollama_base_url}/api/chat"
            payload = {"model": tier.model, "messages": messages, "stream": True}
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderRequestError(
                        f"HTTP {resp.status_code} on Ollama {tier.model}: {body[:240]}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    chunk = data.get("message", {}).get("content", "")
                    if chunk:
                        yield str(chunk)
            return

        raise ProviderRequestError(f"Unsupported provider: {tier.provider}")

    @staticmethod
    def _build_gemini_payload(
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> dict[str, object]:
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        contents: list[dict[str, object]] = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m.get("role") != "system"
        ]
        if image_bytes is not None:
            inline_part = {
                "inline_data": {
                    "mime_type": image_mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }
            }
            if contents:
                last_parts = list(contents[-1]["parts"])  # type: ignore[arg-type]
                last_parts.append(inline_part)
                contents[-1]["parts"] = last_parts
            else:
                contents.append({"role": "user", "parts": [inline_part]})
        payload: dict[str, object] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n".join(system_parts)}]}
        return payload

    async def transcribe_groq(
        self,
        wav_bytes: bytes,
        *,
        filename: str = "chunk.wav",
        model: str = "whisper-large-v3-turbo",
        language: str | None = "en",
    ) -> AudioTranscriptionResult:
        """Rotates across active Groq keys for Whisper transcription with 65s 429 cooldown."""
        tier_id = "groq_whisper"
        attempts: list[AttemptRecord] = []
        candidates = self._get_eligible_keys("groq", tier_id, self._clock())

        for key_row in candidates:
            key_id = int(key_row["id"])
            key_label = str(key_row["label"] or f"groq#{key_id}")
            api_key = str(key_row["api_key"])
            try:
                text = await self._invoke_groq_audio(
                    api_key=api_key,
                    wav_bytes=wav_bytes,
                    model=model,
                    filename=filename,
                    language=language,
                )
                self._mark_success(key_id, tier_id)
                attempts.append(
                    AttemptRecord(
                        tier_id=tier_id,
                        tier_display_name="Groq Whisper",
                        provider="groq",
                        model=model,
                        key_id=key_id,
                        key_label=key_label,
                        outcome="success",
                    )
                )
                return AudioTranscriptionResult(
                    text=text,
                    provider="groq",
                    model=model,
                    key_id=key_id,
                    key_label=key_label,
                    attempts=attempts,
                )
            except QuotaExceededError as exc:
                self._mark_rate_limited(key_id, tier_id, str(exc))
                attempts.append(
                    AttemptRecord(
                        tier_id=tier_id,
                        tier_display_name="Groq Whisper",
                        provider="groq",
                        model=model,
                        key_id=key_id,
                        key_label=key_label,
                        outcome="rate_limited",
                        error=str(exc),
                    )
                )
            except Exception as exc:
                self._mark_error(key_id, str(exc))
                attempts.append(
                    AttemptRecord(
                        tier_id=tier_id,
                        tier_display_name="Groq Whisper",
                        provider="groq",
                        model=model,
                        key_id=key_id,
                        key_label=key_label,
                        outcome="error",
                        error=str(exc),
                    )
                )

        raise AllProvidersFailedError(attempts)

    async def generate_stream(
        self,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
        ocr_fallback_fn: Callable[[bytes], str] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Streams token chunks across the round-robin failover chain."""
        attempts: list[AttemptRecord] = []
        tiers = self._build_tiers()
        cached_ocr_messages: list[dict[str, str]] | None = None

        def get_text_only_messages() -> list[dict[str, str]]:
            nonlocal cached_ocr_messages
            if cached_ocr_messages is not None:
                return cached_ocr_messages
            if image_bytes is not None and ocr_fallback_fn is not None:
                ocr_text = ocr_fallback_fn(image_bytes)
                cached_ocr_messages = self._inject_ocr_context(messages, ocr_text)
            else:
                cached_ocr_messages = messages
            return cached_ocr_messages

        for tier in tiers:
            if tier.provider == "ollama":
                emitted: list[str] = []
                try:
                    async for token in self._invoke_tier_stream(tier, None, get_text_only_messages()):
                        emitted.append(token)
                        yield StreamChunk(token=token, done=False)
                    full_text = "".join(emitted).strip()
                    if not full_text:
                        raise ProviderRequestError(f"Empty Ollama stream from {tier.model}")
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            outcome="success",
                        )
                    )
                    yield StreamChunk(
                        token="",
                        done=True,
                        result=RouterResult(
                            text=full_text,
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            attempts=attempts,
                        ),
                    )
                    return
                except Exception as exc:
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=None,
                            key_label="local",
                            outcome="error",
                            error=str(exc),
                        )
                    )
                    continue

            candidates = self._get_eligible_keys(tier.provider, tier.tier_id, self._clock())
            tier_messages = messages if tier.provider == "gemini" else get_text_only_messages()
            tier_image = image_bytes if tier.provider == "gemini" else None

            for key_row in candidates:
                key_id = int(key_row["id"])
                key_label = str(key_row["label"] or f"{tier.provider}#{key_id}")
                api_key = str(key_row["api_key"])
                emitted = []
                try:
                    async for token in self._invoke_tier_stream(
                        tier,
                        api_key,
                        tier_messages,
                        image_bytes=tier_image,
                        image_mime_type=image_mime_type,
                    ):
                        emitted.append(token)
                        yield StreamChunk(token=token, done=False)

                    full_text = "".join(emitted).strip()
                    if not full_text:
                        raise ProviderRequestError(f"Empty stream from {tier.model}")
                    self._mark_success(key_id, tier.tier_id)
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="success",
                        )
                    )
                    yield StreamChunk(
                        token="",
                        done=True,
                        result=RouterResult(
                            text=full_text,
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            attempts=attempts,
                        ),
                    )
                    return
                except QuotaExceededError as exc:
                    self._mark_rate_limited(key_id, tier.tier_id, str(exc))
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="rate_limited",
                            error=str(exc),
                        )
                    )
                except Exception as exc:
                    self._mark_error(key_id, str(exc))
                    attempts.append(
                        AttemptRecord(
                            tier_id=tier.tier_id,
                            tier_display_name=tier.display_name,
                            provider=tier.provider,
                            model=tier.model,
                            key_id=key_id,
                            key_label=key_label,
                            outcome="error",
                            error=str(exc),
                        )
                    )

        raise AllProvidersFailedError(attempts)

    async def _invoke_tier_stream(
        self,
        tier: TierSpec,
        api_key: str | None,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> AsyncIterator[str]:
        if self._stream_caller is not None:
            async for chunk in self._stream_caller(tier, api_key, messages):
                if chunk:
                    yield chunk
            return

        if self._provider_caller is not None:
            text = await self._provider_caller(tier, api_key, messages)
            for piece in re.findall(r"\S+\s*", text):
                yield piece
            return

        if self._external_http_client is not None:
            async for chunk in self._http_stream_tier(
                self._external_http_client,
                tier,
                api_key,
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            ):
                yield chunk
            return

        async with httpx.AsyncClient(timeout=45.0) as client:
            async for chunk in self._http_stream_tier(
                client,
                tier,
                api_key,
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            ):
                yield chunk

    async def _http_stream_tier(
        self,
        client: httpx.AsyncClient,
        tier: TierSpec,
        api_key: str | None,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> AsyncIterator[str]:
        if tier.provider == "gemini":
            payload = self._build_gemini_payload(
                messages, image_bytes=image_bytes, image_mime_type=image_mime_type
            )
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{tier.model}:streamGenerateContent"
            async with client.stream(
                "POST", url, params={"key": api_key or "", "alt": "sse"}, json=payload
            ) as resp:
                if is_quota_error(resp.status_code):
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {tier.model}", resp.status_code)
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderRequestError(
                        f"HTTP {resp.status_code} on {tier.model}: {body[:240]}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    data = json.loads(raw)
                    for cand in data.get("candidates") or []:
                        for part in cand.get("content", {}).get("parts", []):
                            txt = part.get("text", "")
                            if txt:
                                yield txt
            return

        if tier.provider == "groq":
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {"Authorization": f"Bearer {api_key or ''}"}
            payload = {"model": tier.model, "messages": messages, "temperature": 0.3, "stream": True}
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if is_quota_error(resp.status_code):
                    await resp.aread()
                    raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {tier.model}", resp.status_code)
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderRequestError(
                        f"HTTP {resp.status_code} on {tier.model}: {body[:240]}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    data = json.loads(raw)
                    for choice in data.get("choices") or []:
                        delta = choice.get("delta", {}).get("content", "")
                        if delta:
                            yield str(delta)
            return

        if tier.provider == "ollama":
            url = f"{self.settings.ollama_base_url}/api/chat"
            payload = {"model": tier.model, "messages": messages, "stream": True}
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise ProviderRequestError(
                        f"HTTP {resp.status_code} on Ollama {tier.model}: {body[:240]}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    chunk = data.get("message", {}).get("content", "")
                    if chunk:
                        yield str(chunk)
            return

        raise ProviderRequestError(f"Unsupported provider: {tier.provider}")

    @staticmethod
    def _build_gemini_payload(
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> dict[str, object]:
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        contents: list[dict[str, object]] = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m.get("role") != "system"
        ]
        if image_bytes is not None:
            inline_part = {
                "inline_data": {
                    "mime_type": image_mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }
            }
            if contents:
                last_parts = list(contents[-1]["parts"])  # type: ignore[arg-type]
                last_parts.append(inline_part)
                contents[-1]["parts"] = last_parts
            else:
                contents.append({"role": "user", "parts": [inline_part]})
        payload: dict[str, object] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n".join(system_parts)}]}
        return payload

    async def _invoke_groq_audio(
        self,
        *,
        api_key: str,
        wav_bytes: bytes,
        model: str,
        filename: str,
        language: str | None,
    ) -> str:
        if self._audio_caller is not None:
            return await self._audio_caller(api_key, wav_bytes, model, filename)

        if self._external_http_client is not None:
            return await self._call_groq_whisper(
                self._external_http_client, api_key, wav_bytes, model, filename, language
            )

        async with httpx.AsyncClient(timeout=30.0) as client:
            return await self._call_groq_whisper(client, api_key, wav_bytes, model, filename, language)

    async def _call_groq_whisper(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        wav_bytes: bytes,
        model: str,
        filename: str,
        language: str | None,
    ) -> str:
        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        headers = {"Authorization": f"Bearer {api_key}"}
        data: dict[str, str] = {"model": model, "response_format": "json"}
        if language:
            data["language"] = language
        files = {"file": (filename, wav_bytes, "audio/wav")}
        resp = await client.post(url, headers=headers, data=data, files=files)
        if is_quota_error(resp.status_code, resp.text):
            raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {model}", resp.status_code)
        if resp.status_code >= 400:
            raise ProviderRequestError(f"HTTP {resp.status_code} on {model}: {resp.text[:240]}", resp.status_code)
        payload = resp.json()
        return str(payload.get("text", "")).strip()

    async def _invoke_tier(
        self,
        tier: TierSpec,
        api_key: str | None,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> str:
        if self._provider_caller is not None:
            return await self._provider_caller(tier, api_key, messages)

        if self._external_http_client is not None:
            return await self._http_call_tier(
                self._external_http_client,
                tier,
                api_key,
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            )

        async with httpx.AsyncClient(timeout=30.0) as client:
            return await self._http_call_tier(
                client,
                tier,
                api_key,
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            )

    async def _http_call_tier(
        self,
        client: httpx.AsyncClient,
        tier: TierSpec,
        api_key: str | None,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> str:
        if tier.provider == "gemini":
            return await self._call_gemini(
                client,
                tier.model,
                api_key or "",
                messages,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            )
        if tier.provider == "groq":
            return await self._call_groq(client, tier.model, api_key or "", messages)
        if tier.provider == "ollama":
            return await self._call_ollama(client, tier.model, messages)
        raise ProviderRequestError(f"Unsupported provider: {tier.provider}")

    async def _call_gemini(
        self,
        client: httpx.AsyncClient,
        model: str,
        api_key: str,
        messages: list[dict[str, str]],
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
    ) -> str:
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        contents: list[dict[str, object]] = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m.get("role") != "system"
        ]
        if image_bytes is not None:
            inline_part = {
                "inline_data": {
                    "mime_type": image_mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }
            }
            if contents:
                last_parts = list(contents[-1]["parts"])  # type: ignore[arg-type]
                last_parts.append(inline_part)
                contents[-1]["parts"] = last_parts
            else:
                contents.append({"role": "user", "parts": [inline_part]})
        payload: dict[str, object] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n".join(system_parts)}]}

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = await client.post(url, params={"key": api_key}, json=payload)
        if is_quota_error(resp.status_code, resp.text):
            raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {model}", resp.status_code)
        if resp.status_code >= 400:
            raise ProviderRequestError(f"HTTP {resp.status_code} on {model}: {resp.text[:240]}", resp.status_code)

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise ProviderRequestError(f"Empty Gemini candidates from {model}")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts).strip()
        if not text:
            raise ProviderRequestError(f"Empty Gemini response text from {model}")
        return text

    async def _call_groq(
        self,
        client: httpx.AsyncClient,
        model: str,
        api_key: str,
        messages: list[dict[str, str]],
    ) -> str:
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}"}
        payload = {"model": model, "messages": messages, "temperature": 0.3}
        resp = await client.post(url, headers=headers, json=payload)
        if is_quota_error(resp.status_code, resp.text):
            raise QuotaExceededError(f"HTTP {resp.status_code} quota exceeded on {model}", resp.status_code)
        if resp.status_code >= 400:
            raise ProviderRequestError(f"HTTP {resp.status_code} on {model}: {resp.text[:240]}", resp.status_code)

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise ProviderRequestError(f"Empty Groq choices from {model}")
        text = str(choices[0].get("message", {}).get("content", "")).strip()
        if not text:
            raise ProviderRequestError(f"Empty Groq response text from {model}")
        return text

    async def _call_ollama(
        self,
        client: httpx.AsyncClient,
        model: str,
        messages: list[dict[str, str]],
    ) -> str:
        url = f"{self.settings.ollama_base_url}/api/chat"
        payload = {"model": model, "messages": messages, "stream": False}
        resp = await client.post(url, json=payload)
        if resp.status_code >= 400:
            raise ProviderRequestError(f"HTTP {resp.status_code} on Ollama {model}: {resp.text[:240]}", resp.status_code)
        data = resp.json()
        text = str(data.get("message", {}).get("content", "")).strip()
        if not text:
            raise ProviderRequestError(f"Empty Ollama response text from {model}")
        return text

    async def test_api_key(self, provider: str, api_key: str) -> KeyTestResult:
        """Validates a Gemini or Groq key using zero-token model listing endpoints."""
        cleaned = api_key.strip()
        if not cleaned:
            return KeyTestResult(ok=False, status="error", message="API key is empty")

        try:
            if self._external_http_client is not None:
                return await self._perform_key_test(self._external_http_client, provider, cleaned)
            async with httpx.AsyncClient(timeout=15.0) as client:
                return await self._perform_key_test(client, provider, cleaned)
        except Exception as exc:
            return KeyTestResult(ok=False, status="error", message=str(exc))

    async def _perform_key_test(
        self,
        client: httpx.AsyncClient,
        provider: str,
        api_key: str,
    ) -> KeyTestResult:
        if provider == "gemini":
            resp = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"key": api_key},
            )
        elif provider == "groq":
            resp = await client.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
        else:
            return KeyTestResult(ok=False, status="error", message=f"Unsupported provider: {provider}")

        if is_quota_error(resp.status_code, resp.text):
            return KeyTestResult(ok=False, status="rate_limited", message="HTTP 429: Rate limit / quota exceeded")
        if resp.status_code >= 400:
            return KeyTestResult(
                ok=False,
                status="error",
                message=f"HTTP {resp.status_code}: Key rejected by {provider}",
            )
        return KeyTestResult(ok=True, status="ok", message=f"Valid {provider} key")
