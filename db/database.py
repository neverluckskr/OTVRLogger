import asyncpg
from datetime import datetime, timezone
from config import DATABASE_URL, ADMIN_ID
from db.crypto import encrypt_session, decrypt_session

_pool: asyncpg.Pool | None = None

async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(DATABASE_URL, min_size=2, max_size=20)
    return _pool

def _parse_ts(s) -> datetime | None:
    if s is None:
        return None
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=timezone.utc)
    s = str(s).replace(" UTC", "+00:00").replace(" ", "T")
    try:
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)

def _parse_dt(s) -> datetime:
    d = _parse_ts(s)
    return d if d else datetime.now(timezone.utc)

async def init_db():
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                user_id     BIGINT PRIMARY KEY,
                phone       TEXT,
                session_str TEXT NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS api_tokens (
                token      TEXT PRIMARY KEY,
                user_id    BIGINT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS chats (
                owner_id   BIGINT NOT NULL,
                peer_id    BIGINT NOT NULL,
                name       TEXT NOT NULL,
                username   TEXT,
                updated_at TIMESTAMPTZ,
                PRIMARY KEY (owner_id, peer_id)
            )
        """)
        try:
            await conn.execute("ALTER TABLE chats ADD COLUMN IF NOT EXISTS is_pinned BOOLEAN NOT NULL DEFAULT FALSE")
        except Exception:
            pass
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id            BIGSERIAL PRIMARY KEY,
                owner_id      BIGINT NOT NULL,
                chat_peer_id  BIGINT NOT NULL,
                tg_message_id BIGINT NOT NULL,
                is_outgoing   BOOLEAN NOT NULL,
                sender_name   TEXT NOT NULL,
                text          TEXT,
                media_type    TEXT,
                sent_at       TIMESTAMPTZ NOT NULL,
                UNIQUE (owner_id, chat_peer_id, tg_message_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS online_events (
                id           BIGSERIAL PRIMARY KEY,
                owner_id     BIGINT NOT NULL,
                peer_user_id BIGINT NOT NULL DEFAULT 0,
                status       TEXT NOT NULL,
                timestamp    TIMESTAMPTZ NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS deleted_messages (
                id            BIGSERIAL PRIMARY KEY,
                owner_id      BIGINT NOT NULL,
                chat_peer_id  BIGINT,
                tg_message_id BIGINT NOT NULL,
                deleted_at    TIMESTAMPTZ NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS edited_messages (
                id            BIGSERIAL PRIMARY KEY,
                owner_id      BIGINT NOT NULL,
                chat_peer_id  BIGINT NOT NULL,
                tg_message_id BIGINT NOT NULL,
                old_text      TEXT,
                new_text      TEXT,
                edited_at     TIMESTAMPTZ NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_users (
                user_id    BIGINT PRIMARY KEY,
                username   TEXT,
                first_name TEXT,
                first_seen TIMESTAMPTZ NOT NULL
            )
        """)
        await conn.execute(
            "ALTER TABLE chats ADD COLUMN IF NOT EXISTS access_hash BIGINT DEFAULT 0"
        )
        await conn.execute(
            "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS api_id INTEGER DEFAULT 0"
        )
        await conn.execute(
            "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS notify_token TEXT"
        )
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token      TEXT PRIMARY KEY,
                user_id    BIGINT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                used       BOOLEAN NOT NULL DEFAULT FALSE,
                bot_token  TEXT
            )
        """)
        try:
            await conn.execute("ALTER TABLE auth_tokens ADD COLUMN IF NOT EXISTS bot_token TEXT")
        except Exception:
            pass
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS mirrors (
                id           BIGSERIAL PRIMARY KEY,
                token        TEXT NOT NULL UNIQUE,
                bot_username TEXT NOT NULL,
                owner_id     BIGINT NOT NULL,
                added_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute(
            "ALTER TABLE sessions ADD COLUMN IF NOT EXISTS username TEXT"
        )
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_msg_owner_chat
                ON messages(owner_id, chat_peer_id, sent_at)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_online_owner
                ON online_events(owner_id, peer_user_id, timestamp)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_del_owner_chat
                ON deleted_messages(owner_id, chat_peer_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_edit_owner_chat
                ON edited_messages(owner_id, chat_peer_id, tg_message_id)
        """)

