import asyncio
from datetime import datetime, timezone, timedelta

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.tl.types import User

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from config import BOT_TOKEN, BOT_TOKENS, WEBAPP_URL
from db.database import (
    init_db, upsert_chat, save_message, get_last_message_id,
    save_online_event, save_deleted_message, get_all_sessions, get_db_stats,
    get_message_text, update_message_text, save_edited_message,
    get_chat_name_and_username, find_message_by_id, get_message_info,
    update_session_username, delete_session,
)
from userbot.pool import add_client

def _dt_utc(dt) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt

_sync_semaphore = asyncio.Semaphore(2)

def _media_type(message) -> str | None:
    if not message.media:
        return None
    cls = type(message.media).__name__.replace("MessageMedia", "").lower()
    if cls == "document" and hasattr(message.media, "document") and message.media.document:
        attrs = {type(a).__name__ for a in (message.media.document.attributes or [])}
        if "DocumentAttributeSticker" in attrs:
            return "sticker"
        if "DocumentAttributeVideo" in attrs:
            return "video"
        if "DocumentAttributeAudio" in attrs:
            audio_attr = next((a for a in message.media.document.attributes if type(a).__name__ == "DocumentAttributeAudio"), None)
            return "voice" if (audio_attr and getattr(audio_attr, "voice", False)) else "audio"
        if "DocumentAttributeAnimated" in attrs:
            return "gif"
        return "document"
    return cls or "document"

import os

def _entity_name(entity) -> str:
    return " ".join(filter(None, [entity.first_name, entity.last_name])).strip() or str(entity.id)

_THUMB_TYPES = {"photo", "video", "gif", "sticker", "videomessage"}

async def _download_media_thumb(client: TelegramClient, owner_id: int, peer_id: int, message):
    media_type = _media_type(message)
    if not media_type or media_type not in _THUMB_TYPES:
        return
    os.makedirs("static/media", exist_ok=True)
    path = f"static/media/{owner_id}_{peer_id}_{message.id}_thumb.jpg"
    if os.path.exists(path):
        return
    try:
        await client.download_media(message, file=path, thumb=-1)
    except Exception as e:
        print(f"[thumb] owner={owner_id} msg={message.id}: {e}")

_unreachable: dict[int, float] = {}
_UNREACHABLE_TTL = 3600

async def _notify_owner(owner_id: int, text: str, reply_markup=None):
    import time as _time
    from db.database import get_notify_token, save_notify_token

    last_fail = _unreachable.get(owner_id)
    if last_fail and (_time.time() - last_fail) < _UNREACHABLE_TTL:
        return

    saved = None
    try:
        saved = await get_notify_token(owner_id)
    except Exception:
        pass

    if saved:
        bot = Bot(token=saved)
        try:
            await bot.send_message(
                owner_id, text, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=reply_markup,
            )
            _unreachable.pop(owner_id, None)
            return
        except Exception as e:
            pass
        finally:
            await bot.session.close()

    tokens = []
    for t in (BOT_TOKENS or [BOT_TOKEN]):
        if t and t.strip() and t != saved:
            tokens.append(t)
    try:
        from db.database import get_mirror_tokens
        mirrors = await get_mirror_tokens()
        for m in mirrors:
            if m["token"] != saved and m["token"] not in tokens:
                tokens.append(m["token"])
    except Exception:
        pass

    for token in tokens:
        bot = Bot(token=token)
        try:
            await bot.send_message(
                owner_id, text, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=reply_markup,
            )
            try:
                await save_notify_token(owner_id, token)
            except Exception:
                pass
            _unreachable.pop(owner_id, None)
            return
        except Exception as e:
            pass
            continue
        finally:
            await bot.session.close()

    _unreachable[owner_id] = _time.time()
    print(f"[{owner_id}] notify: недоступен (не нажимал /start ни в одном боте)")

async def _download_avatar(client: TelegramClient, owner_id: int, entity):
    try:
        os.makedirs("static/avatars", exist_ok=True)
        path = f"static/avatars/{owner_id}_{entity.id}.jpg"
        if not os.path.exists(path):
            await client.download_profile_photo(entity, file=path)
    except Exception:
        pass

