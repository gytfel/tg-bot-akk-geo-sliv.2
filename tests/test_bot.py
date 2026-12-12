from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, ReplyKeyboardRemove, Update, User

from guard import protocol
from guard.access import Access
from guard.bot import Menu, serve

ADMIN, OWNER, OTHER, BOT = 111, 222, 333, 444
PASSWORD = "SOS-ABCDE-FGHIJ-KLMNO-PQRST"


def user(uid: int) -> User:
    return User(id=uid, is_bot=uid == BOT, first_name="User")


def message(uid, text, *, number=11, age=0, **options):
    return Message(
        message_id=number,
        chat=options.pop("chat", Chat(id=uid, type="private")),
        date=datetime.now(UTC) - timedelta(seconds=age),
        from_user=options.pop("from_user", user(uid)),
        text=text,
        **options,
    )


def callback(uid, data, *, chat_id=None):
    return CallbackQuery(
        id="abc",
        chat_instance="abc",
        from_user=user(uid),
        data=data,
        message=message(chat_id or uid, "menu", number=9, from_user=user(BOT)),
    )


@pytest.fixture
def menu(tmp_path):
    access = Access(tmp_path / "admission.db", ADMIN)
    bot = Mock(spec=Bot, id=BOT)
    bot.send_message.return_value = message(OWNER, "prompt", number=10, from_user=user(BOT))
    yield Menu(bot, access)
    access.close()


def sent(menu, uid):
    return [call.args[1] for call in menu.bot.send_message.call_args_list if call.args[0] == uid]


async def ready(menu, uid=OWNER, *, live=True):
    menu.access.request(uid)
    assert menu.access.decide(ADMIN, uid, 1, "approved")
    panel = protocol.new_panel([uid, uid + 100], live=live, sos_ready=True)
    await menu.message(message(uid, protocol.encode_panel(panel)))
    assert menu.current(uid).panel == panel
    return panel


async def pick(menu, panel, index=0):
    account = panel.accounts[index]
    await menu.callback(callback(OWNER, f"pick:{panel.key}:{account.key}"))
    return account


async def test_no_admin_no_access_even_with_existing_db(menu, tmp_path):
    await ready(menu)
    disabled = Access(tmp_path / "admission.db", 0)
    try:
        bootstrap = Menu(menu.bot, disabled)
        await bootstrap.message(message(OWNER, "/start"))
        assert "ADMIN_ID" in sent(bootstrap, OWNER)[-1]
        await bootstrap.message(message(OWNER, "/id"))
        assert str(OWNER) in sent(bootstrap, OWNER)[-1]
        await bootstrap.message(message(OTHER, "/start"))
        assert menu.access.state(OTHER) is None
        assert disabled.state(OWNER) is None
        assert not disabled.decide(0, OWNER, 2, "denied")
    finally:
        disabled.close()


async def test_requests_admin_only_idempotency_and_persistence(menu, tmp_path):
    await menu.message(message(OWNER, "/start"))
    await menu.message(message(OWNER, "/start"))
    assert len(sent(menu, ADMIN)) == 1
    assert menu.access.state(OWNER) == "pending"
    await menu.message(message(ADMIN, "/admin"))
    markup = menu.bot.send_message.call_args.kwargs["reply_markup"]
    allow, reject = [button.callback_data for button in markup.inline_keyboard[1]]
    await menu.callback(callback(OWNER, allow))
    await menu.callback(callback(ADMIN, allow, chat_id=OTHER))
    assert menu.access.state(OWNER) == "pending"
    await menu.callback(callback(ADMIN, reject))
    await menu.callback(callback(ADMIN, allow))
    assert menu.access.state(OWNER) == "denied"
    await menu.message(message(OWNER, "/start"))
    assert "закрыт" in sent(menu, OWNER)[-1]
    await menu.callback(callback(ADMIN, "list:denied:0"))
    markup = menu.bot.send_message.call_args.kwargs["reply_markup"]
    await menu.callback(callback(ADMIN, markup.inline_keyboard[1][0].callback_data))
    copy = Access(tmp_path / "admission.db", ADMIN)
    try:
        assert copy.state(OWNER) == "approved"
        assert not copy.decide(OTHER, OWNER, 3, "denied")
        assert not copy.decide(ADMIN, ADMIN, 1, "denied")
    finally:
        copy.close()