async def save_session(user_id: int, phone: str, session_str: str, username: str | None = None, api_id: int = 0):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO sessions (user_id, phone, session_str, created_at, username, api_id)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (user_id) DO UPDATE SET
                phone = EXCLUDED.phone,
                session_str = EXCLUDED.session_str,
                created_at = EXCLUDED.created_at,
                username = COALESCE(EXCLUDED.username, sessions.username),
                api_id = EXCLUDED.api_id
        """, user_id, phone, encrypt_session(session_str), datetime.now(timezone.utc), username, api_id)

async def pick_api_credentials() -> dict:
    from config import API_CREDENTIALS
    if not API_CREDENTIALS:
        return {"api_id": 0, "api_hash": ""}
    if len(API_CREDENTIALS) == 1:
        return API_CREDENTIALS[0]
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT api_id, COUNT(*) as cnt FROM sessions GROUP BY api_id")
        counts = {r["api_id"]: r["cnt"] for r in rows}
    return min(API_CREDENTIALS, key=lambda c: counts.get(c["api_id"], 0))

async def update_session_username(user_id: int, username: str | None):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE sessions SET username=$1 WHERE user_id=$2",
            username, user_id,
        )

async def get_session(user_id: int) -> str | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        val = await conn.fetchval(
            "SELECT session_str FROM sessions WHERE user_id=$1", user_id
        )
        return decrypt_session(val) if val else None

async def get_notify_token(user_id: int) -> str | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT notify_token FROM sessions WHERE user_id=$1", user_id
        )

async def save_notify_token(user_id: int, token: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE sessions SET notify_token=$1 WHERE user_id=$2", token, user_id
        )

async def get_all_sessions() -> list[tuple[int, str, int]]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT user_id, session_str, COALESCE(api_id, 0) as api_id FROM sessions")
        return [(r["user_id"], decrypt_session(r["session_str"]), r["api_id"]) for r in rows]

async def delete_session(user_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM sessions WHERE user_id=$1", user_id)

async def has_session(user_id: int) -> bool:
    return (await get_session(user_id)) is not None

async def create_api_token(user_id: int) -> str:
    import secrets
    token = secrets.token_hex(32)
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM api_tokens WHERE user_id=$1", user_id)
            await conn.execute(
                "INSERT INTO api_tokens (token, user_id, created_at) VALUES ($1, $2, $3)",
                token, user_id, datetime.now(timezone.utc),
            )
    return token

async def validate_api_token(token: str) -> int | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT user_id FROM api_tokens WHERE token=$1", token
        )

async def delete_api_tokens(user_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM api_tokens WHERE user_id=$1", user_id)

async def upsert_chat(owner_id: int, peer_id: int, name: str, username, updated_at: str, access_hash: int = 0):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO chats (owner_id, peer_id, name, username, updated_at, access_hash)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (owner_id, peer_id) DO UPDATE SET
                name = EXCLUDED.name,
                username = EXCLUDED.username,
                updated_at = EXCLUDED.updated_at,
                access_hash = EXCLUDED.access_hash
        """, owner_id, peer_id, name, username, _parse_ts(updated_at), access_hash)

