"""Realtime telemetry + control over WebSocket.

- ``WS /ws/telemetry``: authenticated with the SAME JWT cookie as the REST API,
  plus an Origin check (prevents cross-site WebSocket hijacking). The server pushes
  sensor telemetry; clients can send commands (toggle actuators). Any state change
  is broadcast to every connected client.
- ``broadcaster()``: background task (started from the app lifespan) that pushes a
  telemetry frame to all clients on an interval.
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.config import ACCESS_COOKIE, settings
from app.core.security import decode_token
from app.services.sensors import hub

router = APIRouter()

# How often the server pushes a telemetry frame (seconds).
BROADCAST_INTERVAL = 2.0


class ConnectionManager:
    """Tracks connected sockets and broadcasts messages to all of them."""

    def __init__(self) -> None:
        self.active: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        async with self._lock:
            self.active.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self.active.discard(ws)

    async def broadcast(self, message: dict) -> None:
        data = json.dumps(message)
        async with self._lock:
            dead: list[WebSocket] = []
            for ws in self.active:
                try:
                    await ws.send_text(data)
                except Exception:  # noqa: BLE001 — drop sockets that fail to send
                    dead.append(ws)
            for ws in dead:
                self.active.discard(ws)

    @property
    def count(self) -> int:
        return len(self.active)


manager = ConnectionManager()


def _authorized(ws: WebSocket) -> bool:
    """Same-origin + valid JWT cookie, mirroring the REST auth."""
    origin = ws.headers.get("origin")
    allowed = settings.cors_origins_list
    if origin and allowed and "*" not in allowed and origin not in allowed:
        return False
    token = ws.cookies.get(ACCESS_COOKIE)
    return bool(token and decode_token(token))


@router.websocket("/ws/telemetry")
async def telemetry_ws(ws: WebSocket) -> None:
    if not _authorized(ws):
        await ws.close(code=1008)  # policy violation
        return

    await ws.accept()
    await manager.connect(ws)
    # Initial snapshot so the client renders immediately (not after the first tick).
    await ws.send_text(json.dumps({
        "type": "snapshot",
        "telemetry": hub.read(),
        "actuators": hub.actuator_state(),
    }))

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                continue

            kind = msg.get("type")
            if kind == "command":
                name = msg.get("target")
                action = msg.get("action")
                if action in ("on", "off", "toggle") and name in hub.actuators:
                    new_state = (not hub.actuators[name]) if action == "toggle" else (action == "on")
                    hub.set_actuator(name, new_state)
                    # Reflect the change to everyone.
                    await manager.broadcast({"type": "actuators", "actuators": hub.actuator_state()})
            elif kind == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 — never let one socket crash the handler
        pass
    finally:
        await manager.disconnect(ws)


async def broadcaster() -> None:
    """Background task: push telemetry to all clients on an interval."""
    while True:
        await asyncio.sleep(BROADCAST_INTERVAL)
        if manager.count:
            await manager.broadcast({
                "type": "telemetry",
                "telemetry": hub.read(),
                "actuators": hub.actuator_state(),
            })
