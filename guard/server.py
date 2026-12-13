"""Profile menu only. systemd provides read-only credentials and the SQLite directory."""

import asyncio
import logging
import os
import re
import socket
import sys
from contextlib import closing
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramConflictError, TelegramNotFound, TelegramUnauthorizedError

from .access import Access
from .bot import Menu, poll

CONFIG_ERROR = 78


def settings() -> tuple[str, int]:
    path = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "bot.env"
    config = dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())
    token, admin = config["BOT_TOKEN"], config["ADMIN_ID"]
    if not re.fullmatch(r"[1-9][0-9]+:[A-Za-z0-9_-]{20,}", token) or not re.fullmatch(
        r"0|[1-9][0-9]{0,15}", admin
    ):
        raise ValueError
    return token, int(admin)


def ready() -> None:
    address = os.environ["NOTIFY_SOCKET"]
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"READY=1", address)


async def report_conflicts(make_request, bot, method):
    # The polling loop retries conflicts internally. Keep a safe diagnostic in journald.
    try:
        return await make_request(bot, method)
    except TelegramConflictError:
        print("Конфликт получения сообщений. Остановите другие копии бота и проверьте вебхук.")
        raise


async def run() -> int:
    try:
        token, admin = settings()
        storage = Path(os.environ["STATE_DIRECTORY"])
    except (KeyError, ValueError, OSError):
        print("Проверьте настройки службы. Для замены токена или ID используйте --configure.")
        return CONFIG_ERROR

    async with Bot(token) as bot:
        bot.session.middleware(report_conflicts)
        me = await bot.me()
        if (await bot.get_webhook_info()).url:
            print("У бота уже есть вебхук. Он сохранён. Для проверки выберите отдельного бота.")
            return CONFIG_ERROR
        # Keep approvals tied to Telegram's bot ID, including after token rotation.
        with closing(Access(storage / f"access-{me.id}.sqlite", admin)) as access:
            menu = Menu(bot, access, profiles_only=True)
            print(f"Telegram подтвердил бота @{me.username}. Проверка в личном чате — /start.")
            if not admin:
                print("Вход пока закрыт. Узнайте свой ID через /id и запустите --configure.")
            ready()
            await poll(menu)
    return 0


def main() -> int:
    # Telegram exceptions can include request URLs or message contents.
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(run())
    except (TelegramUnauthorizedError, TelegramNotFound):
        print("Telegram отклонил BOT_TOKEN. Запустите установщик с --configure.")
        return CONFIG_ERROR
    except Exception as error:
        print(f"Ошибка запуска или связи с Telegram ({type(error).__name__}).")
        return 1


if __name__ == "__main__":
    sys.exit(main())