async def get_chats(owner_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                c.owner_id, c.peer_id, c.name, c.username, c.updated_at, c.is_pinned,
                (SELECT text    FROM messages
                 WHERE owner_id=c.owner_id AND chat_peer_id=c.peer_id
                 ORDER BY sent_at DESC LIMIT 1) AS last_text,
                (SELECT sent_at FROM messages
                 WHERE owner_id=c.owner_id AND chat_peer_id=c.peer_id
                 ORDER BY sent_at DESC LIMIT 1) AS last_msg_at,
                (SELECT COUNT(*) FROM messages
                 WHERE owner_id=c.owner_id AND chat_peer_id=c.peer_id) AS msg_count
            FROM chats c
            WHERE c.owner_id=$1
            ORDER BY c.updated_at DESC NULLS LAST
        """, owner_id)
        return [dict(r) for r in rows]

async def get_peer_access_hash(owner_id: int, peer_id: int) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        val = await conn.fetchval(
            "SELECT access_hash FROM chats WHERE owner_id=$1 AND peer_id=$2",
            owner_id, peer_id,
        )
        return val or 0

async def get_chat_name_and_username(owner_id: int, peer_id: int) -> tuple[str, str | None]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT name, username FROM chats WHERE owner_id=$1 AND peer_id=$2",
            owner_id, peer_id,
        )
        return (row["name"], row["username"]) if row else (None, None)

async def set_chat_pin(owner_id: int, peer_id: int, is_pinned: bool):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE chats SET is_pinned=$1 WHERE owner_id=$2 AND peer_id=$3",
            is_pinned, owner_id, peer_id
        )

async def delete_chat(owner_id: int, peer_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM messages WHERE owner_id=$1 AND chat_peer_id=$2", owner_id, peer_id)
            await conn.execute("DELETE FROM deleted_messages WHERE owner_id=$1 AND chat_peer_id=$2", owner_id, peer_id)
            await conn.execute("DELETE FROM edited_messages WHERE owner_id=$1 AND chat_peer_id=$2", owner_id, peer_id)
            await conn.execute("DELETE FROM online_events WHERE owner_id=$1 AND peer_user_id=$2", owner_id, peer_id)
            await conn.execute("DELETE FROM chats WHERE owner_id=$1 AND peer_id=$2", owner_id, peer_id)

async def save_message(owner_id: int, chat_peer_id: int, tg_message_id: int,
                       is_outgoing: bool, sender_name: str, text, media_type, sent_at: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO messages
                (owner_id, chat_peer_id, tg_message_id, is_outgoing, sender_name, text, media_type, sent_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            ON CONFLICT (owner_id, chat_peer_id, tg_message_id) DO NOTHING
        """, owner_id, chat_peer_id, tg_message_id, bool(is_outgoing),
            sender_name, text, media_type, _parse_ts(sent_at))

async def get_last_message_id(owner_id: int, chat_peer_id: int) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        val = await conn.fetchval(
            "SELECT MAX(tg_message_id) FROM messages WHERE owner_id=$1 AND chat_peer_id=$2",
            owner_id, chat_peer_id,
        )
        return val or 0

async def get_messages(owner_id: int, chat_peer_id: int, limit: int = 2000, offset: int = 0):
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT tg_message_id, is_outgoing, sender_name, text, media_type, sent_at,
                EXISTS(
                    SELECT 1 FROM deleted_messages d
                    WHERE d.owner_id=m.owner_id
                      AND d.chat_peer_id=m.chat_peer_id
                      AND d.tg_message_id=m.tg_message_id
                ) AS is_deleted,
                EXISTS(
                    SELECT 1 FROM edited_messages e
                    WHERE e.owner_id=m.owner_id
                      AND e.chat_peer_id=m.chat_peer_id
                      AND e.tg_message_id=m.tg_message_id
                ) AS is_edited
            FROM (
                SELECT owner_id, chat_peer_id, tg_message_id, is_outgoing,
                       sender_name, text, media_type, sent_at
                FROM messages
                WHERE owner_id=$1 AND chat_peer_id=$2
                ORDER BY sent_at DESC LIMIT $3 OFFSET $4
            ) m
            ORDER BY sent_at ASC
        """, owner_id, chat_peer_id, limit, offset)
        return [dict(r) for r in rows]

async def get_messages_since(owner_id: int, chat_peer_id: int, last_tg_message_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT tg_message_id, is_outgoing, sender_name, text, media_type, sent_at
            FROM messages
            WHERE owner_id=$1 AND chat_peer_id=$2 AND tg_message_id > $3
            ORDER BY sent_at ASC
        """, owner_id, chat_peer_id, last_tg_message_id)
        return [dict(r) for r in rows]