async def test_revoke_cancels_choice_even_after_reapproval(menu):
    panel = await ready(menu)
    account = await pick(menu, panel)
    await menu.callback(callback(ADMIN, f"denied:{OWNER}:2"))
    assert not menu.current(OWNER)
    await menu.message(message(OWNER, protocol.encode_panel(panel)))
    assert not menu.current(OWNER)
    await menu.callback(callback(ADMIN, f"approved:{OWNER}:3"))
    await menu.message(message(OWNER, protocol.button("delete", account)))
    assert protocol.ack(panel) not in sent(menu, OWNER)


@pytest.mark.parametrize("action", protocol.ACTIONS)
@pytest.mark.parametrize("live", (True, False))
async def test_choice_is_single_use_and_reply_bound_to_owner(menu, action, live):
    panel = await ready(menu, live=live)
    menu.bot.delete_message.assert_awaited_once_with(OWNER, 11)
    account = await pick(menu, panel, 1)
    keyboard = menu.bot.send_message.call_args.kwargs["reply_markup"].keyboard
    expected = [protocol.button(item, account) for item in protocol.ACTIONS]
    assert [row[0].text for row in keyboard[:3]] == expected
    final = message(OWNER, protocol.button(action, account), number=13)
    await menu.message(final)
    sent_call = menu.bot.send_message.call_args
    assert sent_call.args == (OWNER, protocol.ack(panel))
    assert sent_call.kwargs["reply_parameters"].message_id == 13
    assert isinstance(sent_call.kwargs["reply_markup"], ReplyKeyboardRemove)
    await menu.message(final)
    assert len([s for s in sent(menu, OWNER) if s == protocol.ack(panel)]) == 1
    assert not menu.current(OWNER)


async def test_no_execution_without_correct_owner_and_account(menu):
    panel = await ready(menu)
    await ready(menu, OTHER)
    await menu.callback(callback(OTHER, f"sos:{panel.key}"))
    await menu.callback(callback(ADMIN, f"sos:{panel.key}"))
    assert not menu.current(OTHER).choice
    assert not menu.current(ADMIN)
    await pick(menu, panel)
    await menu.message(message(OWNER, protocol.button("chats", panel.accounts[1])))
    assert protocol.ack(panel) not in sent(menu, OWNER)


async def test_only_password_in_sos_flow(menu):
    panel = await ready(menu)
    await pick(menu, panel)
    await menu.message(message(OWNER, PASSWORD, number=29))
    menu.bot.delete_message.assert_awaited_with(OWNER, 29)
    await menu.callback(callback(OWNER, f"sos:{panel.key}"))
    await menu.message(message(OWNER, protocol.button("delete", panel.accounts[0])))
    assert protocol.ack(panel) not in sent(menu, OWNER)
    await menu.callback(callback(OWNER, f"sos:{panel.key}"))
    await menu.message(message(OWNER, "123456"))
    assert protocol.ack(panel) not in sent(menu, OWNER)
    await menu.message(message(OWNER, PASSWORD, number=100))
    assert sent(menu, OWNER)[-1] == protocol.ack(panel)
    assert (OWNER, 100) not in [call.args for call in menu.bot.delete_message.call_args_list]


@pytest.mark.parametrize(
    "options",
    [
        {"age": 70},
        {"age": -10},
        {"number": 9},
        {"edit_date": int(datetime.now(UTC).timestamp())},
        {"forward_date": datetime.now(UTC)},
        {"chat": Chat(id=-1234, type="group")},
        {"from_user": user(OTHER)},
        {"from_user": user(BOT)},
        {"via_bot": user(BOT)},
        {"is_from_offline": True},
    ],
)
async def test_untrusted_or_old_commands_ignored(menu, options):
    panel = await ready(menu)
    account = await pick(menu, panel)
    await menu.message(message(OWNER, protocol.button("both", account), **options))
    assert protocol.ack(panel) not in sent(menu, OWNER)


@pytest.mark.parametrize("cancel", ("/cancel", "Отмена", "/menu", "/start", "timeout", "rotate"))
async def test_invalidation(menu, cancel):
    panel = await ready(menu)
    account = await pick(menu, panel)
    if cancel == "timeout":
        menu.current(OWNER).choice.expires = 0
    elif cancel == "rotate":
        new_panel = protocol.new_panel([OWNER], live=False)
        await menu.message(message(OWNER, protocol.encode_panel(new_panel)))
    else:
        await menu.message(message(OWNER, cancel))
    await menu.message(message(OWNER, protocol.button("delete", account)))
    assert protocol.ack(panel) not in sent(menu, OWNER)


