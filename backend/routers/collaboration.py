from __future__ import annotations

import secrets
import sqlite3
import uuid
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from db import Database, mask_api_key, utc_now_iso
from services.context_memory import ContextMemory
from services.supabase_sync import SupabaseSyncService
from services.ws_hub import WebSocketHub

router = APIRouter(tags=["collaboration-and-workspaces"])


class HelperHintRequest(BaseModel):
    sender_name: str = Field(default="Collaborator", min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=2000)


class WorkspaceCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    owner_email: str = Field(min_length=3, max_length=160)
    owner_name: str = Field(default="Workspace Admin", max_length=80)


class WorkspaceInviteRequest(BaseModel):
    email: str = Field(min_length=3, max_length=160)
    display_name: str = Field(default="", max_length=80)
    role: Literal["Admin", "Member"] = "Member"
    actor_email: str | None = Field(default=None, max_length=160)


class WorkspaceMemberUpdateRequest(BaseModel):
    role: Literal["Admin", "Member"] | None = None
    status: Literal["invited", "active"] | None = None
    actor_email: str | None = Field(default=None, max_length=160)


def _db(request: Request) -> Database:
    return request.app.state.db


def _memory(request: Request) -> ContextMemory:
    return request.app.state.context_memory


def _ws_hub(request: Request) -> WebSocketHub:
    return request.app.state.ws_hub


def _sync(request: Request) -> SupabaseSyncService:
    return request.app.state.supabase_sync


def validate_share_token(db: Database, session_id: str, token: str | None) -> bool:
    if not token or not token.strip():
        return False
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM session_share_tokens
            WHERE session_id = ? AND token = ? AND is_active = 1
            """,
            (session_id.strip(), token.strip()),
        ).fetchone()
    return row is not None


def _require_actor(
    conn: sqlite3.Connection,
    workspace_id: str,
    actor_email: str | None,
    *,
    require_admin: bool,
) -> sqlite3.Row:
    cleaned = (actor_email or "").strip().lower()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing actor email (X-Workspace-Actor header or actor_email).",
        )
    row = conn.execute(
        """
        SELECT * FROM workspace_members
        WHERE workspace_id = ? AND lower(member_email) = ?
        """,
        (workspace_id, cleaned),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=403, detail="Actor is not a member of this workspace.")
    if require_admin and row["role"] != "Admin":
        raise HTTPException(status_code=403, detail="Admin role required for this action.")
    return row


# -----------------------------------------------------------------------------
# Real-Time Session Sharing & Helper Hints
# -----------------------------------------------------------------------------
@router.post("/api/sessions/{session_id}/share")
def create_or_get_share_link(request: Request, session_id: str) -> dict[str, object]:
    db = _db(request)
    memory = _memory(request)
    memory.ensure_session(session_id)

    with db.connection() as conn:
        existing = conn.execute(
            """
            SELECT token, created_at FROM session_share_tokens
            WHERE session_id = ? AND is_active = 1
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (session_id.strip(),),
        ).fetchone()
        if existing:
            token = str(existing["token"])
        else:
            token = secrets.token_urlsafe(18)
            conn.execute(
                """
                INSERT INTO session_share_tokens (token, session_id, is_active, created_at)
                VALUES (?, ?, 1, ?)
                """,
                (token, session_id.strip(), utc_now_iso()),
            )

    return {
        "session_id": session_id.strip(),
        "token": token,
        "share_path": f"/live/{session_id.strip()}?token={token}",
        "active": True,
    }


@router.delete("/api/sessions/{session_id}/share")
def revoke_share_link(request: Request, session_id: str) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        conn.execute(
            "UPDATE session_share_tokens SET is_active = 0 WHERE session_id = ?",
            (session_id.strip(),),
        )
    return {"session_id": session_id.strip(), "active": False}


@router.get("/api/live/{session_id}")
def get_live_session_view(
    request: Request,
    session_id: str,
    token: str = Query(..., min_length=6),
) -> dict[str, object]:
    db = _db(request)
    if not validate_share_token(db, session_id, token):
        raise HTTPException(status_code=403, detail="Invalid or revoked session share token.")

    details = _memory(request).get_session_details(session_id)
    if details is None:
        raise HTTPException(status_code=404, detail="Session not found")

    with db.connection() as conn:
        hint_rows = conn.execute(
            """
            SELECT id, session_id, sender_name, content, created_at
            FROM helper_hints
            WHERE session_id = ?
            ORDER BY id ASC
            """,
            (session_id.strip(),),
        ).fetchall()

    sync_status = _sync(request).status()
    return {
        "session": details["session"],
        "transcript": details["transcript"],
        "pinned_responses": details["pinned_responses"],
        "hints": [dict(r) for r in hint_rows],
        "supabase_realtime": {
            "configured": sync_status["configured"],
            "channel": f"ivhacker-live-{session_id.strip()}",
        },
    }