async def _safe_iter_messages(client, entity, **kwargs):
    while True:
        try:
            async for msg in client.iter_messages(entity, **kwargs):
                yield msg
            return
        except FloodWaitError as e:
            print(f"[flood] iter_messages: ждём {e.seconds}с")
            await asyncio.sleep(e.seconds + 3)
        except ConnectionError:
            return

async def sync_recent_chats(client: TelegramClient, owner_id: int):
    async with _sync_semaphore:
        await _sync_recent_chats_inner(client, owner_id)

async def _sync_recent_chats_inner(client: TelegramClient, owner_id: int):
    if not client.is_connected():
        print(f"[{owner_id}] Синк отменён — клиент отключён")
        return
    print(f"[{owner_id}] Синхронизация...")
    synced = 0

    try:
        dialogs = await client.get_dialogs()
    except FloodWaitError as e:
        print(f"[{owner_id}] FloodWait get_dialogs: {e.seconds}с")
        await asyncio.sleep(e.seconds + 3)
        dialogs = await client.get_dialogs()

    try:
        archived = await client.get_dialogs(folder=1)
        dialogs = list(dialogs) + list(archived)
        print(f"[{owner_id}] Архивных чатов: {len(archived)}")
    except Exception as e:
        print(f"[{owner_id}] Не удалось загрузить архивные чаты: {e}")

    for dialog in dialogs:
        entity = dialog.entity
        if not isinstance(entity, User) or entity.bot:
            continue

        name = _entity_name(entity)
        dialog_dt = _dt_utc(dialog.date) if dialog.date else datetime.now(timezone.utc)
        await upsert_chat(owner_id, entity.id, name, entity.username, dialog_dt.isoformat(), getattr(entity, "access_hash", 0) or 0)
        await _download_avatar(client, owner_id, entity)

        last_id = await get_last_message_id(owner_id, entity.id)
        count = 0

        if last_id == 0:
            first_sync_cutoff = datetime.now(timezone.utc) - timedelta(days=7)
            async for msg in _safe_iter_messages(client, entity, limit=None):
                if msg.date is None:
                    continue
                if _dt_utc(msg.date) < first_sync_cutoff:
                    break
                await save_message(
                    owner_id, entity.id, msg.id, bool(msg.out),
                    "Me" if msg.out else name, msg.text, _media_type(msg),
                    _dt_utc(msg.date).isoformat()
                )
                count += 1
                if count % 100 == 0:
                    await asyncio.sleep(2)
        else:
            async for msg in _safe_iter_messages(client, entity, limit=None, min_id=last_id):
                if msg.date is None:
                    continue
                await save_message(
                    owner_id, entity.id, msg.id, bool(msg.out),
                    "Me" if msg.out else name, msg.text, _media_type(msg),
                    _dt_utc(msg.date).isoformat()
                )
                count += 1
                if count % 100 == 0:
                    await asyncio.sleep(2)

        if count:
            print(f"  [{owner_id}] {name}: +{count}")
        synced += 1
        await asyncio.sleep(2)

    print(f"[{owner_id}] Готово. Чатов: {synced}")

