import asyncio
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from telethon.errors import (
    PhoneCodeInvalidError, PhoneCodeExpiredError,
    SessionPasswordNeededError, PasswordHashInvalidError,
    FloodWaitError,
)

from db.database import (
    get_auth_token_user, mark_auth_token_used,
    save_session, update_session_username, pick_api_credentials,
)
from userbot.pool import create_auth_client

router = APIRouter(prefix="/api/auth")

_pending: dict[str, dict] = {}

_rate: dict[str, list[float]] = defaultdict(list)
_RATE_LIMIT = 10
_RATE_WINDOW = 60.0

def _check_rate(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = datetime.now(timezone.utc).timestamp()
    hits = [t for t in _rate[ip] if now - t < _RATE_WINDOW]
    if len(hits) >= _RATE_LIMIT:
        raise HTTPException(429, "Слишком много запросов, подождите минуту")
    hits.append(now)
    _rate[ip] = hits

def _cleanup_old():
    now = datetime.now(timezone.utc).timestamp()
    stale = [t for t, v in _pending.items() if now - v.get("ts", 0) > 900]
    for t in stale:
        try:
            asyncio.create_task(_disconnect(t))
        except Exception:
            pass

async def _disconnect(token: str):
    v = _pending.pop(token, None)
    if v and v.get("client"):
        try:
            await v["client"].disconnect()
        except Exception:
            pass

class PhoneRequest(BaseModel):
    token: str
    phone: str

class CodeRequest(BaseModel):
    token: str
    code: str

class PasswordRequest(BaseModel):
    token: str
    password: str

@router.get("/check")
async def auth_check(token: str, request: Request):
    _check_rate(request)
    if not token or len(token) > 128 or not token.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(400, "Ссылка недействительна или истекла")
    _cleanup_old()
    auth_data = await get_auth_token_user(token)
    if not auth_data:
        raise HTTPException(400, "Ссылка недействительна или истекла")
    return {"ok": True, "user_id": auth_data["user_id"]}

@router.post("/phone")
async def auth_phone(req: PhoneRequest, request: Request):
    _check_rate(request)
    auth_data = await get_auth_token_user(req.token)
    if not auth_data:
        raise HTTPException(400, "Ссылка недействительна или истекла")
    user_id = auth_data["user_id"]

    phone = req.phone.strip().replace(" ", "").replace("-", "")
    if not phone.startswith("+") or not phone[1:].isdigit() or len(phone) < 8:
        raise HTTPException(400, "Неверный формат номера")

    if req.token in _pending:
        await _disconnect(req.token)

    creds = await pick_api_credentials()
    try:
        client = await create_auth_client(creds["api_id"], creds["api_hash"])
        result = await client.send_code_request(phone)
    except FloodWaitError as e:
        raise HTTPException(429, f"Слишком много попыток, подождите {e.seconds} секунд")
    except Exception as e:
        raise HTTPException(400, str(e))

    _pending[req.token] = {
        "user_id": user_id,
        "bot_token": auth_data.get("bot_token"),
        "client": client,
        "phone": phone,
        "phone_hash": result.phone_code_hash,
        "api_id": creds["api_id"],
        "ts": datetime.now(timezone.utc).timestamp(),
    }

    code_type = type(result.type).__name__
    if "App" in code_type:
        where = "приложение Telegram"
    elif "Sms" in code_type:
        where = "SMS"
    elif "Call" in code_type or "Flash" in code_type:
        where = "звонок"
    else:
        where = "Telegram"

    return {"ok": True, "where": where}

@router.post("/code")
async def auth_code(req: CodeRequest, request: Request):
    _check_rate(request)
    pending = _pending.get(req.token)
    if not pending:
        raise HTTPException(400, "Сессия истекла, начни заново")

    client = pending["client"]
    phone = pending["phone"]
    ph_hash = pending["phone_hash"]

    try:
        await client.sign_in(phone, req.code.strip(), phone_code_hash=ph_hash)
        return await _finalize(req.token, pending)
    except PhoneCodeInvalidError:
        raise HTTPException(400, "Неверный код")
    except PhoneCodeExpiredError:
        await _disconnect(req.token)
        raise HTTPException(400, "Код истёк, начни заново")
    except SessionPasswordNeededError:
        return {"ok": True, "needs_password": True}
    except Exception as e:
        raise HTTPException(400, str(e))

@router.post("/password")
async def auth_password(req: PasswordRequest, request: Request):
    _check_rate(request)
    pending = _pending.get(req.token)
    if not pending:
        raise HTTPException(400, "Сессия истекла, начни заново")

    try:
        await pending["client"].sign_in(password=req.password.strip())
        return await _finalize(req.token, pending)
    except PasswordHashInvalidError:
        raise HTTPException(400, "Неверный пароль")
    except Exception as e:
        raise HTTPException(400, str(e))

async def _finalize(token: str, pending: dict) -> dict:
    client = pending["client"]
    user_id = pending["user_id"]
    phone = pending["phone"]
    api_id = pending["api_id"]
    bot_token = pending.get("bot_token")

    session_str = client.session.save()
    me = await client.get_me()

    await save_session(user_id, phone, session_str, me.username, api_id=api_id)
    await mark_auth_token_used(token)
    await _disconnect(token)

    try:
        from config import BOT_TOKENS, BOT_TOKEN, WEBAPP_URL
        from aiogram import Bot
        from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, WebAppInfo
        from db.database import get_mirror_tokens
        all_tokens = []
        if bot_token:
            all_tokens.append(bot_token)
        for t in (BOT_TOKENS or [BOT_TOKEN]):
            if t not in all_tokens:
                all_tokens.append(t)
        try:
            mirrors = await get_mirror_tokens()
            for m in mirrors:
                if m["token"] not in all_tokens:
                    all_tokens.append(m["token"])
        except Exception:
            pass
        main_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📱 Открыть Logger", web_app=WebAppInfo(url=WEBAPP_URL))],
                [KeyboardButton(text="⚙️ Настройки")],
            ],
            resize_keyboard=True,
            persistent=True,
        )
        for t in all_tokens:
            try:
                bot = Bot(token=t)
                try:
                    await bot.send_message(
                        user_id,
                        f"✅ <b>Аккаунт подключён!</b>\n\n"
                        f"@{me.username or me.first_name} — всё готово.\n"
                        f"Начинаю синхронизацию чатов...",
                        parse_mode="HTML",
                        reply_markup=main_kb,
                    )
                    try:
                        from db.database import save_notify_token
                        await save_notify_token(user_id, t)
                    except Exception:
                        pass
                    break
                finally:
                    await bot.session.close()
            except Exception:
                continue
    except Exception as e:
        print(f"[auth] Ошибка уведомления {user_id}: {e}")

    return {"ok": True, "username": me.username or me.first_name}
