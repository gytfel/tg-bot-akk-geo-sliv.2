"""Identity-only links in a private bot chat. No Telegram sessions or login codes."""

import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from .access import Access, Binding

INVITE_TTL = 600
JOIN = re.compile(r"/start link_([a-zA-Z0-9_-]{22})")
EXPIRED = "Приглашение больше не действует. Создайте новое через /login."
LIMITS = "Привязка сохраняет только Telegram ID. Она не даёт доступа к перепискам и удалению."
PAGE = 6


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def back():
    return [button("‹ Главное меню", "home")]


@dataclass
class Invitation:
    owner: int
    expires: float
    guest: int | None = None
    accepted: bool = False


class Profiles:
    def __init__(self, bot: Bot, access: Access):
        self.bot = bot
        self.access = access
        self.invites: dict[str, Invitation] = {}

    async def screen(
        self, uid: int, mid: int | None, text: str, rows: list[list[InlineKeyboardButton]]
    ) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
        if mid is not None:
            try:
                await self.bot.edit_message_text(
                    text, chat_id=uid, message_id=mid, reply_markup=markup, parse_mode="HTML"
                )
                return
            except TelegramBadRequest as error:
                if "message is not modified" in error.message.lower():
                    return
                # Older messages may no longer be editable.
        await self.bot.send_message(uid, text, reply_markup=markup, parse_mode="HTML")

    def prune(self, uid: int | None = None) -> None:
        now = time.monotonic()
        for key, item in list(self.invites.items()):
            if item.expires <= now or (uid is not None and uid in (item.owner, item.guest)):
                del self.invites[key]

    async def link(self, uid: int, mid: int | None = None) -> None:
        rows = []
        mine = self.access.binding(uid)
        text = f"➕ <b>Привязать аккаунт</b>\n\nВаш Telegram ID — <code>{uid}</code>.\n"
        if mine:
            text += "Этот профиль уже привязан. Связь можно снять в разделе «Аккаунты»."
        else:
            text += "Выберите текущий профиль или подтвердите второй со своего другого аккаунта."
            rows.append([button("✅ Привязать этот аккаунт", f"bind:{uid}")])
        text += f"\n\n{LIMITS}\nКод входа и пароль Telegram сюда не отправляйте."
        rows += [
            [button("➕ Другой мой аккаунт", "invite")],
            [button("📂 Аккаунты", "accounts")],
            back(),
        ]
        await self.screen(uid, mid, text, rows)

    async def accounts(
        self, uid: int, mid: int | None = None, *, page: int = 0, note: str = ""
    ) -> None:
        owned = self.access.bindings(uid)
        mine = self.access.binding(uid)
        page = min(page, max(0, (len(owned) - 1) // PAGE))
        rows = []
        text = f"📂 <b>Аккаунты</b> · {len(owned)}\n\n"
        if note:
            text += note + "\n\n"
        if not owned and mine and mine.owner_id != uid:
            text = "📂 <b>Моя привязка</b>\n\n" + (note + "\n\n" if note else "")
            text += "Нажмите на привязку, чтобы просмотреть её или снять."
        elif not owned:
            text += "Список пуст. Нажмите «Привязать», чтобы добавить свой профиль."
        else:
            text += "Выберите профиль, чтобы посмотреть привязку или снять её."
            for item in owned[page * PAGE : (page + 1) * PAGE]:
                prefix = "Вы" if item.profile_id == uid else "Профиль"
                rows.append([button(f"{prefix} · {item.profile_id}", f"profile:{item.id}")])
            nav = []
            if page:
                nav.append(button("‹ Назад", f"accounts:{page - 1}"))
            if (page + 1) * PAGE < len(owned):
                nav.append(button("Далее ›", f"accounts:{page + 1}"))
            if nav:
                rows.append(nav)
        if mine and mine.owner_id != uid:
            text += f"\n\nЭтот профиль привязан к пульту {mine.owner_id}."
            rows.append([button(f"Моя привязка · {mine.owner_id}", f"profile:{mine.id}")])
        rows += [[button("➕ Привязать", "link")], back()]
        await self.screen(uid, mid, text + "\n\n" + LIMITS, rows)

    def _lookup(self, uid: int, link_id: int) -> Binding | None:
        mine = self.access.binding(uid)
        if mine and mine.id == link_id:
            return mine
        return next((row for row in self.access.bindings(uid) if row.id == link_id), None)

    async def profile(self, uid: int, mid: int, action: str, link_id: int) -> None:
        item = self._lookup(uid, link_id)
        if not item:
            await self.accounts(uid, mid, note="Эта привязка уже недоступна.")
        elif action == "profile":
            await self.screen(
                uid,
                mid,
                f"👤 <b>Профиль {item.profile_id}</b>\nПульт · {item.owner_id}\n\n"
                "Отвязка уберёт запись из списка. Аккаунт, его чаты и локальные сеансы сохранятся.",
                [
                    [button("Отвязать от пульта", f"unlink:{item.id}")],
                    [button("‹ Аккаунты", "accounts")],
                ],
            )
        else:
            removed = self.access.unbind(uid, item.id)
            if removed:
                other = item.owner_id if uid == item.profile_id else item.profile_id
                if uid != other:
                    with suppress(TelegramAPIError):
                        await self.bot.send_message(
                            other, f"Связь с профилем {uid} снята. Список — /accounts."
                        )
            await self.accounts(uid, mid, note="Привязка снята. Аккаунт сохранён.")

    async def invite(self, uid: int, mid: int) -> None:
        self.prune(uid)
        key = secrets.token_urlsafe(16)
        self.invites[key] = Invitation(uid, time.monotonic() + INVITE_TTL)
        command = f"/start link_{key}"
        copy = InlineKeyboardButton(
            text="📋 Скопировать команду", copy_text=CopyTextButton(text=command)
        )
        await self.screen(
            uid,
            mid,
            "🔗 <b>Другой мой аккаунт</b>\n\n"
            "1. Скопируйте команду ниже.\n"
            "2. В Telegram переключитесь на свой второй аккаунт, откройте этого же бота и вставьте команду.\n"
            "3. Подтвердите связь сначала там, затем в этом чате.\n\n"
            f"<code>{command}</code>\n\n"
            "Команда одноразовая, действует 10 минут. Не пересылайте её другим людям. "
            "Для обоих аккаунтов нужно одобрение администратора.",
            [[copy], [button("Отменить приглашение", f"pair:cancel:{key}")], back()],
        )

    def active(self, key: str) -> Invitation | None:
        self.prune()
        item = self.invites.get(key)
        if item and self.access.state(item.owner) == "approved":
            return item
        return None

    def reserve(self, uid: int, key: str) -> None:
        """Resume the consent screen after approval. This never grants access."""
        item = self.active(key)
        if item and item.guest is None and item.owner != uid:
            self.prune(uid)
            item.guest = uid

    async def join(self, uid: int, key: str) -> None:
        item = self.active(key)
        if not item or self.access.state(uid) != "approved" or item.guest not in (None, uid):
            await self.bot.send_message(uid, EXPIRED)
            return
        if item.owner == uid:
            await self.bot.send_message(
                uid, "Переключитесь на свой второй аккаунт и вставьте команду там."
            )
            return
        if self.access.binding(uid):
            await self.accounts(uid, note="Сначала снимите существующую привязку этого профиля.")
            return
        if item.accepted:
            await self.bot.send_message(uid, "Ожидается подтверждение в основном аккаунте.")
            return
        item.guest = uid
        await self.screen(
            uid,
            None,
            f"🔗 <b>Подтвердите привязку</b>\n\nВаш ID {uid} появится в списке пульта {item.owner}. "
            f"Подтверждайте, только если оба аккаунта ваши.\n\n{LIMITS}",
            [
                [
                    button("✅ Подтвердить", f"pair:accept:{key}"),
                    button("Отказаться", f"pair:cancel:{key}"),
                ]
            ],
        )

    async def confirm(self, uid: int, mid: int, action: str, key: str) -> None:
        item = self.active(key)
        if not item or uid not in (item.owner, item.guest):
            await self.screen(uid, mid, EXPIRED, [back()])
            return
        owner, guest = item.owner, item.guest
        if action == "cancel":
            del self.invites[key]
            await self.screen(uid, mid, "Приглашение отменено.", [back()])
            return
        if guest is None or self.access.state(guest) != "approved":
            await self.screen(uid, mid, EXPIRED, [back()])
            return
        if action == "accept" and uid == guest and not item.accepted:
            item.accepted = True
            try:
                await self.screen(
                    owner,
                    None,
                    f"🔗 <b>Добавить профиль {guest}?</b>\n\nСверьте ID со вторым аккаунтом. "
                    f"Если вы не начинали привязку, отклоните запрос.\n\n{LIMITS}",
                    [
                        [
                            button("✅ Привязать", f"pair:finish:{key}"),
                            button("Отклонить", f"pair:cancel:{key}"),
                        ]
                    ],
                )
            except TelegramAPIError:
                self.invites.pop(key, None)
                await self.screen(
                    uid, mid, "Не удалось доставить запрос. Создайте новое приглашение.", [back()]
                )
                return
            await self.screen(
                uid,
                mid,
                "Подтвердите привязку в основном аккаунте.",
                [[button("Отменить", f"pair:cancel:{key}")], back()],
            )
            return
        if action == "finish" and uid == owner and item.accepted:
            del self.invites[key]
            result = self.access.bind(owner, guest)
            if result:
                self.prune(guest)
                with suppress(TelegramAPIError):
                    await self.bot.send_message(
                        guest, f"Профиль привязан к пульту {owner}. Отвязать — /accounts."
                    )
                await self.accounts(uid, mid, note=f"✅ Профиль {guest} привязан.")
            else:
                await self.accounts(
                    uid, mid, note="Не удалось привязать профиль. Проверьте привязки и доступ."
                )
            return
        await self.bot.send_message(uid, "Этот шаг уже завершён или недоступен.")

    async def callback(self, uid: int, mid: int, data: str) -> bool:
        if data == "link":
            await self.link(uid, mid)
        elif data == "invite":
            await self.invite(uid, mid)
        elif data == f"bind:{uid}":
            record = self.access.bind(uid, uid)
            if record:
                self.prune(uid)
            note = (
                "✅ Этот аккаунт привязан."
                if record
                else "Проверьте прежнюю привязку или лимит аккаунтов."
            )
            await self.accounts(uid, mid, note=note)
        elif pages := re.fullmatch(r"accounts(?::([0-9]{1,3}))?", data):
            await self.accounts(uid, mid, page=int(pages[1] or 0))
        elif info := re.fullmatch(r"(profile|unlink):([1-9][0-9]{0,17})", data):
            await self.profile(uid, mid, info[1], int(info[2]))
        elif pair := re.fullmatch(r"pair:(accept|finish|cancel):([A-Za-z0-9_-]{22})", data):
            await self.confirm(uid, mid, pair[1], pair[2])
        else:
            return False
        return True
