
"""Session-bound task status updates."""
import asyncio
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from src.api.dependencies import get_web_session_service
from src.services.web_session_service import SESSION_COOKIE_NAME

router = APIRouter()
active_connections: dict[WebSocket, str] = {}


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    if origin and (
        urlsplit(origin).scheme not in {"http", "https"}
        or urlsplit(origin).netloc.lower() != websocket.headers.get("host", "").lower()
    ):
        await websocket.close(code=1008)
        return
    cookie = websocket.cookies.get(SESSION_COOKIE_NAME)
    sessions = get_web_session_service()
    if not cookie or not await asyncio.to_thread(sessions.validate_session, cookie):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    active_connections[websocket] = cookie
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=30)
            except TimeoutError:
                pass
            if not await asyncio.to_thread(sessions.validate_session, cookie):
                await websocket.close(code=1008)
                return
    except WebSocketDisconnect:
        pass
    finally:
        active_connections.pop(websocket, None)


async def broadcast_message(message_type: str, data: dict, *, owner_id: str):
    sessions = get_web_session_service()
    for connection, cookie in list(active_connections.items()):
        session = await asyncio.to_thread(sessions.validate_session, cookie)
        try:
            if session is None:
                active_connections.pop(connection, None)
                await connection.close(code=1008)
            elif session.user_id == owner_id:
                await connection.send_json({"type": message_type, "data": data})
        except (RuntimeError, OSError, WebSocketDisconnect):
            active_connections.pop(connection, None)
