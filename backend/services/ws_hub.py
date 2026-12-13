from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from fastapi import WebSocket


class WebSocketHub:
    """Manages active WebSocket subscribers per meeting session_id."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def connect(self, session_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections[session_id].add(websocket)

    async def disconnect(self, session_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            peers = self._connections.get(session_id)
            if peers is not None:
                peers.discard(websocket)
                if not peers:
                    self._connections.pop(session_id, None)

    async def broadcast(self, session_id: str, message: dict[str, Any]) -> int:
        async with self._lock:
            targets = list(self._connections.get(session_id, ()))
        if not targets:
            return 0

        delivered = 0
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(message)
                delivered += 1
            except Exception:
                stale.append(ws)

        if stale:
            async with self._lock:
                peers = self._connections.get(session_id)
                if peers is not None:
                    for ws in stale:
                        peers.discard(ws)
                    if not peers:
                        self._connections.pop(session_id, None)
        return delivered

    def active_count(self, session_id: str) -> int:
        return len(self._connections.get(session_id, ()))
