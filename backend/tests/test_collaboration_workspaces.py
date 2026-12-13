from __future__ import annotations

import hashlib
import math
from pathlib import Path

from fastapi.testclient import TestClient

from config import Settings
from db import EMBEDDING_DIM
from main import create_app


def _deterministic_embed(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for text in texts:
        vec = [0.0] * EMBEDDING_DIM
        for tok in text.lower().split():
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:2], "big") % EMBEDDING_DIM
            vec[idx] += 1.0 if (digest[2] % 2 == 0) else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


def test_realtime_session_sharing_and_silent_helper_hints(tmp_path: Path) -> None:
    db_file = tmp_path / "live_share.db"
    settings = Settings(gemini_api_keys=["AIzaShareMock1"], db_path=db_file)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        session_id = "live-collab-1"
        client.post("/api/sessions", json={"id": session_id, "title": "System Design Panel"})
        client.post(
            f"/api/sessions/{session_id}/turns",
            json={"speaker": "Other", "content": "How would you shard a 10TB Postgres table?"},
        )

        # Generate shareable URL
        share_resp = client.post(f"/api/sessions/{session_id}/share")
        assert share_resp.status_code == 200
        share = share_resp.json()
        token = share["token"]
        assert share["share_path"] == f"/live/{session_id}?token={token}"

        # Invalid token rejected
        bad_live = client.get(f"/api/live/{session_id}?token=wrong-token-123")
        assert bad_live.status_code == 403

        # Valid token loads snapshot
        live_resp = client.get(f"/api/live/{session_id}?token={token}")
        assert live_resp.status_code == 200
        assert live_resp.json()["session"]["title"] == "System Design Panel"
        assert len(live_resp.json()["transcript"]) == 1

        # Presenter and collaborator connect simultaneously over WebSocket
        with client.websocket_connect(f"/ws/session/{session_id}") as presenter_ws:
            p_conn = presenter_ws.receive_json()
            assert p_conn["type"] == "connected"
            assert p_conn["role"] == "presenter"

            with client.websocket_connect(f"/ws/session/{session_id}?token={token}") as collab_ws:
                c_conn = collab_ws.receive_json()
                assert c_conn["type"] == "connected"
                assert c_conn["role"] == "collaborator"

                # Collaborator cannot execute host-only actions
                collab_ws.send_json({"type": "capture_screen"})
                err_evt = collab_ws.receive_json()
                assert err_evt["type"] == "error"

                # Collaborator sends silent helper hint via REST -> received by presenter HUD & collab WS
                hint_resp = client.post(
                    f"/api/live/{session_id}/hint?token={token}",
                    json={"sender_name": "Alex", "content": "Mention Citus consistent hashing."},
                )
                assert hint_resp.status_code == 201

                p_hint = presenter_ws.receive_json()
                c_hint = collab_ws.receive_json()
                assert p_hint["type"] == "helper_hint"
                assert p_hint["hint"]["sender_name"] == "Alex"
                assert p_hint["hint"]["content"] == "Mention Citus consistent hashing."
                assert c_hint["type"] == "helper_hint"

                # Collaborator sends silent helper hint directly over WebSocket
                collab_ws.send_json(
                    {
                        "type": "helper_hint",
                        "sender_name": "Sam",
                        "content": "Call out cross-shard join trade-offs.",
                    }
                )
                p_hint2 = presenter_ws.receive_json()
                assert p_hint2["type"] == "helper_hint"
                assert p_hint2["hint"]["sender_name"] == "Sam"

        # Revoke share link
        revoke_resp = client.delete(f"/api/sessions/{session_id}/share")
        assert revoke_resp.status_code == 200
        assert client.get(f"/api/live/{session_id}?token={token}").status_code == 403


def test_enterprise_workspaces_rbac_and_shared_resources(tmp_path: Path) -> None:
    db_file = tmp_path / "workspaces.db"
    settings = Settings(gemini_api_keys=["AIzaTeamKey1111"], db_path=db_file)
    app = create_app(settings=settings, embed_fn=_deterministic_embed)

    with TestClient(app) as client:
        # Create workspace with owner Admin
        ws_resp = client.post(
            "/api/workspaces",
            json={
                "name": "Solutions Engineering",
                "owner_email": "alice@acme.dev",
                "owner_name": "Alice",
            },
        )
        assert ws_resp.status_code == 201
        ws_data = ws_resp.json()
        ws_id = ws_data["workspace"]["id"]
        assert ws_data["members"][0]["role"] == "Admin"

        # Admin invites Bob as Member
        inv_resp = client.post(
            f"/api/workspaces/{ws_id}/members",
            headers={"X-Workspace-Actor": "alice@acme.dev"},
            json={"email": "bob@acme.dev", "display_name": "Bob", "role": "Member"},
        )
        assert inv_resp.status_code == 201
        bob_id = inv_resp.json()["id"]

        # Member (Bob) cannot invite others or share pooled keys (403)
        non_admin_invite = client.post(
            f"/api/workspaces/{ws_id}/members",
            headers={"X-Workspace-Actor": "bob@acme.dev"},
            json={"email": "charlie@acme.dev", "role": "Member"},
        )
        assert non_admin_invite.status_code == 403

        keys = client.get("/api/keys").json()
        key_id = keys[0]["id"]
        non_admin_key = client.post(
            f"/api/workspaces/{ws_id}/keys/{key_id}",
            headers={"X-Workspace-Actor": "bob@acme.dev"},
        )
        assert non_admin_key.status_code == 403

        # Admin attaches pooled API key to workspace
        admin_key = client.post(
            f"/api/workspaces/{ws_id}/keys/{key_id}",
            headers={"X-Workspace-Actor": "alice@acme.dev"},
        )
        assert admin_key.status_code == 200

        # Upload a company doc and share it as Member (allowed)
        up_doc = client.post(
            "/api/documents/upload",
            files={"file": ("playbook.txt", b"Enterprise SLA is 99.99% uptime.", "text/plain")},
        )
        assert up_doc.status_code == 201
        doc_id = up_doc.json()["id"]

        share_doc = client.post(
            f"/api/workspaces/{ws_id}/documents/{doc_id}",
            headers={"X-Workspace-Actor": "bob@acme.dev"},
        )
        assert share_doc.status_code == 200

        # Promote Bob to Admin and verify details
        promote = client.patch(
            f"/api/workspaces/{ws_id}/members/{bob_id}",
            headers={"X-Workspace-Actor": "alice@acme.dev"},
            json={"role": "Admin", "status": "active"},
        )
        assert promote.status_code == 200
        assert promote.json()["role"] == "Admin"

        details = client.get(f"/api/workspaces/{ws_id}").json()
        assert len(details["members"]) == 2
        assert len(details["shared_keys"]) == 1
        assert len(details["shared_documents"]) == 1
        assert details["shared_documents"][0]["filename"] == "playbook.txt"
