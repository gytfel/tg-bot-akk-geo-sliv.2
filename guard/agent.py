"""Execute only requests independently verified in the owner's Telegram account."""

import asyncio
import time
from contextlib import suppress

from telethon import TelegramClient, events, functions, types

from . import protocol
from .local import Settings, SetupError, secret
from .operations import Result, execute
from .vault import Profile, Vault

HEARTBEAT = 20 * 60


def _plain_recent(message: types.Message, bot_id: int) -> bool:
    return (
        isinstance(message, types.Message)
        and message.chat_id == bot_id
        and message.is_private
        and not message.fwd_from
        and not message.edit_date
        and not message.via_bot_id
        and not message.via_business_bot_id
        and not message.from_scheduled
        and not message.offline
        and not message.media
        and not message.action
        and -5 <= time.time() - message.date.timestamp() <= 60
    )


class Agent:
    def __init__(
        self,
        settings: Settings,
        vault: Vault,
        controller: TelegramClient,
        bot: types.User,
        *,
        live: bool,
    ):
        if not vault.owner_id or vault.profiles[0].user_id != vault.owner_id:
            raise SetupError("Нет управляющего аккаунта. Выберите его командой primary.")
        if vault.bot_id != bot.id or not bot.bot:
            raise SetupError("ID бота не совпадает с привязкой.")
        self.settings = settings
        self.vault = vault
        self.controller = controller
        self.bot = bot
        self.live = live
        self.passwords: dict[int, str] = {}
        self.panel: protocol.Panel | None = None
        self.first_id = 0
        self.heartbeat = 0.0

    async def send(self, text: str):
        async with asyncio.timeout(30):
            return await self.controller.send_message(
                self.bot, text, parse_mode=None, link_preview=False, silent=True
            )

    async def publish(self, *, refresh: bool = False) -> None:
        if refresh and self.panel:
            await self.send(protocol.encode_panel(self.panel))
        else:
            panel = protocol.new_panel(
                [p.user_id for p in self.vault.profiles],
                self.live,
                sos_ready=self.vault.sos_ready(self.live),
            )
            sent = await self.send(protocol.encode_panel(panel))
            self.first_id = sent.id
            self.panel = panel
        self.heartbeat = time.monotonic() + HEARTBEAT

    async def _original(self, reply: types.Message) -> types.Message | None:
        # Bot API and MTProto use different message IDs. Resolve the quoted
        # message as seen by the controller; never trust text supplied by a bot.
        if not (
            _plain_recent(reply, self.bot.id)
            and not reply.out
            and reply.sender_id == self.bot.id
            and reply.reply_to_msg_id
            and self.first_id < reply.reply_to_msg_id < reply.id
            and not reply.reply_to.reply_to_peer_id
        ):
            return None
        async with asyncio.timeout(20):
            original = await self.controller.get_messages(self.bot, ids=reply.reply_to_msg_id)
        if (
            _plain_recent(original, self.bot.id)
            and original.id == reply.reply_to_msg_id
            and original.out
            # Telegram may omit from_id for an outgoing private message.
            and original.sender_id in (None, self.vault.owner_id)
            and original.date <= reply.date
        ):
            return original
        return None

    async def report(self, text: str) -> None:
        print(text, flush=True)
        if self.vault.owner_id:
            try:
                await self.send(text)
            except Exception:
                print("Не удалось отправить отчёт в Telegram. Результат показан выше.")

    async def request(self, reply: types.Message) -> None:
        """Single consumer; a successful match consumes the whole current panel."""
        panel = self.panel
        if not panel or reply.raw_text not in (protocol.ack(panel), protocol.REFRESH):
            return
        original = await self._original(reply)
        if not original:
            return
        text = original.raw_text
        if reply.raw_text == protocol.REFRESH:
            if text in ("/menu", "/sync"):
                await self.publish()
            return

        pairs = list(zip(panel.accounts, self.vault.profiles, strict=True))
        if protocol.is_password(text):
            self.panel = None
            accepted = panel.sos_ready and self.vault.consume_password(text, live=self.live)
            # This is the controller's own one-time token. Never delete an
            # arbitrary message ID specified in an incoming bot message.
            with suppress(Exception):
                async with asyncio.timeout(10):
                    await self.controller.delete_messages(self.bot, [original.id], revoke=True)
            if accepted:
                # Preserve the control channel until all other profiles have run.
                await self.report(
                    "Пароль SOS принят и погашен. Управляющий аккаунт будет последним."
                )
                for account, profile in [*pairs[1:], pairs[0]]:
                    await self._one(account, profile, "both")
            else:
                await self.report(
                    "SOS отклонён. Неверный или уже использованный пароль. Изменений нет."
                )
        else:
            choices = {
                protocol.button(action, account): (account, profile, action)
                for account, profile in pairs
                for action in protocol.ACTIONS
            }
            if text not in choices:
                return
            self.panel = None
            await self._one(*choices[text])
        if self.vault.owner_id:
            await self.publish()

    async def _one(self, account: protocol.Account, profile: Profile, action: str) -> None:
        uid = profile.user_id
        options = {"live": self.live, "two_factor": self.passwords.get(uid)}
        try:
            if uid == self.vault.owner_id:
                result = await execute(self.controller, uid, action, **options)
            else:
                async with self.settings.connect(profile) as client:
                    result = await execute(client, uid, action, **options)
        except Exception:
            result = Result("Нет подтверждения операции. Проверьте подключение и сеанс Telegram.")
        if result.deleted:
            self.passwords.pop(uid, None)
            self.vault.remove(profile)
        await self.report(f"{account.label} — {result.text}")

    async def prepare_two_factor(self) -> None:
        """Optional; only prompt in the owner's terminal, never via the bot."""
        for profile in self.vault.profiles:
            try:
                async with asyncio.timeout(60):
                    if profile.user_id == self.vault.owner_id:
                        state = await self.controller(functions.account.GetPasswordRequest())
                    else:
                        async with self.settings.connect(profile) as client:
                            state = await client(functions.account.GetPasswordRequest())
            except Exception:
                print(f"ID {profile.user_id} — не удалось проверить защиту.")
                continue
            if state.has_password:
                password = await asyncio.to_thread(
                    secret,
                    f"Двухэтапный пароль Telegram для ID {profile.user_id} (Enter пропустит): ",
                )
                if password:
                    self.passwords[profile.user_id] = password

    async def listen(self) -> None:
        inbox = asyncio.Queue(maxsize=16)

        async def receive(event):
            if (
                self.panel
                and not inbox.full()
                and event.raw_text in (protocol.ack(self.panel), protocol.REFRESH)
            ):
                inbox.put_nowait(event.message)

        self.controller.add_event_handler(
            receive, events.NewMessage(incoming=True, chats=[self.bot.id])
        )
        try:
            await self.publish()
            print("Меню отправлено. Оставьте программу включённой. Для остановки нажмите Ctrl+C.")
            while self.vault.owner_id and self.controller.is_connected():
                if time.monotonic() >= self.heartbeat:
                    await self.publish(refresh=True)
                try:
                    reply = await asyncio.wait_for(inbox.get(), timeout=5)
                except TimeoutError:
                    continue
                await self.request(reply)
            if self.vault.owner_id:
                raise SetupError("Соединение потеряно. Проверьте сеть и запустите программу снова.")
            print("Управляющий аккаунт удалён. Сеанс управления завершён.")
        finally:
            self.passwords.clear()
            self.controller.remove_event_handler(receive)
            if self.panel and self.vault.owner_id and self.controller.is_connected():
                with suppress(Exception):
                    async with asyncio.timeout(5):
                        await self.send(f"/offline {self.panel.key}")


async def run_agent(settings: Settings, vault: Vault, *, live: bool, ask_2fa: bool):
    if not vault.owner_id:
        raise SetupError(
            "Укажите управляющий аккаунт через primary или подключите свой через link."
        )
    async with settings.connect(vault.find(vault.owner_id), controller=True) as controller:
        bot = await settings.resolve(controller, vault.bot_id)
        agent = Agent(settings, vault, controller, bot, live=live)
        if ask_2fa:
            await agent.prepare_two_factor()
        await agent.listen()
