"""Telegram user connections on the owner's computer."""

import asyncio
import os
import re
import sys
import warnings
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from getpass import GetPassWarning, getpass

import qrcode
from telethon import TelegramClient, errors, types
from telethon.sessions import StringSession

from .vault import Profile


class SetupError(Exception):
    """A user-readable failure excluding any secret values."""


def secret(prompt: str) -> str:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SetupError("Для секретов нужен локальный интерактивный терминал.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            return getpass(prompt)
        except GetPassWarning:
            raise SetupError(
                "Терминал не поддерживает скрытый ввод. Откройте обычный терминал."
            ) from None


@dataclass(frozen=True, repr=False)
class Settings:
    api_id: int
    api_hash: str
    username: str

    @classmethod
    def load(cls):
        api_id, api_hash = os.getenv("API_ID", ""), os.getenv("API_HASH", "")
        username = os.getenv("BOT_USERNAME", "").lstrip("@")
        if not re.fullmatch("[1-9][0-9]{0,9}", api_id) or not re.fullmatch(
            "[0-9a-fA-F]{32}", api_hash
        ):
            raise SetupError("Укажите свои API_ID и API_HASH из my.telegram.org в .env.")
        if not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{3,31}", username):
            raise SetupError("Укажите имя бота в BOT_USERNAME в .env.")
        return cls(int(api_id), api_hash, username)

    @asynccontextmanager
    async def connect(self, profile: Profile | None = None, *, controller: bool = False):
        client = TelegramClient(
            StringSession(profile.session if profile else None),
            self.api_id,
            self.api_hash,
            device_model="Guard (local)",
            request_retries=0 if profile else 3,
            connection_retries=2,
            auto_reconnect=False,
            flood_sleep_threshold=0,
            raise_last_call_error=True,
            receive_updates=controller or profile is None,
        )
        try:
            async with asyncio.timeout(45):
                await client.connect()
                if profile:
                    me = await client.get_me()
                    if not valid_user(me) or me.id != profile.user_id:
                        raise SetupError("Сеанс истёк или принадлежит другому аккаунту.")
            yield client
        finally:
            if client.is_connected():
                await client.disconnect()

    async def resolve(self, client: TelegramClient, expected: int | None = None) -> types.User:
        async with asyncio.timeout(30):
            bot = await client.get_entity("@" + self.username)
        if not isinstance(bot, types.User) or not bot.bot or bot.deleted:
            raise SetupError("BOT_USERNAME не соответствует действующему боту.")
        if expected is not None and bot.id != expected:
            raise SetupError("Изменился ID бота. Запуск отменён. Проверьте BOT_USERNAME.")
        return bot


def valid_user(me) -> bool:
    return isinstance(me, types.User) and not me.bot and not me.deleted


async def _qr_login(client: TelegramClient):
    print(
        "В своём приложении Telegram откройте Настройки → Устройства → "
        "Подключить устройство. Сканируйте QR только на своём компьютере. "
        "Никому не показывайте его."
    )
    qr = await client.qr_login()
    for attempt in range(3):
        if attempt:
            await qr.recreate()
        code = qrcode.QRCode(border=4)
        code.add_data(qr.url)
        code.print_ascii(invert=True)
        try:
            return await qr.wait()
        except TimeoutError:
            continue
    raise SetupError("Время входа истекло. Запустите команду ещё раз.")


def _prompt_phone() -> str:
    print(
        "Вход в свой аккаунт. Номер и код вводятся только в этом терминале. "
        "Ввод скрыт. Чтобы отменить, оставьте поле пустым."
    )
    phone = re.sub(r"[ ()\-]", "", secret("Ваш номер с кодом страны, начиная с +: ").strip())
    if not phone:
        raise SetupError("Вход отменён.")
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", phone):
        raise SetupError("Проверьте номер. Начните с + и кода страны, затем введите номер.")
    confirm = input(f"Запросить код для номера ••••{phone[-4:]}? Введите 1 для подтверждения: ")
    if confirm.strip() != "1":
        raise SetupError("Запрос отменён.")
    return phone


async def _phone_login(client: TelegramClient):
    phone = await asyncio.to_thread(_prompt_phone)
    async with asyncio.timeout(45):
        sent = await client.send_code_request(phone)
    if not isinstance(sent, types.auth.SentCode) or not sent.phone_code_hash:
        raise SetupError("Telegram не подтвердил запрос кода. Попробуйте вход по QR.")
    if isinstance(sent.type, types.auth.SentCodeTypeApp):
        print(
            "Откройте служебный чат «Telegram» в нужном аккаунте на устройстве, где вы уже вошли."
        )
    elif isinstance(sent.type, types.auth.SentCodeTypeSms):
        print("Telegram выбрал SMS. Проверьте сообщения на телефоне.")
    elif isinstance(sent.type, types.auth.SentCodeTypeCall):
        print("Telegram выбрал телефонный звонок. Дождитесь звонка с кодом.")
    else:
        raise SetupError("Telegram выбрал другой способ подтверждения. Используйте вход по QR.")

    for attempt in range(3):
        # With an empty code Telethon would request a new one. Never resend here.
        code = (
            await asyncio.to_thread(secret, "Код входа Telegram (только здесь, не в чате): ")
        ).strip()
        if not code:
            raise SetupError("Вход отменён.")
        if re.fullmatch(r"[0-9]+", code) and len(code) == sent.type.length:
            try:
                async with asyncio.timeout(45):
                    return await client.sign_in(
                        phone=phone, code=code, phone_code_hash=sent.phone_code_hash
                    )
            except errors.PhoneCodeInvalidError:
                pass
        if attempt < 2:
            print("Проверьте код и введите его ещё раз. Новый код не запрашивался.")
    raise SetupError("Код не принят. Вход остановлен.")


async def _login(client: TelegramClient, method: str):
    try:
        try:
            if method == "phone":
                return await _phone_login(client)
            if method == "qr":
                return await _qr_login(client)
            raise SetupError("Неизвестный способ входа.")
        except errors.SessionPasswordNeededError:
            password = await asyncio.to_thread(
                secret, "Двухэтапный пароль Telegram (только в терминале): "
            )
            if not password:
                raise SetupError("Вход отменён.") from None
            async with asyncio.timeout(45):
                return await client.sign_in(password=password)
    except errors.PasswordHashInvalidError:
        raise SetupError("Telegram отклонил двухэтапный пароль.") from None
    except (errors.PhoneCodeExpiredError, errors.PhoneCodeHashEmptyError):
        raise SetupError("Код больше не действует. Начните подключение заново.") from None
    except (errors.PhoneNumberInvalidError, errors.PhoneNumberUnoccupiedError):
        raise SetupError("Проверьте номер. Подключить можно только существующий аккаунт.") from None
    except errors.FloodWaitError as exc:
        raise SetupError(
            f"Telegram просит подождать {exc.seconds} с. до следующей попытки."
        ) from None
    except (errors.PhoneNumberFloodError, errors.PhonePasswordFloodError):
        raise SetupError("Telegram ограничил попытки входа. Попробуйте позже.") from None
    except errors.SendCodeUnavailableError:
        raise SetupError("Telegram не может отправить код. Попробуйте вход по QR.") from None
    except errors.ApiIdInvalidError:
        raise SetupError("Telegram отклонил API_ID или API_HASH. Проверьте .env.") from None
    except TimeoutError:
        raise SetupError("Нет ответа от Telegram. Проверьте соединение.") from None


@asynccontextmanager
async def enroll(settings: Settings, method: str = "qr"):
    """Revoke the new session if the owner declines, or a vault write fails."""
    async with settings.connect() as client:
        saved = False
        try:
            me = await _login(client, method)
            if not valid_user(me):
                raise SetupError("Нужен личный аккаунт Telegram.")
            session = client.session.save()
            if not session:
                raise SetupError("Telegram не выдал сеанс.")
            yield client, Profile(me.id, session)
            saved = True
        finally:
            if not saved:
                with suppress(Exception):
                    async with asyncio.timeout(10):
                        await client.log_out()
                print("Вход не сохранён. Проверьте список устройств в Telegram.")
