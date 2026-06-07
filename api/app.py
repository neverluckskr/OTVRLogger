import asyncio
import hashlib
import hmac
import json
from datetime import date, datetime
from urllib.parse import parse_qs
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from config import BOT_TOKEN, BOT_TOKENS, ADMIN_ID, CORS_ORIGINS
from db.database import (
    init_db, get_chats, get_messages, get_messages_since,
    get_last_message_id, get_chat_analytics, get_online_analytics,
    get_all_text_messages, validate_api_token, get_edits_for_chat,
    get_session, search_messages_db, get_peer_access_hash, admin_get_users,
    delete_chat, set_chat_pin,
)
from api.media import thumb_path, download_thumb, get_or_download_full, download_avatar, cleanup_loop
from api.auth import router as auth_router
from services.ai import get_ai_analysis

def verify_init_data_tokens(init_data: str, tokens: list[str]) -> int | None:
    try:
        params = {k: v[0] for k, v in parse_qs(init_data, keep_blank_values=True).items()}
        received_hash = params.pop("hash", None)
        if not received_hash:
            return None
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        for token in tokens:
            secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
            expected = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(expected, received_hash):
                return json.loads(params.get("user", "{}")).get("id")
        return None
    except Exception:
        return None

async def _get_all_tokens() -> list[str]:
    tokens = list(BOT_TOKENS or [BOT_TOKEN])
    try:
        from db.database import get_mirror_tokens
        mirrors = await get_mirror_tokens()
        for m in mirrors:
            if m["token"] not in tokens:
                tokens.append(m["token"])
    except Exception:
        pass
    return tokens

def verify_init_data(init_data: str) -> int | None:
    try:
        params = {k: v[0] for k, v in parse_qs(init_data, keep_blank_values=True).items()}
        received_hash = params.pop("hash", None)
        if not received_hash:
            return None
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        tokens = BOT_TOKENS or [BOT_TOKEN]
        for token in tokens:
            secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
            expected = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(expected, received_hash):
                return json.loads(params.get("user", "{}")).get("id")
        return None
    except Exception:
        return None

async def get_user_id(
    init_data: str = Query(default=""),
    authorization: str = Header(default=""),
) -> int:
    if authorization.startswith("Bearer "):
        user_id = await validate_api_token(authorization[7:])
        if user_id:
            return user_id
    if init_data:
        user_id = verify_init_data(init_data)
        if user_id:
            return user_id
        all_tokens = await _get_all_tokens()
        user_id = verify_init_data_tokens(init_data, all_tokens)
        if user_id:
            return user_id
    raise HTTPException(status_code=401, detail="Unauthorized")

@asynccontextmanager
async def lifespan(app):
    await init_db()
    asyncio.create_task(cleanup_loop())
    yield

app = FastAPI(lifespan=lifespan)
app.include_router(auth_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Init-Data"],
    allow_credentials=True,
)

os.makedirs("static/avatars", exist_ok=True)
os.makedirs("static/media", exist_ok=True)

@app.get("/auth")
async def serve_auth():
    return FileResponse("static/auth.html", media_type="text/html")

@app.get("/api/avatars/{owner_id}/{peer_id}")
async def api_avatar(owner_id: int, peer_id: int, user_id: int = Depends(get_user_id)):
    if user_id != owner_id:
        raise HTTPException(status_code=403)
    p = Path(f"static/avatars/{owner_id}_{peer_id}.jpg")
    if not p.exists():
        session_str, access_hash = await asyncio.gather(
            get_session(user_id),
            get_peer_access_hash(user_id, peer_id),
        )
        if not session_str:
            raise HTTPException(404)
        p = await download_avatar(owner_id, peer_id, session_str, access_hash)
        if not p:
            raise HTTPException(404)
    return FileResponse(str(p), media_type="image/jpeg")

@app.get("/api/chats")
async def api_chats(user_id: int = Depends(get_user_id)):
    return await get_chats(user_id)

@app.delete("/api/chats/{chat_id}")
async def api_delete_chat(chat_id: int, user_id: int = Depends(get_user_id)):
    await delete_chat(user_id, chat_id)
    return {"ok": True}

@app.put("/api/chats/{chat_id}/pin")
async def api_pin_chat(chat_id: int, pinned: bool = Query(...), user_id: int = Depends(get_user_id)):
    await set_chat_pin(user_id, chat_id, pinned)
    return {"ok": True}

@app.get("/api/chats/{chat_id}/messages")
async def api_messages(chat_id: int, limit: int = 500, offset: int = 0, user_id: int = Depends(get_user_id)):
    limit = max(1, min(limit, 1000))
    msgs = await get_messages(user_id, chat_id, limit, offset)
    return {"messages": msgs, "has_more": len(msgs) == limit}

