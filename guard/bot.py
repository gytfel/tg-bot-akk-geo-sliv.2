"""Telegram control menu. All destructive operations stay on the owner's device."""

import asyncio
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    ReplyParameters,
)

from . import protocol
from .access import Access, Member
from .protocol import Account, Panel

CANCEL = "Отмена"
PANEL_TTL = 3600
CHOICE_TTL = 120
PAGE_SIZE = 6
TABS = {"pending": "Заявки", "approved": "Допущены", "denied": "Отказано"}
STALE = "Выбор устарел. Откройте /menu и выберите действие заново."
LINK = (
    "Если программа уже запущена на вашем компьютере, остановите её сочетанием Ctrl+C. "
    "В папке проекта выполните python -m guard link или выберите пункт 2 в start.cmd. "
    "В терминале выберите вход по номеру или QR. Номер и код вводите только на своём компьютере. "
    "Сначала подключите аккаунт, с которого пишете боту. "
    "Для каждого следующего аккаунта повторите команду.\n\n"
    "Для проверки SOS заранее создайте одноразовый пароль командой python -m guard password. "
    "Затем запустите проверку командой python -m guard run.\n\n"
    "Не отправляйте в чат коды входа, пароль Telegram, QR-коды или файлы сессий."
)
SCOPE = (
    "В личных чатах с людьми, включая архив, история удаляется у обоих. "
    "Отдельные копии могут остаться. Группы и каналы не очищаются."
)
PROTECTION = (
    "Если включена двухэтапная защита, введите пароль на своём компьютере "
    "при запуске с --ask-2fa. Иначе чаты могут удалиться, а аккаунт останется."
)
PRIMARY = "После удаления управляющего аккаунта вы потеряете доступ к этому меню."
BUTTON_PREFIXES = tuple(
    prefix + label + " " for label in protocol.ACTIONS.values() for prefix in ("", "Тест · ")
)


@dataclass
class Choice:
    # None is the dedicated emergency flow. It never accepts account buttons.
    account: Account | None
    prompt_id: int
    expires: float


@dataclass
class Session:
    panel: Panel
    expires: float
    choice: Choice | None = None


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _decisions(member: Member) -> list[InlineKeyboardButton]:
    suffix = f"{member.user_id}:{member.revision}"
    row = []
    if member.state != "approved":
        row.append(_button(f"✅ Одобрить {member.user_id}", f"approved:{suffix}"))
    if member.state != "denied":
        label = "Отозвать доступ" if member.state == "approved" else "Отклонить"
        row.append(_button(f"⛔ {label} {member.user_id}", f"denied:{suffix}"))
    return row


def _fresh(message: Message) -> bool:
    return -5 <= time.time() - message.date.timestamp() <= 60


def _mode(panel: Panel) -> str:
    if panel.live:
        return "🔴 Реальный режим. Удаление необратимо."
    return "🧪 Проверка. Ничего не будет удалено."


def _title(account: Account) -> str:
    suffix = " · управляющий" if account.primary else ""
    return f"{account.label}{suffix}"


def _actions(account: Account) -> list[str]:
    return [protocol.button(action, account) for action in protocol.ACTIONS]


def _password_attempt(text: str) -> bool:
    return text.lstrip().upper().startswith(("SOS-", "TEST-"))


