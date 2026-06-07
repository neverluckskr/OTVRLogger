import asyncio
from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import (
    Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode

from config import BOT_TOKEN, BOT_TOKENS, WEBAPP_URL
from db.database import (
    delete_session, has_session, get_db_stats, delete_user_data,
    create_api_token, delete_api_tokens, save_bot_user, create_auth_token,
    save_notify_token,
)
from userbot.pool import remove_client

router = Router()

AUTH_URL_BASE = WEBAPP_URL

def _main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Открыть чаты")],
            [KeyboardButton(text="⚙️ Настройки")],
        ],
        resize_keyboard=True,
        persistent=True,
    )

def _webapp_btn(text: str = "📱 Открыть чаты") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=text, web_app=WebAppInfo(url=WEBAPP_URL))
    ]])

def _auth_btn(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔐 Подключить аккаунт", url=url)
    ]])

def _settings_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Поддержка", callback_data="s_support")],
        [InlineKeyboardButton(text="🔌 Отключить аккаунт", callback_data="s_disconnect")],
        [InlineKeyboardButton(text="🗑 Удалить все данные", callback_data="s_deletedata")],
    ])

@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    user_id = message.from_user.id
    await state.clear()
    await save_bot_user(user_id, message.from_user.username, message.from_user.first_name)
    bot_token = message.bot.token if message.bot else None
    if bot_token and await has_session(user_id):
        await save_notify_token(user_id, bot_token)

    if await has_session(user_id):
        chats, msgs = await get_db_stats(user_id)
        await message.answer(
            f"👋 Привет, <b>{message.from_user.first_name}</b>!\n\n"
            f"✅ Аккаунт подключён\n"
            f"📊 <b>{chats}</b> чатов · <b>{msgs}</b> сообщений",
            parse_mode=ParseMode.HTML,
            reply_markup=_main_keyboard(),
        )
    else:
        chats, msgs = await get_db_stats(user_id)
        token = await create_auth_token(user_id, bot_token)
        auth_url = f"{AUTH_URL_BASE}/auth?t={token}"
        
        if msgs > 0 or chats > 0:
            await message.answer(
                f"👋 Привет, <b>{message.from_user.first_name}</b>!\n\n"
                f"⚠️ <b>Твой аккаунт отключён от Logger.</b>\n\n"
                f"Твои данные в безопасности: <b>{chats}</b> чатов · <b>{msgs}</b> сообщений сохранены в базе.\n\n"
                f"Нажми кнопку ниже, чтобы переподключить аккаунт и продолжить архивацию.\n"
                f"<i>Если хочешь удалить данные, нажми /deletedata</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=_auth_btn(auth_url),
            )
        else:
            await message.answer(
                f"👋 Привет, <b>{message.from_user.first_name}</b>!\n\n"
                "<b>Logger</b> — приватный архив твоих Telegram-переписок.\n\n"
                "• Сохраняет все личные чаты\n"
                "• Показывает удалённые сообщения\n"
                "• AI-анализ переписки\n\n"
                "Нажми кнопку ниже чтобы подключить аккаунт.\n"
                "<i>Ссылка действует 15 минут.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=_auth_btn(auth_url),
            )

@router.message(F.text == "📱 Открыть чаты")
async def btn_open_chats(message: Message):
    if not await has_session(message.from_user.id):
        await message.answer("❌ Сначала подключи аккаунт: /start")
        return
    await message.answer(
        "Чтобы открыть чаты, нажми на кнопку ниже:",
        reply_markup=_webapp_btn("📱 Открыть чаты"),
    )

@router.message(F.text == "⚙️ Настройки")
async def btn_settings(message: Message):
    if not await has_session(message.from_user.id):
        await message.answer("❌ Сначала подключи аккаунт: /start")
        return
    await message.answer(
        "⚙️ <b>Настройки</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=_settings_menu(),
    )

