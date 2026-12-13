from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from config import Settings
from db import Database, seed_env_keys
from main import create_app
from services.context_memory import ContextMemory
from services.key_router import (
    COOLDOWN_SECONDS,
    KeyRouter,
    QuotaExceededError,
    TierSpec,
)


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


def _insert_key(db: Database, provider: str, label: str, api_key: str, is_active: int = 1) -> int:
    with db.connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO api_keys (
                provider, label, api_key, is_active, source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'ui', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """,
            (provider, label, api_key, is_active),
        )
        return int(cur.lastrowid)


@pytest.mark.asyncio
async def test_http_429_failover_between_two_mock_keys_preserves_last_10_turns() -> None:
    db = Database(":memory:")
    db.init_schema()
    clock = FakeClock()
    settings = Settings(db_path=Path(":memory:"))

    key1_id = _insert_key(db, "gemini", "Gemini Key 1", "AIzaMockKeyOne1111")
    key2_id = _insert_key(db, "gemini", "Gemini Key 2", "AIzaMockKeyTwo2222")

    memory = ContextMemory(db=db, window_size=10)
    session_id = "meeting-429-test"

    # Insert 12 turns; only turns 3..12 (last 10) must be injected statelessly.
    speakers = ["Other", "You", "AI"]
    for idx in range(1, 13):
        memory.add_turn(
            session_id=session_id,
            speaker=speakers[(idx - 1) % 3],  # type: ignore[arg-type]
            content=f"Turn number {idx} discussion point",
        )

    captured_prompts: list[tuple[str | None, list[dict[str, str]]]] = []

    async def mock_http_handler(request: httpx.Request) -> httpx.Response:
        api_key = request.url.params.get("key")
        body = json.loads(request.content.decode("utf-8"))
        user_text = body["contents"][0]["parts"][0]["text"]
        captured_prompts.append((api_key, [{"role": "user", "content": user_text}]))

        if api_key == "AIzaMockKeyOne1111":
            return httpx.Response(
                429,
                json={"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}},
            )
        if api_key == "AIzaMockKeyTwo2222":
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Suggested reply from key 2"}]}}]},
            )
        return httpx.Response(500, text="Unexpected key")

    transport = httpx.MockTransport(mock_http_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        router = KeyRouter(
            db=db,
            settings=settings,
            clock=clock,
            http_client=client,
        )

        messages = memory.build_stateless_messages(session_id=session_id)
        result = await router.generate(messages)

        assert result.text == "Suggested reply from key 2"
        assert result.provider == "gemini"
        assert result.tier_id == "gemini_flash"
        assert result.key_id == key2_id
        assert len(result.attempts) == 2
        assert result.attempts[0].key_id == key1_id
        assert result.attempts[0].outcome == "rate_limited"
        assert result.attempts[1].key_id == key2_id
        assert result.attempts[1].outcome == "success"

        # Verify 65-second cooldown persisted on key 1
        with db.connection() as conn:
            k1_row = conn.execute("SELECT cooldown_until FROM api_keys WHERE id = ?", (key1_id,)).fetchone()
            t1_row = conn.execute(
                "SELECT cooldown_until FROM key_tier_cooldowns WHERE key_id = ? AND tier = 'gemini_flash'",
                (key1_id,),
            ).fetchone()
        assert float(k1_row["cooldown_until"]) == pytest.approx(clock.now + COOLDOWN_SECONDS)
        assert float(t1_row["cooldown_until"]) == pytest.approx(clock.now + COOLDOWN_SECONDS)

        # Verify the last 10 turns (turns 3..12) were preserved and turns 1..2 excluded
        delivered_prompt = captured_prompts[1][1][0]["content"]
        assert "Turn number 1 discussion point" not in delivered_prompt
        assert "Turn number 2 discussion point" not in delivered_prompt
        for idx in range(3, 13):
            expected_speaker = speakers[(idx - 1) % 3]
            assert f"[{expected_speaker}] Turn number {idx} discussion point" in delivered_prompt

        # Append AI response turn and call again at +10s -> key 1 must still be skipped
        memory.add_turn(session_id, "AI", result.text, provider=result.provider, model=result.model, key_id=result.key_id)
        clock.advance(10.0)
        messages_next = memory.build_stateless_messages(session_id=session_id)
        result2 = await router.generate(messages_next)
        assert result2.key_id == key2_id
        assert len(result2.attempts) == 1  # key 1 skipped cleanly during 65s cooldown

        # Advance past 65s cooldown -> key 1 becomes eligible again
        clock.advance(60.0)
        # Make key 1 succeed now
        async def recover_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Recovered key 1"}]}}]},
            )

        router._external_http_client = httpx.AsyncClient(transport=httpx.MockTransport(recover_handler))
        try:
            result3 = await router.generate(messages_next)
        finally:
            await router._external_http_client.aclose()
        assert result3.key_id == key1_id
        assert result3.text == "Recovered key 1"

    db.close()


@pytest.mark.asyncio
async def test_round_robin_rotation_across_active_keys() -> None:
    db = Database(":memory:")
    db.init_schema()
    settings = Settings(db_path=Path(":memory:"))

    k1 = _insert_key(db, "gemini", "G1", "g-key-1")
    k2 = _insert_key(db, "gemini", "G2", "g-key-2")
    k3 = _insert_key(db, "gemini", "G3", "g-key-3")
    _insert_key(db, "gemini", "Disabled", "g-key-disabled", is_active=0)

    used_keys: list[str | None] = []

    async def caller(tier: TierSpec, api_key: str | None, messages: list[dict[str, str]]) -> str:
        used_keys.append(api_key)
        return f"ok-{api_key}"

    router = KeyRouter(db=db, settings=settings, provider_caller=caller)
    for _ in range(6):
        await router.generate([{"role": "user", "content": "hi"}])

    assert used_keys == ["g-key-1", "g-key-2", "g-key-3", "g-key-1", "g-key-2", "g-key-3"]
    assert k1 < k2 < k3
    db.close()


@pytest.mark.asyncio
async def test_full_tier_fallback_chain_to_ollama() -> None:
    db = Database(":memory:")
    db.init_schema()
    settings = Settings(db_path=Path(":memory:"), ollama_model="llama3.2")

    _insert_key(db, "gemini", "G1", "gem-1")
    _insert_key(db, "groq", "Q1", "groq-1")

    called_tiers: list[str] = []

    async def caller(tier: TierSpec, api_key: str | None, messages: list[dict[str, str]]) -> str:
        called_tiers.append(tier.tier_id)
        if tier.provider in ("gemini", "groq"):
            raise QuotaExceededError(f"429 on {tier.tier_id}")
        return "local-ollama-reply"

    router = KeyRouter(db=db, settings=settings, provider_caller=caller)
    result = await router.generate([{"role": "user", "content": "help"}])

    assert called_tiers == [
        "gemini_flash",
        "gemini_flash_lite",
        "groq_llama_3_3_70b",
        "ollama_local",
    ]
    assert result.tier_id == "ollama_local"
    assert result.provider == "ollama"
    assert result.text == "local-ollama-reply"
    db.close()


@pytest.mark.asyncio
async def test_api_keys_crud_env_seed_and_assist_endpoint(tmp_path: Path) -> None:
    db_file = tmp_path / "test_ivhacker.db"
    settings = Settings(
        gemini_api_keys=["env-gem-1111", "env-gem-2222"],
        groq_api_keys=["env-groq-3333"],
        db_path=db_file,
    )

    async def mock_caller(tier: TierSpec, api_key: str | None, messages: list[dict[str, str]]) -> str:
        if api_key == "env-gem-1111":
            raise QuotaExceededError("HTTP 429 simulated")
        return f"reply-via-{tier.display_name}"

    app = create_app(settings=settings, provider_caller=mock_caller)
    # Seed idempotency check
    assert seed_env_keys(app.state.db, settings) == 0

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # List seeded keys (must be masked)
        resp = await client.get("/api/keys")
        assert resp.status_code == 200
        keys = resp.json()
        assert len(keys) == 3
        assert all("env-gem-1111" not in json.dumps(k) for k in keys)

        # Create a UI key
        create_resp = await client.post(
            "/api/keys",
            json={"provider": "groq", "api_key": "gsk_ui_custom_9999", "label": "UI Groq"},
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        assert created["masked_key"] == "gsk_...9999"
        assert created["source"] == "ui"

        # Disable key
        patch_resp = await client.patch(f"/api/keys/{created['id']}", json={"is_active": False})
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_active"] is False

        # Delete key
        del_resp = await client.delete(f"/api/keys/{created['id']}")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True

        # Add turns and run stateless /assist with failover
        await client.post("/api/sessions/demo/turns", json={"speaker": "Other", "content": "Explain CAP theorem."})
        await client.post("/api/sessions/demo/turns", json={"speaker": "You", "content": "Focus on partition tolerance."})

        assist_resp = await client.post("/api/sessions/demo/assist", json={})
        assert assist_resp.status_code == 200
        data = assist_resp.json()
        assert data["turn"]["speaker"] == "AI"
        assert data["turn"]["content"] == "reply-via-Gemini Flash"
        assert len(data["routing"]["attempts"]) == 2
        assert data["routing"]["attempts"][0]["outcome"] == "rate_limited"
        assert data["routing"]["attempts"][1]["outcome"] == "success"

        # Verify /api/keys/{id}/test endpoint against mocked HTTP transport
        async def test_key_handler(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("key") == "env-gem-1111":
                return httpx.Response(200, json={"models": []})
            return httpx.Response(429, text="rate limit")

        app.state.key_router._external_http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(test_key_handler)
        )
        try:
            ok_test = await client.post(f"/api/keys/{keys[0]['id']}/test")
            assert ok_test.status_code == 200
            assert ok_test.json()["ok"] is True
            assert ok_test.json()["key"]["last_test_status"] == "ok"

            rl_test = await client.post(f"/api/keys/{keys[1]['id']}/test")
            assert rl_test.status_code == 200
            assert rl_test.json()["ok"] is False
            assert rl_test.json()["status"] == "rate_limited"
            assert rl_test.json()["key"]["cooldown_remaining_seconds"] > 0

            # Verify Tauri WebView2 CORS preflight OPTIONS succeed
            for origin in ("http://tauri.localhost", "https://tauri.localhost", "tauri://localhost"):
                for path, method in (
                    ("/api/health", "GET"),
                    ("/api/capture/screen", "POST"),
                    ("/api/audio/start", "POST"),
                ):
                    opt_resp = await client.options(
                        path,
                        headers={
                            "Origin": origin,
                            "Access-Control-Request-Method": method,
                            "Access-Control-Request-Headers": "content-type",
                        },
                    )
                    assert opt_resp.status_code == 200
                    assert opt_resp.headers.get("access-control-allow-origin") == origin
        finally:
            await app.state.key_router._external_http_client.aclose()

    app.state.db.close()
