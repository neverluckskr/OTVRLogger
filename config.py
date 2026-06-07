import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKENS: list[str] = []
i = 1
while True:
    t = os.getenv(f"BOT_TOKEN_{i}")
    if not t:
        break
    BOT_TOKENS.append(t)
    i += 1
if not BOT_TOKENS and os.getenv("BOT_TOKEN"):
    BOT_TOKENS.append(os.getenv("BOT_TOKEN"))

BOT_TOKEN = BOT_TOKENS[0] if BOT_TOKENS else ""
ADMIN_ID  = int(os.getenv("ADMIN_ID", 0))
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://your-domain.com")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY", "")

DB_PATH = os.getenv(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "messages.db"),
)

DATABASE_URL = os.getenv("DATABASE_URL", "")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is required")

CORS_ORIGINS: list[str] = [
    o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()
] or ["*"]

API_CREDENTIALS: list[dict] = []
i = 1
while True:
    api_id = os.getenv(f"API_ID_{i}")
    api_hash = os.getenv(f"API_HASH_{i}")
    if not api_id or not api_hash:
        break
    API_CREDENTIALS.append({"api_id": int(api_id), "api_hash": api_hash})
    i += 1

if not API_CREDENTIALS:
    _id = os.getenv("API_ID")
    _hash = os.getenv("API_HASH")
    if _id and _hash:
        API_CREDENTIALS.append({"api_id": int(_id), "api_hash": _hash})

API_ID   = API_CREDENTIALS[0]["api_id"]   if API_CREDENTIALS else 0
API_HASH = API_CREDENTIALS[0]["api_hash"] if API_CREDENTIALS else ""