@router.callback_query(F.data == "s_support")
async def cb_support(callback):
    await callback.message.edit_text(
        "💬 <b>Поддержка</b>\n\n"
        "Если что-то не работает — пиши: @iwishicloudfade\n"
        "Или в чат: t.me/chatotvr",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="← Назад", callback_data="s_back")
        ]]),
    )
    await callback.answer()

@router.callback_query(F.data == "s_disconnect")
async def cb_disconnect_confirm(callback):
    await callback.message.edit_text(
        "🔌 <b>Отключить аккаунт</b>\n\n"
        "Твой аккаунт будет отключён от Logger.\n"
        "Данные в базе <b>сохранятся</b> — их можно удалить отдельно.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, отключить", callback_data="s_disconnect_ok")],
            [InlineKeyboardButton(text="← Назад", callback_data="s_back")],
        ]),
    )
    await callback.answer()

@router.callback_query(F.data == "s_disconnect_ok")
async def cb_disconnect_ok(callback):
    user_id = callback.from_user.id
    await remove_client(user_id)
    await delete_session(user_id)
    await delete_api_tokens(user_id)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        "✅ Аккаунт отключён. Данные сохранены.\n"
        "Для повторного подключения: /start",
        reply_markup=ReplyKeyboardRemove(),
    )
    await callback.answer()

@router.callback_query(F.data == "s_deletedata")
async def cb_deletedata_confirm(callback):
    user_id = callback.from_user.id
    chats, msgs = await get_db_stats(user_id)
    await callback.message.edit_text(
        f"🗑 <b>Удаление данных</b>\n\n"
        f"Будет удалено:\n"
        f"• <b>{chats}</b> чатов\n"
        f"• <b>{msgs}</b> сообщений\n"
        f"• Удалённые и отредактированные сообщения\n\n"
        f"Аккаунт останется подключённым.\n"
        f"<b>Действие необратимо.</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Да, удалить всё", callback_data="s_deletedata_ok")],
            [InlineKeyboardButton(text="← Назад", callback_data="s_back")],
        ]),
    )
    await callback.answer()

@router.callback_query(F.data == "s_deletedata_ok")
async def cb_deletedata_ok(callback):
    user_id = callback.from_user.id
    await callback.message.edit_reply_markup(reply_markup=None)
    await delete_user_data(user_id)
    await callback.message.answer("✅ Все данные удалены. Аккаунт по-прежнему подключён.")
    await callback.answer()

@router.callback_query(F.data == "s_back")
async def cb_back(callback):
    await callback.message.edit_text(
        "⚙️ <b>Настройки</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=_settings_menu(),
    )
    await callback.answer()

@router.message(Command("token"))
async def cmd_token(message: Message):
    user_id = message.from_user.id
    if not await has_session(user_id):
        await message.answer("❌ Сначала подключи аккаунт: /start")
        return
    token = await create_api_token(user_id)
    await message.answer(
        "🔑 <b>Токен для iOS-приложения:</b>\n\n"
        f"<code>{token}</code>\n\n"
        "<i>Скопируй и вставь в приложение. Не передавай никому — "
        "токен даёт полный доступ к твоим данным.</i>",
        parse_mode=ParseMode.HTML,
    )

@router.message(Command("disconnect"))
async def cmd_disconnect(message: Message, state: FSMContext):
    await state.clear()
    if not await has_session(message.from_user.id):
        await message.answer("ℹ️ Аккаунт не подключён.")
        return
    await message.answer(
        "🔌 Отключить аккаунт?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, отключить", callback_data="s_disconnect_ok")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="s_cancel")],
        ]),
    )

@router.message(Command("status"))
async def cmd_status(message: Message):
    user_id = message.from_user.id
    if not await has_session(user_id):
        await message.answer("❌ Аккаунт не подключён. /start")
        return
    chats, msgs = await get_db_stats(user_id)
    await message.answer(
        f"📊 <b>Статистика</b>\n"
        f"💬 Чатов: <b>{chats}</b>\n"
        f"✉️ Сообщений: <b>{msgs}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=_webapp_btn(),
    )