async def get_all_text_messages(owner_id: int, chat_peer_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT tg_message_id, is_outgoing, sender_name, text, sent_at
            FROM messages
            WHERE owner_id=$1 AND chat_peer_id=$2
              AND text IS NOT NULL AND trim(text) != ''
            ORDER BY sent_at ASC
        """, owner_id, chat_peer_id)
        return [dict(r) for r in rows]

async def get_message_text(owner_id: int, chat_peer_id: int, tg_message_id: int) -> str | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT text FROM messages WHERE owner_id=$1 AND chat_peer_id=$2 AND tg_message_id=$3",
            owner_id, chat_peer_id, tg_message_id,
        )

async def find_message_by_id(owner_id: int, tg_message_id: int) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT chat_peer_id, text, is_outgoing FROM messages"
            " WHERE owner_id=$1 AND tg_message_id=$2 LIMIT 1",
            owner_id, tg_message_id,
        )
        return dict(row) if row else None

async def get_message_info(owner_id: int, chat_peer_id: int, tg_message_id: int) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT text, is_outgoing FROM messages"
            " WHERE owner_id=$1 AND chat_peer_id=$2 AND tg_message_id=$3",
            owner_id, chat_peer_id, tg_message_id,
        )
        return dict(row) if row else None

async def update_message_text(owner_id: int, chat_peer_id: int, tg_message_id: int, new_text: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE messages SET text=$1"
            " WHERE owner_id=$2 AND chat_peer_id=$3 AND tg_message_id=$4",
            new_text, owner_id, chat_peer_id, tg_message_id,
        )

async def save_deleted_message(owner_id: int, chat_peer_id, tg_message_id: int, deleted_at: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO deleted_messages (owner_id, chat_peer_id, tg_message_id, deleted_at)"
            " VALUES ($1, $2, $3, $4)",
            owner_id, chat_peer_id, tg_message_id, _parse_ts(deleted_at),
        )

async def save_edited_message(owner_id: int, chat_peer_id: int, tg_message_id: int,
                               old_text: str, new_text: str, edited_at: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO edited_messages
                (owner_id, chat_peer_id, tg_message_id, old_text, new_text, edited_at)
            VALUES ($1, $2, $3, $4, $5, $6)
        """, owner_id, chat_peer_id, tg_message_id, old_text, new_text, _parse_ts(edited_at))