@router.post("/api/live/{session_id}/hint", status_code=status.HTTP_201_CREATED)
async def send_live_helper_hint(
    request: Request,
    session_id: str,
    payload: HelperHintRequest,
    token: str = Query(..., min_length=6),
) -> dict[str, object]:
    db = _db(request)
    if not validate_share_token(db, session_id, token):
        raise HTTPException(status_code=403, detail="Invalid or revoked session share token.")

    now = utc_now_iso()
    cleaned_sender = payload.sender_name.strip() or "Collaborator"
    cleaned_content = payload.content.strip()
    if not cleaned_content:
        raise HTTPException(status_code=400, detail="Hint content cannot be empty")

    with db.connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO helper_hints (session_id, sender_name, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (session_id.strip(), cleaned_sender, cleaned_content, now),
        )
        row = conn.execute(
            "SELECT id, session_id, sender_name, content, created_at FROM helper_hints WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()

    hint = dict(row)
    await _ws_hub(request).broadcast(
        session_id.strip(),
        {
            "type": "helper_hint",
            "session_id": session_id.strip(),
            "hint": hint,
        },
    )
    return hint


# -----------------------------------------------------------------------------
# Enterprise / Team Workspace Support
# -----------------------------------------------------------------------------
@router.get("/api/workspaces")
def list_workspaces(request: Request) -> list[dict[str, object]]:
    db = _db(request)
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT
                w.id,
                w.name,
                w.created_by,
                w.created_at,
                w.updated_at,
                (SELECT COUNT(*) FROM workspace_members m WHERE m.workspace_id = w.id) AS member_count,
                (SELECT COUNT(*) FROM api_keys k WHERE k.workspace_id = w.id) AS shared_key_count,
                (SELECT COUNT(*) FROM documents d WHERE d.workspace_id = w.id) AS shared_doc_count
            FROM workspaces w
            ORDER BY w.updated_at DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/workspaces", status_code=status.HTTP_201_CREATED)
def create_workspace(request: Request, payload: WorkspaceCreateRequest) -> dict[str, object]:
    db = _db(request)
    workspace_id = str(uuid.uuid4())
    owner_email = payload.owner_email.strip().lower()
    owner_name = payload.owner_name.strip() or owner_email
    now = utc_now_iso()

    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO workspaces (id, name, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (workspace_id, payload.name.strip(), owner_email, now, now),
        )
        conn.execute(
            """
            INSERT INTO workspace_members (
                workspace_id, member_email, display_name, role, status, invited_by, created_at
            ) VALUES (?, ?, ?, 'Admin', 'active', ?, ?)
            """,
            (workspace_id, owner_email, owner_name, owner_email, now),
        )

    return get_workspace_details(request, workspace_id)


@router.get("/api/workspaces/{workspace_id}")
def get_workspace_details(request: Request, workspace_id: str) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        ws_row = conn.execute("SELECT * FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        if not ws_row:
            raise HTTPException(status_code=404, detail="Workspace not found")
        members = conn.execute(
            """
            SELECT id, workspace_id, member_email, display_name, role, status, invited_by, created_at
            FROM workspace_members
            WHERE workspace_id = ?
            ORDER BY role ASC, id ASC
            """,
            (workspace_id,),
        ).fetchall()
        keys = conn.execute(
            """
            SELECT id, provider, label, api_key, is_active, request_count
            FROM api_keys
            WHERE workspace_id = ?
            ORDER BY id ASC
            """,
            (workspace_id,),
        ).fetchall()
        docs = conn.execute(
            """
            SELECT id, filename, file_type, chunk_count, char_count, is_active, created_at
            FROM documents
            WHERE workspace_id = ?
            ORDER BY id DESC
            """,
            (workspace_id,),
        ).fetchall()

    return {
        "workspace": dict(ws_row),
        "members": [dict(m) for m in members],
        "shared_keys": [
            {
                "id": int(k["id"]),
                "provider": k["provider"],
                "label": str(k["label"]),
                "masked_key": mask_api_key(str(k["api_key"])),
                "is_active": bool(k["is_active"]),
                "request_count": int(k["request_count"]),
            }
            for k in keys
        ],
        "shared_documents": [
            {
                "id": int(d["id"]),
                "filename": str(d["filename"]),
                "file_type": str(d["file_type"]),
                "chunk_count": int(d["chunk_count"]),
                "char_count": int(d["char_count"]),
                "is_active": bool(d["is_active"]),
                "created_at": str(d["created_at"]),
            }
            for d in docs
        ],
    }


@router.post("/api/workspaces/{workspace_id}/members", status_code=status.HTTP_201_CREATED)
def invite_workspace_member(
    request: Request,
    workspace_id: str,
    payload: WorkspaceInviteRequest,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    actor = payload.actor_email or x_workspace_actor
    email = payload.email.strip().lower()
    now = utc_now_iso()

    with db.connection() as conn:
        _require_actor(conn, workspace_id, actor, require_admin=True)
        try:
            cur = conn.execute(
                """
                INSERT INTO workspace_members (
                    workspace_id, member_email, display_name, role, status, invited_by, created_at
                ) VALUES (?, ?, ?, ?, 'invited', ?, ?)
                """,
                (
                    workspace_id,
                    email,
                    payload.display_name.strip() or email.split("@")[0],
                    payload.role,
                    (actor or "").strip().lower(),
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Member already exists in this workspace.")
        conn.execute("UPDATE workspaces SET updated_at = ? WHERE id = ?", (now, workspace_id))
        row = conn.execute(
            "SELECT * FROM workspace_members WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


@router.patch("/api/workspaces/{workspace_id}/members/{member_id}")
def update_workspace_member(
    request: Request,
    workspace_id: str,
    member_id: int,
    payload: WorkspaceMemberUpdateRequest,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    actor = payload.actor_email or x_workspace_actor
    now = utc_now_iso()

    with db.connection() as conn:
        _require_actor(conn, workspace_id, actor, require_admin=True)
        existing = conn.execute(
            "SELECT * FROM workspace_members WHERE id = ? AND workspace_id = ?",
            (member_id, workspace_id),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Workspace member not found")

        new_role = payload.role if payload.role is not None else str(existing["role"])
        new_status = payload.status if payload.status is not None else str(existing["status"])

        if existing["role"] == "Admin" and new_role != "Admin":
            admin_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM workspace_members WHERE workspace_id = ? AND role = 'Admin'",
                    (workspace_id,),
                ).fetchone()[0]
            )
            if admin_count <= 1:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot demote the last Admin of a workspace.",
                )

        conn.execute(
            "UPDATE workspace_members SET role = ?, status = ? WHERE id = ?",
            (new_role, new_status, member_id),
        )
        conn.execute("UPDATE workspaces SET updated_at = ? WHERE id = ?", (now, workspace_id))
        updated = conn.execute("SELECT * FROM workspace_members WHERE id = ?", (member_id,)).fetchone()
    return dict(updated)


@router.delete("/api/workspaces/{workspace_id}/members/{member_id}")
def remove_workspace_member(
    request: Request,
    workspace_id: str,
    member_id: int,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        _require_actor(conn, workspace_id, x_workspace_actor, require_admin=True)
        existing = conn.execute(
            "SELECT * FROM workspace_members WHERE id = ? AND workspace_id = ?",
            (member_id, workspace_id),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Workspace member not found")
        if existing["role"] == "Admin":
            admin_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM workspace_members WHERE workspace_id = ? AND role = 'Admin'",
                    (workspace_id,),
                ).fetchone()[0]
            )
            if admin_count <= 1:
                raise HTTPException(status_code=400, detail="Cannot remove the last Admin.")
        conn.execute("DELETE FROM workspace_members WHERE id = ?", (member_id,))
    return {"deleted": True, "id": member_id}


@router.post("/api/workspaces/{workspace_id}/keys/{key_id}")
def attach_key_to_workspace(
    request: Request,
    workspace_id: str,
    key_id: int,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        _require_actor(conn, workspace_id, x_workspace_actor, require_admin=True)
        cur = conn.execute("UPDATE api_keys SET workspace_id = ? WHERE id = ?", (workspace_id, key_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="API key not found")
    return {"attached": True, "workspace_id": workspace_id, "key_id": key_id}


@router.delete("/api/workspaces/{workspace_id}/keys/{key_id}")
def detach_key_from_workspace(
    request: Request,
    workspace_id: str,
    key_id: int,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        _require_actor(conn, workspace_id, x_workspace_actor, require_admin=True)
        cur = conn.execute(
            "UPDATE api_keys SET workspace_id = NULL WHERE id = ? AND workspace_id = ?",
            (key_id, workspace_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Key not attached to this workspace")
    return {"detached": True, "workspace_id": workspace_id, "key_id": key_id}


@router.post("/api/workspaces/{workspace_id}/documents/{doc_id}")
def attach_doc_to_workspace(
    request: Request,
    workspace_id: str,
    doc_id: int,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        _require_actor(conn, workspace_id, x_workspace_actor, require_admin=False)
        cur = conn.execute("UPDATE documents SET workspace_id = ? WHERE id = ?", (workspace_id, doc_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Document not found")
    return {"attached": True, "workspace_id": workspace_id, "document_id": doc_id}


@router.delete("/api/workspaces/{workspace_id}/documents/{doc_id}")
def detach_doc_from_workspace(
    request: Request,
    workspace_id: str,
    doc_id: int,
    x_workspace_actor: str | None = Header(default=None),
) -> dict[str, object]:
    db = _db(request)
    with db.connection() as conn:
        _require_actor(conn, workspace_id, x_workspace_actor, require_admin=True)
        cur = conn.execute(
            "UPDATE documents SET workspace_id = NULL WHERE id = ? AND workspace_id = ?",
            (doc_id, workspace_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Document not attached to this workspace")
    return {"detached": True, "workspace_id": workspace_id, "document_id": doc_id}
