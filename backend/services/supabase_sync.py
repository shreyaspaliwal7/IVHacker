from __future__ import annotations

import httpx

from config import Settings


class SupabaseSyncService:
    """
    Optional zero-cost cloud sync using Supabase Free Tier PostgREST API.
    Only activates when SUPABASE_URL and SUPABASE_ANON_KEY are configured in .env.
    """

    def __init__(self, settings: Settings, *, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._external_http_client = http_client

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.supabase_url and self.settings.supabase_anon_key)

    def status(self) -> dict[str, object]:
        return {
            "configured": self.is_configured,
            "mode": "supabase-cloud-sync" if self.is_configured else "local-sqlite-only",
            "supabase_url": self.settings.supabase_url,
        }

    async def sync_session(self, session_details: dict[str, object]) -> dict[str, object]:
        if not self.is_configured:
            return {
                "synced": False,
                "mode": "local-sqlite-only",
                "message": "SUPABASE_URL is not configured in backend/.env; running in local SQLite mode.",
            }

        session = session_details["session"]
        assert isinstance(session, dict)
        url = f"{self.settings.supabase_url.rstrip('/')}/rest/v1/ivhacker_sessions"  # type: ignore[union-attr]
        headers = {
            "apikey": self.settings.supabase_anon_key or "",
            "Authorization": f"Bearer {self.settings.supabase_anon_key or ''}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        }
        payload = {
            "id": session["id"],
            "title": session["title"],
            "active_style": session.get("active_style", "Short Bullets"),
            "analytics": session_details.get("analytics"),
            "pinned_responses": session_details.get("pinned_responses"),
            "transcript": session_details.get("transcript"),
            "updated_at": session.get("updated_at"),
        }

        if self._external_http_client is not None:
            resp = await self._external_http_client.post(url, headers=headers, json=payload)
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=payload)

        if resp.status_code >= 400:
            return {
                "synced": False,
                "mode": "supabase-cloud-sync",
                "status_code": resp.status_code,
                "message": f"Supabase sync failed (HTTP {resp.status_code}): {resp.text[:200]}",
            }
        return {
            "synced": True,
            "mode": "supabase-cloud-sync",
            "session_id": session["id"],
            "message": "Session synced to Supabase.",
        }