async def get_edits_for_chat(owner_id: int, chat_peer_id: int) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT tg_message_id, old_text, new_text, edited_at
            FROM edited_messages
            WHERE owner_id=$1 AND chat_peer_id=$2
            ORDER BY edited_at ASC
        """, owner_id, chat_peer_id)
        return [dict(r) for r in rows]

async def save_online_event(owner_id: int, peer_user_id: int, status: str, timestamp: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO online_events (owner_id, peer_user_id, status, timestamp)"
            " VALUES ($1, $2, $3, $4)",
            owner_id, peer_user_id, status, _parse_ts(timestamp),
        )

async def get_online_analytics(owner_id: int, peer_user_id: int) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        last_row = await conn.fetchrow("""
            SELECT timestamp FROM online_events
            WHERE owner_id=$1 AND peer_user_id=$2 AND status='online'
            ORDER BY timestamp DESC LIMIT 1
        """, owner_id, peer_user_id)
        last_online = last_row["timestamp"].isoformat() if last_row else None

        by_hour_rows = await conn.fetch("""
            SELECT EXTRACT(HOUR FROM timestamp)::int AS hour, COUNT(*) AS cnt
            FROM online_events
            WHERE owner_id=$1 AND peer_user_id=$2 AND status='online'
            GROUP BY hour ORDER BY hour
        """, owner_id, peer_user_id)
        by_hour_raw = {r["hour"]: r["cnt"] for r in by_hour_rows}

        total_events = await conn.fetchval(
            "SELECT COUNT(*) FROM online_events WHERE owner_id=$1 AND peer_user_id=$2",
            owner_id, peer_user_id,
        )

    by_hour = [{"hour": h, "count": by_hour_raw.get(h, 0)} for h in range(24)]
    counts = [by_hour_raw.get(h, 0) for h in range(24)]
    min_sum = float("inf")
    sleep_start = 0
    for start in range(24):
        s = sum(counts[(start + i) % 24] for i in range(8))
        if s < min_sum:
            min_sum = s
            sleep_start = start
    sleep_end = (sleep_start + 8) % 24

    return {
        "last_online": last_online,
        "total_events": total_events,
        "by_hour": by_hour,
        "sleep_start": sleep_start,
        "sleep_end": sleep_end,
        "has_data": total_events > 0,
    }

RU_STOP = {
    "и","в","во","не","что","он","на","я","с","со","как","а","то","все","она","так","его",
    "но","да","ты","к","у","же","вы","за","бы","по","только","её","мне","было","вот","от",
    "меня","ещё","нет","о","из","ему","теперь","когда","даже","ну","вдруг","ли","если",
    "уже","или","ни","быть","был","него","до","вас","нибудь","опять","уж","вам","ведь",
    "там","потом","себя","ничего","ей","может","они","тут","где","есть","надо","ней","для",
    "мы","тебя","их","чем","была","сам","чтоб","без","будто","чего","раз","тоже","себе",
    "под","будет","ж","тогда","кто","этот","того","потому","этого","какой","им","более",
    "всегда","конечно","всю","между","это","просто","бы","чё","чо","ок","окей",
    "ого","ага","эм","хм","ой","ай","эй","блин","вообще","кстати","типа",
    "короче","мне","меня","тебе","тебя","него","неё","нас","вас","им","ними",
}

async def get_chat_analytics(owner_id: int, chat_peer_id: int) -> dict:
    import re
    from collections import Counter, defaultdict

    pool = await get_pool()
    async with pool.acquire() as conn:
        by_day_rows = await conn.fetch("""
            SELECT TO_CHAR(sent_at, 'YYYY-MM-DD') AS day, COUNT(*) AS cnt
            FROM messages WHERE owner_id=$1 AND chat_peer_id=$2
            GROUP BY day ORDER BY day
        """, owner_id, chat_peer_id)
        by_day = [{"date": r["day"], "count": r["cnt"]} for r in by_day_rows]

        by_hour_rows = await conn.fetch("""
            SELECT EXTRACT(HOUR FROM sent_at)::int AS hour, COUNT(*) AS cnt
            FROM messages WHERE owner_id=$1 AND chat_peer_id=$2
            GROUP BY hour ORDER BY hour
        """, owner_id, chat_peer_id)
        by_hour_raw = {r["hour"]: r["cnt"] for r in by_hour_rows}
        by_hour = [{"hour": h, "count": by_hour_raw.get(h, 0)} for h in range(24)]

        wpm_rows = await conn.fetch("""
            SELECT is_outgoing, COUNT(*) AS cnt
            FROM messages WHERE owner_id=$1 AND chat_peer_id=$2
            GROUP BY is_outgoing
        """, owner_id, chat_peer_id)
        wpm = {r["is_outgoing"]: r["cnt"] for r in wpm_rows}

        tm_row = await conn.fetchrow("""
            SELECT
                SUM(CASE WHEN media_type IS NULL THEN 1 ELSE 0 END) AS text_cnt,
                SUM(CASE WHEN media_type IS NOT NULL THEN 1 ELSE 0 END) AS media_cnt
            FROM messages WHERE owner_id=$1 AND chat_peer_id=$2
        """, owner_id, chat_peer_id)

        media_rows = await conn.fetch("""
            SELECT media_type, COUNT(*) AS cnt
            FROM messages WHERE owner_id=$1 AND chat_peer_id=$2 AND media_type IS NOT NULL
            GROUP BY media_type
        """, owner_id, chat_peer_id)
        media_breakdown = {r["media_type"]: r["cnt"] for r in media_rows}

        text_rows = await conn.fetch("""
            SELECT text FROM messages
            WHERE owner_id=$1 AND chat_peer_id=$2 AND text IS NOT NULL
        """, owner_id, chat_peer_id)
        texts = [r["text"] for r in text_rows]

        all_msg_rows = await conn.fetch("""
            SELECT is_outgoing, sent_at FROM messages
            WHERE owner_id=$1 AND chat_peer_id=$2
            ORDER BY sent_at ASC
        """, owner_id, chat_peer_id)
        all_msgs = [
            {"is_outgoing": bool(r["is_outgoing"]), "sent_at": r["sent_at"]}
            for r in all_msg_rows
        ]

        deleted_count = await conn.fetchval(
            "SELECT COUNT(*) FROM deleted_messages WHERE owner_id=$1 AND chat_peer_id=$2",
            owner_id, chat_peer_id,
        )

    word_counter: Counter = Counter()
    for t in texts:
        for w in re.findall(r"[а-яёa-z]+", t.lower()):
            if len(w) >= 3 and w not in RU_STOP:
                word_counter[w] += 1
    top_words = [{"word": w, "count": c} for w, c in word_counter.most_common(20)]

    CONV_THRESHOLD   = 4 * 3600
    GHOST_THRESHOLD  = 7
    IGNORE_THRESHOLD = 24 * 3600

    conv_me = conv_them = 0
    resp_me:   list[float] = []
    resp_them: list[float] = []
    ignore_me = ignore_them = 0
    ghost_periods: list[dict] = []
    monthly_me:   defaultdict = defaultdict(int)
    monthly_them: defaultdict = defaultdict(int)
    last_dt = last_outgoing = None

    for msg in all_msgs:
        dt     = _parse_dt(msg["sent_at"])
        is_out = msg["is_outgoing"]

        if last_dt is None:
            if is_out: conv_me   += 1
            else:      conv_them += 1
            month = dt.strftime("%Y-%m")
            if is_out: monthly_me[month]   += 1
            else:      monthly_them[month] += 1
        else:
            gap = (dt - last_dt).total_seconds()
            if gap > GHOST_THRESHOLD * 86400:
                ghost_periods.append({
                    "from": last_dt.strftime("%Y-%m-%d"),
                    "to":   dt.strftime("%Y-%m-%d"),
                    "days": int(gap // 86400),
                })
            if gap > CONV_THRESHOLD:
                month = dt.strftime("%Y-%m")
                if is_out: conv_me += 1;   monthly_me[month]   += 1
                else:      conv_them += 1; monthly_them[month] += 1
            elif last_outgoing is not None and is_out != last_outgoing:
                if gap < IGNORE_THRESHOLD:
                    if is_out: resp_me.append(gap)
                    else:      resp_them.append(gap)
                else:
                    if is_out: ignore_me   += 1
                    else:      ignore_them += 1

        last_dt = dt
        last_outgoing = is_out

    def avg_min(lst):
        return round(sum(lst) / len(lst) / 60, 1) if lst else None

    all_months = sorted(set(list(monthly_me.keys()) + list(monthly_them.keys())))[-12:]
    monthly_initiative = [
        {"month": m, "me": monthly_me.get(m, 0), "them": monthly_them.get(m, 0)}
        for m in all_months
    ]

    initiative_trend = None
    if len(monthly_initiative) >= 4:
        half = len(monthly_initiative) // 2
        def avg_pct(months):
            vals = [m["me"] / (m["me"] + m["them"]) for m in months if m["me"] + m["them"] > 0]
            return sum(vals) / len(vals) if vals else 0.5
        diff = avg_pct(monthly_initiative[half:]) - avg_pct(monthly_initiative[:half])
        if abs(diff) >= 0.05:
            initiative_trend = f"Твоя инициатива {'выросла' if diff > 0 else 'снизилась'} на {abs(round(diff * 100))}%"
        else:
            initiative_trend = "Инициатива стабильна"

    total = sum(d["count"] for d in by_day)
    days_active = len(by_day)
    avg_per_day = round(total / days_active, 1) if days_active else 0
    most_active = max(by_day, key=lambda d: d["count"]) if by_day else None

    return {
        "total_messages": total,
        "days_active": days_active,
        "avg_per_day": avg_per_day,
        "most_active_day": most_active,
        "outgoing": wpm.get(True, 0),
        "incoming": wpm.get(False, 0),
        "text_count": tm_row["text_cnt"] or 0,
        "media_count": tm_row["media_cnt"] or 0,
        "media_breakdown": media_breakdown,
        "by_day": by_day,
        "by_hour": by_hour,
        "top_words": top_words,
        "conv_me": conv_me,
        "conv_them": conv_them,
        "avg_response_me_min": avg_min(resp_me),
        "avg_response_them_min": avg_min(resp_them),
        "ignore_me": ignore_me,
        "ignore_them": ignore_them,
        "ghost_periods": sorted(ghost_periods, key=lambda g: g["days"], reverse=True)[:5],
        "monthly_initiative": monthly_initiative,
        "initiative_trend": initiative_trend,
        "deleted_count": deleted_count,
    }

async def delete_user_data(owner_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM messages WHERE owner_id=$1", owner_id)
            await conn.execute("DELETE FROM chats WHERE owner_id=$1", owner_id)
            await conn.execute("DELETE FROM online_events WHERE owner_id=$1", owner_id)
            await conn.execute("DELETE FROM deleted_messages WHERE owner_id=$1", owner_id)
            await conn.execute("DELETE FROM edited_messages WHERE owner_id=$1", owner_id)

async def search_messages_db(owner_id: int, chat_peer_id: int, query: str) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT tg_message_id, is_outgoing, sender_name, text, media_type, sent_at
            FROM messages
            WHERE owner_id=$1 AND chat_peer_id=$2 AND text ILIKE $3
            ORDER BY sent_at DESC
            LIMIT 100
        """, owner_id, chat_peer_id, f"%{query}%")
        return [dict(r) for r in rows]

