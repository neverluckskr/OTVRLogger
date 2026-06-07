from telethon import TelegramClient
from telethon.sessions import StringSession
from config import API_ID, API_HASH, API_CREDENTIALS

_clients: dict[int, TelegramClient] = {}

def get_client(user_id: int) -> TelegramClient | None:
    return _clients.get(user_id)

def all_user_ids() -> list[int]:
    return list(_clients.keys())

_DEVICES = [
    {"device_model": "Samsung Galaxy S23", "system_version": "Android 14"},
    {"device_model": "Xiaomi 13 Pro",      "system_version": "Android 13"},
    {"device_model": "Google Pixel 8",     "system_version": "Android 14"},
    {"device_model": "OnePlus 12",         "system_version": "Android 14"},
    {"device_model": "Samsung Galaxy A54", "system_version": "Android 13"},
]

_device_counter = 0

def _next_device() -> dict:
    global _device_counter
    dev = _DEVICES[_device_counter % len(_DEVICES)]
    _device_counter += 1
    return dev

_BASE_KWARGS = dict(
    app_version="10.14.5",
    lang_code="ru",
    system_lang_code="ru-RU",
    connection_retries=-1,
    retry_delay=5,
    auto_reconnect=True,
    receive_updates=True,
)

async def create_auth_client(api_id: int = 0, api_hash: str = "") -> TelegramClient:
    _id = api_id or API_ID
    _hash = api_hash or API_HASH
    client = TelegramClient(StringSession(), _id, _hash, **_next_device(), **_BASE_KWARGS)
    await client.connect()
    return client

def _get_creds(api_id: int) -> dict:
    for c in API_CREDENTIALS:
        if c["api_id"] == api_id:
            return c
    return API_CREDENTIALS[0] if API_CREDENTIALS else {"api_id": API_ID, "api_hash": API_HASH}

async def add_client(user_id: int, session_string: str, api_id: int = 0) -> TelegramClient:
    if user_id in _clients:
        await _clients[user_id].disconnect()
    creds = _get_creds(api_id) if api_id else (API_CREDENTIALS[0] if API_CREDENTIALS else {"api_id": API_ID, "api_hash": API_HASH})
    client = TelegramClient(StringSession(session_string), creds["api_id"], creds["api_hash"], **_next_device(), **_BASE_KWARGS)
    await client.connect()
    _clients[user_id] = client
    return client

async def remove_client(user_id: int):
    client = _clients.pop(user_id, None)
    if client and client.is_connected():
        await client.disconnect()