@app.get("/api/chats/{chat_id}/analytics")
async def api_analytics(chat_id: int, user_id: int = Depends(get_user_id)):
    return await get_chat_analytics(user_id, chat_id)

@app.get("/api/users/{peer_id}/online")
async def api_online(peer_id: int, user_id: int = Depends(get_user_id)):
    return await get_online_analytics(user_id, peer_id)

@app.get("/api/chats/{chat_id}/edits")
async def api_edits(chat_id: int, user_id: int = Depends(get_user_id)):
    return await get_edits_for_chat(user_id, chat_id)

@app.get("/api/chats/{chat_id}/search")
async def api_search(chat_id: int, q: str = "", user_id: int = Depends(get_user_id)):
    q = q.strip()
    if len(q) < 2:
        return []
    return await search_messages_db(user_id, chat_id, q)

@app.get("/api/media/{chat_id}/{msg_id}/thumb")
async def api_media_thumb(chat_id: int, msg_id: int, user_id: int = Depends(get_user_id)):
    p = thumb_path(user_id, chat_id, msg_id)
    if not p.exists():
        session_str, access_hash = await asyncio.gather(
            get_session(user_id),
            get_peer_access_hash(user_id, chat_id),
        )
        if not session_str:
            raise HTTPException(404)
        p = await download_thumb(user_id, chat_id, msg_id, session_str, access_hash)
        if not p:
            raise HTTPException(404)
    return FileResponse(str(p), media_type="image/jpeg")

@app.get("/api/media/{chat_id}/{msg_id}/full")
async def api_media_full(chat_id: int, msg_id: int, user_id: int = Depends(get_user_id)):
    session_str, access_hash = await asyncio.gather(
        get_session(user_id),
        get_peer_access_hash(user_id, chat_id),
    )
    if not session_str:
        raise HTTPException(404)
    path = await get_or_download_full(user_id, chat_id, msg_id, session_str, access_hash)
    if not path:
        raise HTTPException(404)
    suffix = path.suffix.lower()
    if suffix in (".mp4", ".webm", ".mov"):
        media_type = "video/mp4"
    elif suffix == ".gif":
        media_type = "image/gif"
    elif suffix == ".webp":
        media_type = "image/webp"
    elif suffix in (".ogg", ".oga", ".opus"):
        media_type = "audio/ogg; codecs=opus"
    elif suffix == ".mp3":
        media_type = "audio/mpeg"
    elif suffix in (".m4a", ".aac"):
        media_type = "audio/mp4"
    else:
        media_type = "image/jpeg"
    return FileResponse(str(path), media_type=media_type)

@app.get("/api/chats/{chat_id}/ai")
async def api_ai(chat_id: int, context: str = "", user_id: int = Depends(get_user_id)):
    analytics, all_msgs, chats = await asyncio.gather(
        get_chat_analytics(user_id, chat_id),
        get_all_text_messages(user_id, chat_id),
        get_chats(user_id),
    )
    chat_name = next((c["name"] for c in chats if c["peer_id"] == chat_id), "собеседник")
    return await get_ai_analysis(user_id, chat_id, chat_name, analytics, all_msgs, user_context=context)

@app.get("/api/admin/users")
async def api_admin_users(user_id: int = Depends(get_user_id)):
    if user_id != ADMIN_ID:
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await admin_get_users()
    return data

@app.websocket("/ws/chats/{peer_id}")
async def ws_chat(
    ws: WebSocket,
    peer_id: int,
    init_data: str = Query(default=""),
    token: str = Query(default=""),
    last_id: int = Query(default=-1),
):
    user_id = None
    if token:
        user_id = await validate_api_token(token)
    if not user_id and init_data:
        user_id = verify_init_data(init_data)
    if not user_id and init_data:
        all_tokens = await _get_all_tokens()
        user_id = verify_init_data_tokens(init_data, all_tokens)
    if not user_id:
        await ws.close(code=4001)
        return

    await ws.accept()
    if last_id < 0:
        last_id = await get_last_message_id(user_id, peer_id)

    def _json(obj):
        if isinstance(obj, (datetime, date)):
            return obj.isoformat()
        raise TypeError(f"Not serializable: {type(obj)}")

    ping_counter = 0
    try:
        while True:
            await asyncio.sleep(1)
            new_msgs = await get_messages_since(user_id, peer_id, last_id)
            if new_msgs:
                last_id = new_msgs[-1]["tg_message_id"]
                await ws.send_text(json.dumps({"messages": new_msgs}, default=_json))
            else:
                ping_counter += 1
                if ping_counter >= 25:
                    ping_counter = 0
                    await ws.send_text(json.dumps({"ping": 1}))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        import logging
        logging.getLogger("ws").error("ws_chat error peer=%s user=%s: %s", peer_id, user_id, e)