async def get_db_stats(owner_id: int | None = None):
    pool = await get_pool()
    async with pool.acquire() as conn:
        if owner_id:
            chats = await conn.fetchval(
                "SELECT COUNT(DISTINCT peer_id) FROM chats WHERE owner_id=$1", owner_id
            )
            msgs = await conn.fetchval(
                "SELECT COUNT(*) FROM messages WHERE owner_id=$1", owner_id
            )
        else:
            chats = await conn.fetchval("SELECT COUNT(*) FROM chats")
            msgs = await conn.fetchval("SELECT COUNT(*) FROM messages")
        return chats, msgs

async def create_auth_token(user_id: int, bot_token: str = None) -> str:
    import secrets
    pool = await get_pool()
    token = secrets.token_urlsafe(32)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM auth_tokens WHERE user_id=$1", user_id)
        await conn.execute(
            "INSERT INTO auth_tokens (token, user_id, bot_token) VALUES ($1, $2, $3)",
            token, user_id, bot_token
        )
    return token

async def get_auth_token_user(token: str) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT user_id, bot_token FROM auth_tokens
               WHERE token=$1 AND used=FALSE
               AND created_at > NOW() - INTERVAL '15 minutes'""",
            token
        )
        return dict(row) if row else None

async def mark_auth_token_used(token: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE auth_tokens SET used=TRUE WHERE token=$1", token)

async def save_mirror_token(token: str, owner_id: int, bot_username: str):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO mirrors (token, bot_username, owner_id, added_at)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (token) DO UPDATE SET
                bot_username = EXCLUDED.bot_username,
                owner_id = EXCLUDED.owner_id
        """, token, bot_username, owner_id)