def setup_handlers(client: TelegramClient, owner_id: int):
    _bulk_delete_cooldown: dict[int, datetime] = {}
    BULK_DELETE_COOLDOWN_SEC = 300

    @client.on(events.NewMessage())
    async def on_new_message(event):
        if not event.is_private:
            return
        try:
            peer = await (event.get_chat() if event.out else event.get_sender())
            if not isinstance(peer, User) or peer.bot:
                return
            name = _entity_name(peer)
            dt_str = _dt_utc(event.date).isoformat()
            print(f"[{owner_id}] новое сообщение от {name} (id={peer.id}): {repr(event.text)[:60]}")
            await upsert_chat(owner_id, peer.id, name, peer.username, dt_str, getattr(peer, "access_hash", 0) or 0)
            await _download_avatar(client, owner_id, peer)
            await save_message(
                owner_id, peer.id, event.id, bool(event.out),
                "Me" if event.out else name, event.text, _media_type(event), dt_str,
            )
            asyncio.create_task(_download_media_thumb(client, owner_id, peer.id, event.message))
        except Exception as e:
            print(f"[{owner_id}] on_new_message: {e}")

    @client.on(events.MessageEdited())
    async def on_message_edited(event):
        if not event.is_private:
            return
        try:
            peer = await (event.get_chat() if event.out else event.get_sender())
            if not isinstance(peer, User) or peer.bot:
                return
            old_text = await get_message_text(owner_id, peer.id, event.id)
            new_text = event.text or ""
            if not old_text or old_text == new_text:
                return
            name = _entity_name(peer)
            dt_str = _dt_utc(event.date).isoformat()
            await save_edited_message(owner_id, peer.id, event.id, old_text, new_text, dt_str)
            await update_message_text(owner_id, peer.id, event.id, new_text)
            username = peer.username
            link = f"https://t.me/{username}" if username else ""
            who = f"{name} (@{username})" if username else name
            if event.out:
                header = f"✏️ <b>Ты изменил сообщение</b> в чате с {who}"
            else:
                header = f"✏️ <b>{who} изменил(а) сообщение</b>"
            notify = f"{header}\n\nБыло: {old_text}\nСтало: {new_text}"
            if link:
                notify += f'\n\n<a href="{link}">Перейти в чат</a>'
            await _notify_owner(owner_id, notify)
        except Exception as e:
            print(f"[{owner_id}] on_message_edited: {e}")

    @client.on(events.MessageDeleted)
    async def on_message_deleted(event):
        try:
            deleted_at = datetime.now(timezone.utc).isoformat()
            chat_id = getattr(event, "chat_id", None)
            ids = event.deleted_ids

            peer_id = chat_id
            if not peer_id:
                for msg_id in ids:
                    found = await find_message_by_id(owner_id, msg_id)
                    if found:
                        peer_id = found["chat_peer_id"]
                        break
            for msg_id in ids:
                await save_deleted_message(owner_id, peer_id, msg_id, deleted_at)

            if not peer_id:
                return

            BULK_THRESHOLD = 10
            if len(ids) > BULK_THRESHOLD:
                now = datetime.now(timezone.utc)
                last = _bulk_delete_cooldown.get(peer_id)
                if last and (now - last).total_seconds() < BULK_DELETE_COOLDOWN_SEC:
                    return
                name, username = await get_chat_name_and_username(owner_id, peer_id)
                if not name:
                    return
                _bulk_delete_cooldown[peer_id] = now
                who = f"{name} (@{username})" if username else name
                markup = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="📂 Открыть переписку", web_app=WebAppInfo(url=WEBAPP_URL))
                ]])
                await _notify_owner(
                    owner_id,
                    f"🗑 <b>Переписка удалена</b> с {who}\n\n"
                    f"<i>У нас всё сохранено — открой приложение чтобы посмотреть.</i>",
                    reply_markup=markup,
                )
                return

            for msg_id in ids:
                if chat_id:
                    info = await get_message_info(owner_id, peer_id, msg_id)
                else:
                    info = await find_message_by_id(owner_id, msg_id)
                if not info or not info.get("text"):
                    continue
                text = info["text"]
                is_outgoing = bool(info["is_outgoing"])
                name, username = await get_chat_name_and_username(owner_id, peer_id)
                who = f"{name} (@{username})" if username else name
                link = f"https://t.me/{username}" if username else ""
                if is_outgoing:
                    header = "🗑 <b>Удалено твоё сообщение</b>"
                else:
                    header = f"🗑 <b>Удалено сообщение</b> — {who}"
                notify_text = f"{header}\n\n<b>Текст:</b> {text}"
                if link:
                    notify_text += f'\n\n<a href="{link}">Перейти в чат</a>'
                await _notify_owner(owner_id, notify_text)
        except Exception as e:
            print(f"[{owner_id}] on_message_deleted: {e}")

    @client.on(events.NewMessage(pattern=r"^!status$", outgoing=True))
    async def on_status_command(event):
        from db.database import get_db_stats
        chats, msgs = await get_db_stats(owner_id)
        await event.reply(f"[{owner_id}] {chats} чатов, {msgs} сообщений")

