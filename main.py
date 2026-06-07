import asyncio
import sys

from bot.bot import start_aiogram
from userbot.client import start_telethon


async def main():
    print("=" * 50)
    print("Logger запущен")
    print("=" * 50)
    await asyncio.gather(start_aiogram(), start_telethon())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