@router.message(Command("deletedata"))
async def cmd_deletedata(message: Message):
    if not await has_session(message.from_user.id):
        await message.answer("ℹ️ Аккаунт не подключён.")
        return
    chats, msgs = await get_db_stats(message.from_user.id)
    await message.answer(
        f"🗑 Удалить все данные?\n\n"
        f"<b>{chats}</b> чатов · <b>{msgs}</b> сообщений\n"
        f"Аккаунт останется подключённым.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Да, удалить всё", callback_data="s_deletedata_ok")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="s_cancel")],
        ]),
    )

@router.callback_query(F.data == "s_cancel")
async def cb_cancel(callback):
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Отменено")

@router.message(Command("support"))
async def cmd_support(message: Message):
    await message.answer(
        "💬 <b>Поддержка</b>\n\n"
        "Если что-то не работает или есть вопросы — пиши: @iwishicloudfade\n\n"
        "Баги и предложения: GitHub Issues",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )

@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "<b>Команды:</b>\n"
        "/start — подключить аккаунт\n"
        "/status — статистика\n"
        "/token — токен для iOS-приложения\n"
        "/disconnect — отключить аккаунт\n"
        "/deletedata — удалить все данные из базы\n"
        "/support — связаться с поддержкой\n\n"
        f"🌐 <a href='{WEBAPP_URL}'>Открыть чаты</a>",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )

async def start_aiogram():
    import asyncio as _asyncio

    tokens = [t for t in (BOT_TOKENS or [BOT_TOKEN]) if t and t.strip()]
    try:
        from db.database import get_mirror_tokens, delete_mirror_token
        mirrors = await get_mirror_tokens()
        for m in mirrors:
            if m["token"] not in tokens:
                tokens.append(m["token"])
    except Exception as e:
        print(f"Ошибка загрузки зеркал из БД: {e}")

    valid_bots: list[Bot] = []
    for token in tokens:
        bot = Bot(token=token)
        try:
            me = await bot.get_me()
            try:
                await bot.delete_webhook(drop_pending_updates=False)
            except Exception:
                pass
            await _asyncio.sleep(0.5)
            try:
                wh_info = await bot.get_webhook_info()
                if wh_info.url:
                    print(f"Бот @{me.username}: webhook активен ({wh_info.url}), пропускаем (конфликт с другим сервисом)")
                    await bot.session.close()
                    continue
            except Exception:
                pass
            try:
                await bot.get_updates(offset=-1, limit=1, timeout=1)
            except Exception as e:
                if "Conflict" in str(e) or "webhook" in str(e).lower():
                    print(f"Бот @{me.username}: конфликт при getUpdates, пропускаем (webhook активен)")
                    await bot.session.close()
                    continue
            valid_bots.append(bot)
            print(f"Бот: @{me.username} ✓")
        except Exception as e:
            print(f"Токен недействителен ({str(e)[:60]}), пропускаем")
            try:
                from db.database import get_mirror_tokens, delete_mirror_token
                mirrors_db = await get_mirror_tokens()
                for m in mirrors_db:
                    if m["token"] == token:
                        await delete_mirror_token(m["bot_username"])
                        print(f"Удалено невалидное зеркало: @{m['bot_username']}")
            except Exception:
                pass
            try:
                await bot.session.close()
            except Exception:
                pass

    if not valid_bots:
        print("Нет действительных токенов!")
        return

    async def _webhook_watchdog():
        while True:
            await _asyncio.sleep(120)
            for bot in valid_bots:
                try:
                    info = await bot.get_webhook_info()
                    if info.url:
                        await bot.delete_webhook(drop_pending_updates=False)
                        print(f"[watchdog] Удалён webhook у бота {bot.id} ({info.url})")
                except Exception:
                    pass

    _asyncio.create_task(_webhook_watchdog())

    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    print(f"Aiogram запущен ({len(valid_bots)} бот(ов))")
    try:
        await dp.start_polling(*valid_bots)
    finally:
        for bot in valid_bots:
            await bot.session.close()