async def get_mirror_tokens() -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT token, bot_username, owner_id, added_at FROM mirrors ORDER BY added_at DESC")
        return [dict(r) for r in rows]

async def delete_mirror_token(bot_username: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute("DELETE FROM mirrors WHERE bot_username=$1", bot_username)
        return result != "DELETE 0"

async def save_bot_user(user_id: int, username: str | None, first_name: str | None):
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO bot_users (user_id, username, first_name, first_seen)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (user_id) DO UPDATE
                SET username   = EXCLUDED.username,
                    first_name = EXCLUDED.first_name
        """, user_id, username, first_name)

async def admin_get_users() -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                s.user_id,
                s.phone,
                s.username,
                s.created_at,
                COUNT(DISTINCT c.peer_id)  AS chat_count,
                COUNT(m.id)                AS message_count,
                MAX(m.sent_at)             AS last_message_at
            FROM sessions s
            LEFT JOIN chats    c ON c.owner_id = s.user_id
            LEFT JOIN messages m ON m.owner_id = s.user_id
            GROUP BY s.user_id, s.phone, s.username, s.created_at
            ORDER BY s.created_at DESC
        """)
        bot_users_count = await conn.fetchval("SELECT COUNT(*) FROM bot_users")
        return {
            "users": [dict(r) for r in rows],
            "bot_users_count": bot_users_count,
        }
