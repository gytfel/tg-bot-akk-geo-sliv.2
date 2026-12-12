"""Exercise a whole conversation with both Telegram transports replaced."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Message, User
from telethon import functions, types

from guard.access import Access
from guard.agent import Agent
from guard.bot import Menu
from guard.local import Settings
from guard.vault import Profile, Vault

ADMIN = 110000
OWNER = 229876
BOT = 330000


def _message(uid, number, text, *, incoming=False):
    return Message(
        message_id=number,
        date=datetime.now(UTC),
        chat=Chat(id=uid, type="private"),
        from_user=User(id=BOT if incoming else uid, first_name="local", is_bot=incoming),
        text=text,
    )


def _tap(uid, data):
    return CallbackQuery(
        id="1",
        chat_instance="2",
        data=data,
        from_user=User(id=uid, first_name="local", is_bot=False),
        message=_message(uid, 13, "меню", incoming=True),
    )


def _client(live):
    client = AsyncMock()
    client.send_message.return_value = SimpleNamespace(id=100)
    client.get_me.return_value = types.User(OWNER, is_self=True)
    client.side_effect = (
        [types.messages.AffectedHistory(pts=1, pts_count=1, offset=0)] if live else []
    )

    async def dialogs(*, limit, folder):
        yield SimpleNamespace(
            entity=types.User(525),
            input_entity=types.InputPeerUser(525, 70),
            dialog=SimpleNamespace(top_message=33),
        )

    client.iter_dialogs = Mock(side_effect=dialogs)
    return client


@pytest.mark.parametrize("live", (False, True))
async def test_from_access_request_to_device_report(tmp_path, live):
    access = Access(tmp_path / "bot.db", ADMIN)
    api = Mock(spec=Bot, id=BOT)
    api.send_message.return_value = _message(OWNER, 16, "действия", incoming=True)
    menu = Menu(api, access)
    try:
        await menu.message(_message(OWNER, 10, "/start"))
        admin_markup = api.send_message.await_args_list[0].kwargs["reply_markup"]
        await menu.callback(_tap(ADMIN, admin_markup.inline_keyboard[0][0].callback_data))
        assert access.state(OWNER) == "approved"

        vault = Vault.create(tmp_path / "guard.vault", "sufficiently long phrase", BOT)
        vault.add(Profile(OWNER, "local-only"))
        client = _client(live)
        agent = Agent(
            Settings(100, "unused", "botname"), vault, client, types.User(BOT, bot=True), live=live
        )
        await agent.publish()
        encoded = client.send_message.await_args.args[1]
        await menu.message(_message(OWNER, 12, encoded))
        assert menu.current(OWNER).panel == agent.panel
        accounts = api.send_message.await_args.kwargs["reply_markup"]
        await menu.callback(_tap(OWNER, accounts.inline_keyboard[0][0].callback_data))
        actions = api.send_message.await_args.kwargs["reply_markup"]
        command = actions.keyboard[0][0].text
        await menu.message(_message(OWNER, 17, command))
        delivery = api.send_message.await_args
        assert delivery.kwargs["reply_parameters"].message_id == 17

        # In the owner's Telegram session the same message has a different ID.
        now = datetime.now(UTC)
        client.get_messages.return_value = types.Message(
            id=110,
            peer_id=types.PeerUser(BOT),
            out=True,
            message=command,
            date=now,
        )
        response = types.Message(
            id=111,
            peer_id=types.PeerUser(BOT),
            out=False,
            message=delivery.args[1],
            date=now,
            reply_to=types.MessageReplyHeader(reply_to_msg_id=110),
        )
        await agent.request(response)
        await agent.request(response)
        report = client.send_message.await_args_list[1].args[1]
        assert "№1 •9876" in report
        if live:
            assert "1 из 1" in report
            client.assert_awaited_once()
            rpc = client.await_args.args[0]
            assert isinstance(rpc, functions.messages.DeleteHistoryRequest)
            assert rpc.peer.user_id == 525 and rpc.revoke and rpc.max_id == 33
        else:
            assert "Пробный режим" in report
            client.assert_not_awaited()
        fresh = client.send_message.await_args.args[1]
        assert fresh != encoded
        await menu.message(_message(OWNER, 21, fresh))
        assert menu.current(OWNER).panel == agent.panel
    finally:
        await menu.close()
        access.close()
