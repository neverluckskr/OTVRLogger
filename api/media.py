import asyncio
import time
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import InputPeerUser
from config import API_ID, API_HASH

MEDIA_DIR = Path("static/media")
AVATAR_DIR = Path("static/avatars")
FULL_TTL = 300

_locks: dict[int, asyncio.Lock] = {}

PREVIEW_TYPES = {"photo", "video", "gif", "videomessage", "sticker"}

def thumb_path(owner_id: int, chat_id: int, msg_id: int) -> Path:
    return MEDIA_DIR / f"{owner_id}_{chat_id}_{msg_id}_thumb.jpg"

def _find_full(owner_id: int, chat_id: int, msg_id: int) -> Path | None:
    prefix = str(MEDIA_DIR / f"{owner_id}_{chat_id}_{msg_id}_full")
    for ext in (".jpg", ".jpeg", ".png", ".mp4", ".gif", ".webp", ".webm", ".mov", ".ogg", ".oga", ".opus", ".mp3", ".m4a"):
        p = Path(prefix + ext)
        if p.exists():
            return p
    return None

def _user_lock(owner_id: int) -> asyncio.Lock:
    if owner_id not in _locks:
        _locks[owner_id] = asyncio.Lock()
    return _locks[owner_id]

async def _make_client(session_str: str) -> TelegramClient:
    client = TelegramClient(
        StringSession(session_str), API_ID, API_HASH,
        device_model="Logger", system_version="Server",
    )
    await client.connect()
    return client

def _peer(chat_id: int, access_hash: int):
    return InputPeerUser(chat_id, access_hash)

async def download_thumb(owner_id: int, chat_id: int, msg_id: int,
                         session_str: str, access_hash: int = 0) -> Path | None:
    p = thumb_path(owner_id, chat_id, msg_id)
    if p.exists():
        return p
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    async with _user_lock(owner_id):
        if p.exists():
            return p
        client = await _make_client(session_str)
        try:
            msg = await client.get_messages(_peer(chat_id, access_hash), ids=msg_id)
            if not msg or not msg.media:
                return None
            result = await client.download_media(msg, file=str(p), thumb=-1)
            return Path(result) if result and Path(result).exists() else None
        except Exception as e:
            print(f"[media] thumb error owner={owner_id} msg={msg_id}: {e}")
            return None
        finally:
            await client.disconnect()

async def get_or_download_full(owner_id: int, chat_id: int, msg_id: int,
                                session_str: str, access_hash: int = 0) -> Path | None:
    cached = _find_full(owner_id, chat_id, msg_id)
    if cached:
        cached.touch()
        return cached

    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    save_prefix = str(MEDIA_DIR / f"{owner_id}_{chat_id}_{msg_id}_full")

    async with _user_lock(owner_id):
        cached = _find_full(owner_id, chat_id, msg_id)
        if cached:
            cached.touch()
            return cached

        client = await _make_client(session_str)
        try:
            msg = await client.get_messages(_peer(chat_id, access_hash), ids=msg_id)
            if not msg or not msg.media:
                return None
            result = await client.download_media(msg, file=save_prefix)
            return Path(result) if result else None
        except Exception as e:
            print(f"[media] full error owner={owner_id} msg={msg_id}: {e}")
            return None
        finally:
            await client.disconnect()

async def download_avatar(owner_id: int, peer_id: int, session_str: str, access_hash: int = 0) -> Path | None:
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    p = AVATAR_DIR / f"{owner_id}_{peer_id}.jpg"
    if p.exists():
        return p
    async with _user_lock(owner_id):
        if p.exists():
            return p
        client = await _make_client(session_str)
        try:
            peer = InputPeerUser(peer_id, access_hash)
            result = await client.download_profile_photo(peer, file=str(p))
            return Path(result) if result and Path(result).exists() else None
        except Exception as e:
            print(f"[avatar] error owner={owner_id} peer={peer_id}: {e}")
            return None
        finally:
            await client.disconnect()

async def cleanup_loop():
    while True:
        await asyncio.sleep(60)
        if not MEDIA_DIR.exists():
            continue
        now = time.time()
        for f in MEDIA_DIR.glob("*_full*"):
            try:
                if now - f.stat().st_mtime > FULL_TTL:
                    f.unlink(missing_ok=True)
            except Exception:
                pass