async def test_heartbeat_offline_and_refresh(menu):
    panel = await ready(menu)
    account = await pick(menu, panel)
    previous = menu.current(OWNER).expires
    count = len(sent(menu, OWNER))
    await menu.message(message(OWNER, protocol.encode_panel(panel)))
    assert menu.current(OWNER).expires > previous
    assert menu.current(OWNER).choice.account == account
    assert len(sent(menu, OWNER)) == count
    await menu.message(message(OWNER, "/offline unrelated"))
    assert menu.current(OWNER)
    await menu.message(message(OWNER, f"/offline {panel.key}"))
    assert not menu.current(OWNER)
    await menu.message(message(OWNER, "/menu", number=99))
    assert sent(menu, OWNER)[-1] == protocol.REFRESH
    assert menu.bot.send_message.call_args.kwargs["reply_parameters"].message_id == 99


async def test_expired_panel_and_delayed_offline(menu):
    panel = await ready(menu)
    menu.current(OWNER).expires = 0
    await pick(menu, panel)
    assert not menu.current(OWNER)
    assert "/menu" in sent(menu, OWNER)[-1]
    await menu.message(message(OWNER, protocol.encode_panel(panel), age=100))
    assert not menu.current(OWNER)


async def test_failed_ack_cannot_be_replayed(menu):
    panel = await ready(menu)
    account = await pick(menu, panel)
    menu.bot.send_message.side_effect = OSError()
    with pytest.raises(OSError):
        await menu.message(message(OWNER, protocol.button("delete", account)))
    assert not menu.current(OWNER)


async def test_delete_expired_unapproved_and_malformed_sos_messages(menu):
    await menu.message(message(OTHER, PASSWORD))
    menu.bot.delete_message.assert_awaited_with(OTHER, 11)
    panel = await ready(menu)
    await menu.callback(callback(OWNER, f"sos:{panel.key}"))
    menu.current(OWNER).choice.expires = 0
    await menu.message(message(OWNER, PASSWORD, number=21))
    menu.bot.delete_message.assert_awaited_with(OWNER, 21)
    await menu.message(message(OWNER, "SOS-INVALID", number=22))
    menu.bot.delete_message.assert_awaited_with(OWNER, 22)
    assert protocol.ack(panel) not in sent(menu, OWNER)


async def test_polling_routes_only_new_messages_and_callbacks(tmp_path, monkeypatch):
    async def polling(dispatcher, bot, **options):
        assert not options["handle_as_tasks"]
        assert set(dispatcher.resolve_used_update_types()) == {"message", "callback_query"}
        bot.send_message = AsyncMock()
        await dispatcher.feed_update(bot, Update(update_id=1, message=message(OWNER, "/start")))
        assert bot.send_message.await_count == 2
        decision = callback(ADMIN, f"approved:{OWNER}:1")
        bot.answer_callback_query = AsyncMock()
        await dispatcher.feed_update(bot, Update(update_id=2, callback_query=decision))
        assert bot.send_message.call_args.args[0] == OWNER
        assert "Доступ открыт" in bot.send_message.call_args.args[1]

    monkeypatch.setattr(Dispatcher, "start_polling", polling)
    await serve(f"{BOT}:placeholder", ADMIN, tmp_path / "access.sqlite")


async def test_sos_requires_right_mode_and_available_password(menu):
    panel = await ready(menu, live=False)
    await menu.callback(callback(OWNER, f"sos:{panel.key}"))
    await menu.message(message(OWNER, PASSWORD, number=25))
    assert protocol.ack(panel) not in sent(menu, OWNER)
    menu.bot.delete_message.assert_awaited_with(OWNER, 25)
    unavailable = protocol.new_panel([OWNER], live=True, sos_ready=False)
    await menu.message(message(OWNER, protocol.encode_panel(unavailable)))
    await menu.callback(callback(OWNER, f"sos:{unavailable.key}"))
    assert not menu.current(OWNER).choice
    assert "password --live" in sent(menu, OWNER)[-1]


async def test_fallback_password_erasure_if_device_offline(menu):
    import asyncio

    panel = await ready(menu)
    await menu.callback(callback(OWNER, f"sos:{panel.key}"))
    await menu.message(message(OWNER, PASSWORD, number=25))
    await asyncio.sleep(0)
    await menu.close()
    menu.bot.delete_message.assert_awaited_with(OWNER, 25)