class Menu:
    def __init__(self, bot: Bot, access: Access):
        self.bot = bot
        self.access = access
        self.sessions: dict[int, Session] = {}
        self.cleanups: set[asyncio.Task] = set()

    async def erase_token(self, uid: int, message_id: int) -> None:
        # The owner's device needs the original message for up to 60s. Retain
        # only IDs, never the token, for fallback cleanup if it is offline.
        try:
            await asyncio.sleep(65)
        finally:
            with suppress(TelegramAPIError, OSError):
                await self.bot.delete_message(uid, message_id)

    async def close(self) -> None:
        for task in self.cleanups:
            task.cancel()
        await asyncio.gather(*self.cleanups, return_exceptions=True)

    def current(self, uid: int) -> Session | None:
        session = self.sessions.get(uid)
        if session and session.expires <= time.monotonic():
            del self.sessions[uid]
            return None
        return session

    async def dismiss(self, uid: int, text: str) -> None:
        await self.bot.send_message(uid, text, reply_markup=ReplyKeyboardRemove())

    async def erase(self, message: Message) -> None:
        with suppress(TelegramAPIError):
            await self.bot.delete_message(message.chat.id, message.message_id)

    async def cancel(self, uid: int) -> None:
        session = self.current(uid)
        if session and session.choice:
            session.choice = None
            await self.dismiss(uid, "Выбор отменён.")

    async def home(self, uid: int) -> None:
        rows = []
        session = self.current(uid)
        if session:
            panel = session.panel
            text = (
                f"{_mode(panel)}\n\nВыберите аккаунт. Рядом с номером показаны "
                "последние четыре цифры Telegram ID."
            )
            for account in panel.accounts:
                rows.append([_button(_title(account), f"pick:{panel.key}:{account.key}")])
            sos_label = "🆘 Удалить все мои аккаунты" if panel.live else "🧪 Проверить SOS"
            if not panel.sos_ready:
                sos_label = "🔒 Настроить SOS"
            rows.append([_button(sos_label, f"sos:{panel.key}")])
        else:
            text = (
                "Доступ открыт. Нет актуального списка аккаунтов. "
                "Запустите на своём компьютере python -m guard run и нажмите /menu. "
                "При первом запуске подключите свой аккаунт."
            )
        rows.append([_button("➕ Как подключить аккаунт", "link")])
        if uid == self.access.admin_id:
            rows.append([_button("Управление доступом", "list:pending:0")])
        await self.bot.send_message(
            uid, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )

    async def request(self, message: Message) -> None:
        uid = message.chat.id
        if self.access.request(uid):
            name = f" (@{message.from_user.username})" if message.from_user.username else ""
            row = _decisions(Member(uid, "pending", 1))
            # The admin can still find the request via /admin if delivery fails.
            with suppress(TelegramAPIError):
                await self.bot.send_message(
                    self.access.admin_id,
                    f"Заявка на доступ от ID {uid}{name}.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[row]),
                )
        if self.access.state(uid) == "pending":
            await self.dismiss(uid, f"Заявка ожидает одобрения. Ваш ID — {uid}.")
        else:
            await self.dismiss(uid, f"Доступ закрыт. Сообщите администратору свой ID — {uid}.")

    async def members(self, state: str, page: int) -> None:
        members = self.access.page(state, page * PAGE_SIZE, PAGE_SIZE + 1)
        rows = [[_button(title, f"list:{key}:0") for key, title in TABS.items()]]
        rows.extend(_decisions(member) for member in members[:PAGE_SIZE])
        nav = []
        if page:
            nav.append(_button("← Назад", f"list:{state}:{page - 1}"))
        if len(members) > PAGE_SIZE:
            nav.append(_button("Далее →", f"list:{state}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([_button("Мои аккаунты", "home")])
        heading = f"{TABS[state]} · {page + 1}" if members else f"{TABS[state]} · пусто"
        await self.bot.send_message(
            self.access.admin_id, heading, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )

    async def moderate(self, actor: int, data: str) -> None:
        listing = re.fullmatch(r"list:(pending|approved|denied):([0-9]{1,7})", data)
        decision = re.fullmatch(r"(approved|denied):([1-9][0-9]{0,15}):([0-9]{1,9})", data)
        if listing:
            await self.members(listing[1], int(listing[2]))
        elif decision:
            state, target, revision = decision.groups()
            uid = int(target)
            if not self.access.decide(actor, uid, int(revision), state):
                await self.bot.send_message(
                    actor, "Решение уже принято. Актуальный список — /admin."
                )
                return
            self.sessions.pop(uid, None)
            approved = state == "approved"
            status = "Доступ открыт" if approved else "Доступ закрыт"
            await self.bot.send_message(actor, f"{status} для ID {uid}. Управление — /admin.")
            with suppress(TelegramAPIError):
                if approved:
                    await self.home(uid)
                else:
                    await self.dismiss(uid, "Администратор закрыл доступ.")

    async def arm(self, uid: int, session: Session, account: Account | None) -> None:
        session.choice = None
        if account:
            prompt = (
                f"{_mode(session.panel)}\n{_title(account)}\n\n{SCOPE}\n"
                "При удалении только аккаунта переписка остаётся у собеседников. "
                "Кнопка «Удалить чаты и аккаунт» сначала очищает диалоги."
            )
            if session.panel.live:
                prompt += f"\n{PROTECTION}"
            if account.primary and session.panel.live:
                prompt += f"\n{PRIMARY}"
            prompt += (
                "\n\nЛюбая кнопка удаления сразу запускает действие. Выбор действует 2 минуты."
                if session.panel.live
                else "\n\nКнопки запустят только проверку. Выбор действует 2 минуты."
            )
            rows = [[KeyboardButton(text=label)] for label in (*_actions(account), CANCEL)]
            markup = ReplyKeyboardMarkup(
                keyboard=rows, resize_keyboard=True, one_time_keyboard=True
            )
        elif not session.panel.sos_ready:
            option = " --live" if session.panel.live else ""
            await self.dismiss(
                uid,
                "Пароль для этого режима ещё не выпущен или уже использован. "
                "Остановите локальную программу через Ctrl+C, затем выполните по очереди"
                f"\n\npython -m guard password{option}\npython -m guard run{option}\n\n"
                "Для удаления аккаунтов с двухэтапной защитой добавьте --ask-2fa к run --live. "
                "После изменения списка аккаунтов пароль нужно выпустить заново.",
            )
            return
        else:
            prefix = "SOS-" if session.panel.live else "TEST-"
            warning = (
                f"{PROTECTION}\n{PRIMARY}"
                if session.panel.live
                else "Проверка тоже погасит пароль SOS. После неё выпустите новый."
            )
            prompt = (
                f"{_mode(session.panel)}\n🆘 Аккаунтов под управлением — {len(session.panel.accounts)}.\n\n"
                "Для каждого аккаунта SOS сначала очищает чаты, затем удаляет аккаунт. "
                f"{SCOPE}\n{warning}\n\n"
                "Для запуска в течение 2 минут отправьте выпущенный заранее одноразовый "
                f"пароль, который начинается с {prefix}. "
                "Никогда не вводите здесь пароль Telegram или код входа. Для отмены — /cancel."
            )
            markup = ReplyKeyboardRemove()
        sent = await self.bot.send_message(uid, prompt, reply_markup=markup)
        session.choice = Choice(account, sent.message_id, time.monotonic() + CHOICE_TTL)

    async def callback(self, query: CallbackQuery) -> None:
        user, message, data = query.from_user, query.message, query.data or ""
        uid = user.id
        if (
            user.is_bot
            or not isinstance(message, Message)
            or message.chat.type != "private"
            or message.chat.id != uid
            or message.forward_origin
            or message.via_bot
            or not message.from_user
            or message.from_user.id != self.bot.id
            or self.access.state(uid) != "approved"
        ):
            await self.bot.answer_callback_query(query.id, text="Нет доступа. Откройте /start.")
            return
        await self.bot.answer_callback_query(query.id)
        await self.cancel(uid)
        if data == "home":
            await self.home(uid)
        elif data == "link":
            await self.bot.send_message(uid, LINK)
        elif data.startswith(("list:", "approved:", "denied:")):
            if uid == self.access.admin_id:
                await self.moderate(uid, data)
        else:
            session = self.current(uid)
            if session:
                panel = session.panel
                if data == f"sos:{panel.key}":
                    await self.arm(uid, session, None)
                    return
                for account in panel.accounts:
                    if data == f"pick:{panel.key}:{account.key}":
                        await self.arm(uid, session, account)
                        return
            await self.dismiss(uid, STALE)

    async def update_panel(self, message: Message) -> None:
        uid, text = message.chat.id, message.text
        if not _fresh(message):
            return
        session = self.current(uid)
        if session and protocol.is_offline(text, session.panel):
            del self.sessions[uid]
            await self.dismiss(uid, "Программа остановлена. Для подключения — /menu.")
            return
        panel = protocol.parse_panel(text)
        if panel is None:
            return
        expiry = time.monotonic() + PANEL_TTL
        if session and session.panel == panel:
            session.expires = expiry
            return
        await self.cancel(uid)
        self.sessions[uid] = Session(panel, expiry)
        await self.home(uid)

    async def execute(self, message: Message) -> None:
        uid, text = message.chat.id, message.text
        session = self.current(uid)
        password = bool(session and protocol.is_password(text, live=session.panel.live))
        choice = session.choice if session else None
        if choice:
            matches = text in _actions(choice.account) if choice.account else password
            if matches and message.message_id > choice.prompt_id:
                session.choice = None
                if choice.expires > time.monotonic() and _fresh(message):
                    # Consume BEFORE I/O. The device verifies the reply and rotates
                    # panel keys. Never retry an authorization on delivery failure.
                    del self.sessions[uid]
                    if password:
                        task = asyncio.create_task(self.erase_token(uid, message.message_id))
                        self.cleanups.add(task)
                        task.add_done_callback(self.cleanups.discard)
                    await self.bot.send_message(
                        uid,
                        protocol.ack(session.panel),
                        reply_parameters=ReplyParameters(message_id=message.message_id),
                        reply_markup=ReplyKeyboardRemove(),
                    )
                    return
        attempt = _password_attempt(text)
        if attempt or text.startswith(BUTTON_PREFIXES):
            if session:
                session.choice = None
            if attempt:
                await self.erase(message)
            if attempt and not password:
                await self.dismiss(uid, "Неверный формат пароля SOS. Начните заново через /menu.")
            else:
                await self.dismiss(uid, STALE)

    async def message(self, message: Message) -> None:
        uid, user, text = message.chat.id, message.from_user, message.text
        if (
            not text
            or not user
            or user.is_bot
            or user.id != uid
            or message.chat.type != "private"
            or message.forward_origin
            or message.forward_date
            or message.via_bot
            or message.edit_date
            or message.sender_chat
            or message.sender_business_bot
            or message.is_from_offline
        ):
            return
        control = text.startswith(("/panel ", "/offline "))
        approved = self.access.state(uid) == "approved"
        if control or (not approved and _password_attempt(text)):
            await self.erase(message)
        if text == "/id":
            await self.bot.send_message(uid, f"Ваш Telegram ID — {uid}.")
            return
        if not self.access.admin_id:
            if text == "/start":
                await self.bot.send_message(
                    uid,
                    "Вход закрыт. Узнайте свой ID через /id, укажите ADMIN_ID "
                    "в настройках бота и перезапустите его.",
                )
            return
        if not approved:
            if text == "/start":
                await self.request(message)
            elif text in ("/menu", "/admin"):
                await self.dismiss(uid, "Нет доступа. Подайте заявку через /start.")
            return
        if control:
            await self.update_panel(message)
        elif text in ("/start", "/menu", "/admin", "/cancel", CANCEL):
            await self.cancel(uid)
            if text == "/admin" and uid == self.access.admin_id:
                await self.members("pending", 0)
            elif text == "/menu" and not self.current(uid):
                await self.bot.send_message(
                    uid,
                    protocol.REFRESH,
                    reply_parameters=ReplyParameters(message_id=message.message_id),
                    reply_markup=ReplyKeyboardRemove(),
                )
            else:
                await self.home(uid)
        else:
            await self.execute(message)


async def serve(token: str, admin_id: int, db_path: Path) -> None:
    access = Access(db_path, admin_id)
    try:
        async with Bot(token) as bot:
            menu = Menu(bot, access)
            dispatcher = Dispatcher(disable_fsm=True)
            dispatcher.message.register(menu.message)
            dispatcher.callback_query.register(menu.callback)
            # Preserve update order for opt-in, revocation, cancellation and execution.
            try:
                await dispatcher.start_polling(bot, handle_as_tasks=False, close_bot_session=False)
            finally:
                await menu.close()
    finally:
        access.close()