async def catchup_sync(client: TelegramClient, owner_id: int):
    try:
        try:
            dialogs = await client.get_dialogs()
            try:
                archived = await client.get_dialogs(folder=1)
                dialogs = list(dialogs) + list(archived)
            except Exception:
                pass
        except FloodWaitError as e:
            print(f"[{owner_id}] FloodWait catchup get_dialogs: {e.seconds}с")
            await asyncio.sleep(e.seconds + 3)
            return

        for dialog in dialogs:
            entity = dialog.entity
            if not isinstance(entity, User) or entity.bot:
                continue
            last_id = await get_last_message_id(owner_id, entity.id)
            if last_id == 0:
                continue
            name = _entity_name(entity)
            count = 0
            async for msg in _safe_iter_messages(client, entity, limit=None, min_id=last_id):
                if msg.date is None:
                    continue
                await save_message(
                    owner_id, entity.id, msg.id, bool(msg.out),
                    "Me" if msg.out else name, msg.text, _media_type(msg),
                    _dt_utc(msg.date).isoformat()
                )
                count += 1
            if count:
                print(f"[{owner_id}] catchup {name}: +{count}")
                await asyncio.sleep(2)
    except Exception as e:
        print(f"[{owner_id}] catchup error: {e}")

async def periodic_catchup(client: TelegramClient, owner_id: int):
    while True:
        await asyncio.sleep(3600)
        if not client.is_connected():
            print(f"[{owner_id}] переподключение...")
            try:
                await client.connect()
            except Exception as e:
                print(f"[{owner_id}] ошибка переподключения: {e}")
                continue
        await catchup_sync(client, owner_id)

async def start_user_client(owner_id: int, session_str: str, api_id: int = 0):
    client = await add_client(owner_id, session_str, api_id=api_id)
    try:
        authorized = await client.is_user_authorized()
    except FloodWaitError as e:
        print(f"[{owner_id}] FloodWait при проверке сессии: {e.seconds}с — считаем живой")
        authorized = True
        await asyncio.sleep(e.seconds + 2)
    except Exception as e:
        print(f"[{owner_id}] Ошибка проверки сессии ({e.__class__.__name__}): {e} — пропускаем")
        authorized = False

    if not authorized:
        print(f"[{owner_id}] Сессия невалидна (Telegram выкинул)")
        await delete_session(owner_id)
        await _notify_owner(owner_id, "⚠️ <b>Твой аккаунт отключён от Logger</b>\n\nСессия была завершена в Telegram (или сброшена антиспамом).\n\n<i>Твои переписки сохранены. Напиши /start в бота, чтобы переподключить аккаунт и продолжить работу, или /deletedata, чтобы очистить базу.</i>")
        return

    try:
        me = await client.get_me()
    except Exception as e:
        print(f"[{owner_id}] Не удалось получить me ({e.__class__.__name__}): {e}")
        return

    print(f"[{owner_id}] @{me.username} (id: {me.id})")
    await update_session_username(owner_id, me.username)
    setup_handlers(client, owner_id)
    asyncio.create_task(sync_recent_chats(client, owner_id))
    asyncio.create_task(periodic_catchup(client, owner_id))

    async def _watch_client_disconnect():
        await client.disconnected
        try:
            if not await client.is_user_authorized():
                print(f"[{owner_id}] Сессия отозвана в реальном времени!")
                await delete_session(owner_id)
                await _notify_owner(
                    owner_id, 
                    "⚠️ <b>Твой аккаунт отключён от Logger</b>\n\nСессия была завершена в Telegram (или сброшена антиспамом).\n\n<i>Твои переписки сохранены. Напиши /start в бота, чтобы переподключить аккаунт и продолжить работу, или /deletedata, чтобы очистить базу.</i>"
                )
        except Exception as e:
            print(f"[{owner_id}] Ошибка при проверке отключённой сессии: {e}")

    asyncio.create_task(_watch_client_disconnect())

async def watch_new_sessions():
    from userbot.pool import _clients
    while True:
        await asyncio.sleep(30)
        try:
            sessions = await get_all_sessions()
            for uid, sess, api_id in sessions:
                if uid not in _clients:
                    print(f"[new session] Новый юзер {uid}, запускаем...")
                    await start_user_client(uid, sess, api_id=api_id)
        except Exception as e:
            print(f"[watch_new_sessions] {e}")

async def start_telethon():
    await init_db()
    sessions = await get_all_sessions()

    if not sessions:
        print("Нет активных сессий.")
        return

    print(f"Запускаем {len(sessions)} клиентов...")
    for i, (uid, sess, api_id) in enumerate(sessions):
        await start_user_client(uid, sess, api_id=api_id)
        if i < len(sessions) - 1:
            await asyncio.sleep(1)

    asyncio.create_task(watch_new_sessions())
    while True:
        await asyncio.sleep(60)
