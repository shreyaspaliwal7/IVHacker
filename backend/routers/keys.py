from __future__ import annotations

import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from db import Database, mask_api_key, utc_now_iso
from services.key_router import COOLDOWN_SECONDS, KeyRouter

router = APIRouter(prefix="/api/keys", tags=["api-keys"])


class KeyCreateRequest(BaseModel):
    provider: Literal["gemini", "groq"]
    api_key: str = Field(min_length=4, max_length=512)
    label: str = Field(default="", max_length=100)
    is_active: bool = True


class KeyUpdateRequest(BaseModel):
    is_active: bool | None = None
    label: str | None = Field(default=None, max_length=100)
    reset_cooldown: bool = False


class KeyRawTestRequest(BaseModel):
    provider: Literal["gemini", "groq"]
    api_key: str = Field(min_length=4, max_length=512)


class KeyResponse(BaseModel):
    id: int
    provider: Literal["gemini", "groq"]
    label: str
    masked_key: str
    is_active: bool
    source: Literal["ui", "env"]
    cooldown_until: float | None
    cooldown_remaining_seconds: int
    last_error: str | None
    last_test_status: str | None
    last_test_message: str | None
    last_tested_at: str | None
    request_count: int
    created_at: str
    updated_at: str


class KeyTestResponse(BaseModel):
    ok: bool
    status: str
    message: str
    key: KeyResponse | None = None


def _get_db(request: Request) -> Database:
    return request.app.state.db


def _get_router(request: Request) -> KeyRouter:
    return request.app.state.key_router


def _serialize_key(row: sqlite3.Row, now: float | None = None) -> KeyResponse:
    current = now if now is not None else time.time()
    cooldown_until = row["cooldown_until"]
    remaining = max(0, int(round(float(cooldown_until) - current))) if cooldown_until else 0
    return KeyResponse(
        id=int(row["id"]),
        provider=row["provider"],
        label=str(row["label"] or ""),
        masked_key=mask_api_key(str(row["api_key"])),
        is_active=bool(row["is_active"]),
        source=row["source"],
        cooldown_until=float(cooldown_until) if cooldown_until and remaining > 0 else None,
        cooldown_remaining_seconds=remaining,
        last_error=row["last_error"],
        last_test_status=row["last_test_status"],
        last_test_message=row["last_test_message"],
        last_tested_at=row["last_tested_at"],
        request_count=int(row["request_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


@router.get("", response_model=list[KeyResponse])
def list_keys(request: Request, provider: Literal["gemini", "groq"] | None = None) -> list[KeyResponse]:
    db = _get_db(request)
    now = time.time()
    with db.connection() as conn:
        if provider:
            rows = conn.execute(
                "SELECT * FROM api_keys WHERE provider = ? ORDER BY id ASC",
                (provider,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM api_keys ORDER BY provider ASC, id ASC").fetchall()
    return [_serialize_key(row, now=now) for row in rows]


@router.post("", response_model=KeyResponse, status_code=status.HTTP_201_CREATED)
def create_key(request: Request, payload: KeyCreateRequest) -> KeyResponse:
    db = _get_db(request)
    cleaned_key = payload.api_key.strip()
    if not cleaned_key:
        raise HTTPException(status_code=400, detail="api_key cannot be blank")

    now = utc_now_iso()
    label = payload.label.strip() or f"{payload.provider.capitalize()} Key"
    with db.connection() as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO api_keys (
                    provider, label, api_key, is_active, source, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'ui', ?, ?)
                """,
                (payload.provider, label, cleaned_key, int(payload.is_active), now, now),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"This {payload.provider} API key is already registered.",
            )
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _serialize_key(row)


@router.patch("/{key_id}", response_model=KeyResponse)
def update_key(request: Request, key_id: int, payload: KeyUpdateRequest) -> KeyResponse:
    db = _get_db(request)
    with db.connection() as conn:
        existing = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="API key not found")

        new_is_active = int(payload.is_active) if payload.is_active is not None else int(existing["is_active"])
        new_label = payload.label.strip() if payload.label is not None else str(existing["label"])
        cooldown_until = None if payload.reset_cooldown else existing["cooldown_until"]
        last_error = None if payload.reset_cooldown else existing["last_error"]
        if payload.reset_cooldown:
            conn.execute("DELETE FROM key_tier_cooldowns WHERE key_id = ?", (key_id,))

        conn.execute(
            """
            UPDATE api_keys
            SET is_active = ?, label = ?, cooldown_until = ?, last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_is_active, new_label, cooldown_until, last_error, utc_now_iso(), key_id),
        )
        updated = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    return _serialize_key(updated)


@router.delete("/{key_id}")
def delete_key(request: Request, key_id: int) -> dict[str, object]:
    db = _get_db(request)
    with db.connection() as conn:
        cur = conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="API key not found")
    return {"deleted": True, "id": key_id}


@router.post("/test", response_model=KeyTestResponse)
async def test_raw_key(request: Request, payload: KeyRawTestRequest) -> KeyTestResponse:
    key_router = _get_router(request)
    result = await key_router.test_api_key(payload.provider, payload.api_key)
    return KeyTestResponse(ok=result.ok, status=result.status, message=result.message)


@router.post("/{key_id}/test", response_model=KeyTestResponse)
async def test_saved_key(request: Request, key_id: int) -> KeyTestResponse:
    db = _get_db(request)
    key_router = _get_router(request)
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="API key not found")
        provider = str(row["provider"])
        api_key = str(row["api_key"])

    result = await key_router.test_api_key(provider, api_key)
    now_iso = utc_now_iso()

    with db.connection() as conn:
        if result.ok:
            conn.execute("DELETE FROM key_tier_cooldowns WHERE key_id = ?", (key_id,))
            conn.execute(
                """
                UPDATE api_keys
                SET last_test_status = ?, last_test_message = ?, last_tested_at = ?,
                    last_error = NULL, cooldown_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (result.status, result.message, now_iso, now_iso, key_id),
            )
        elif result.status == "rate_limited":
            cooldown_until = time.time() + COOLDOWN_SECONDS
            conn.execute(
                """
                UPDATE api_keys
                SET last_test_status = ?, last_test_message = ?, last_tested_at = ?,
                    last_error = ?, cooldown_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (result.status, result.message, now_iso, result.message, cooldown_until, now_iso, key_id),
            )
        else:
            conn.execute(
                """
                UPDATE api_keys
                SET last_test_status = ?, last_test_message = ?, last_tested_at = ?,
                    last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (result.status, result.message, now_iso, result.message, now_iso, key_id),
            )
        updated = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()

    return KeyTestResponse(
        ok=result.ok,
        status=result.status,
        message=result.message,
        key=_serialize_key(updated),
    )
