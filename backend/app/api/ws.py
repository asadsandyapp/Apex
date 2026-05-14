"""WebSocket endpoint for real-time signal/stats updates."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..core.broadcast import broadcaster
from ..core.scanner import scanner
from ..core.signal_manager import compute_stats
from ..models.database import SessionLocal
from ..models.signal import list_active_signals
from ..utils.logger import get_logger

log = get_logger("apex.ws")

router = APIRouter()


@router.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    queue = await broadcaster.subscribe()
    log.info("WS client connected (%s)", websocket.client)

    try:
        # Send initial snapshot so the UI hydrates instantly
        async with SessionLocal() as session:
            actives = [s.to_dict() for s in await list_active_signals(session)]
        stats = await compute_stats()
        snapshot: Dict[str, Any] = {
            "event": "snapshot",
            "data": {
                "active_signals": actives,
                "stats": stats,
                "scanner": scanner.snapshot(),
            },
        }
        await websocket.send_text(json.dumps(snapshot, default=str))

        while True:
            # Race between an outbound broadcast and an inbound ping
            recv_task = asyncio.create_task(websocket.receive_text())
            send_task = asyncio.create_task(queue.get())
            done, pending = await asyncio.wait(
                {recv_task, send_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if send_task in done:
                msg = send_task.result()
                await websocket.send_text(msg)
            if recv_task in done:
                # ignore inbound payloads; presence of one means client lives
                try:
                    recv_task.result()
                except WebSocketDisconnect:
                    raise
    except WebSocketDisconnect:
        log.info("WS client disconnected")
    except Exception as exc:
        log.warning("WS error: %s", exc)
    finally:
        await broadcaster.unsubscribe(queue)
