from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query
from core.ws_tickets import consume_ticket
from services.progress_hub import hub

router = APIRouter(tags=["websocket"])

CLOSE_AUTH_FAILED = 4001

@router.websocket("/ws/processing")
async def processing_websocket(websocket: WebSocket, ticket: str = Query(...)):
    await websocket.accept()
    user_id = consume_ticket(ticket)
    if not user_id:
        await websocket.close(code=CLOSE_AUTH_FAILED)
        return

    await hub.register(user_id, websocket)
    try:
        while True:
            try:
                data = await websocket.receive_json()
            except (ValueError, KeyError):
                continue
            if isinstance(data, dict) and data.get("action") == "ping":
                await websocket.send_json({"type": "pong", "timestamp": data.get("timestamp")})
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(user_id, websocket)