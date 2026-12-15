import asyncio
import logging
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class DashboardEventHub:
    """In-memory WebSocket broadcast hub for real-time dashboard updates."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        """Broadcast a JSON event to all connected dashboard clients, pruning stale sockets."""
        async with self._lock:
            clients = list(self._connections)

        if not clients:
            return

        payload = {"type": event_type, "data": data}
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(payload)
            except Exception:
                logger.debug("Removing closed dashboard WebSocket client", exc_info=True)
                stale.append(ws)

        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)


_hub = DashboardEventHub()


def get_dashboard_hub() -> DashboardEventHub:
    """Return the singleton DashboardEventHub."""
    return _hub
