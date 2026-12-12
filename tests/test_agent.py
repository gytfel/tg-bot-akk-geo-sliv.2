from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from telethon import types

from guard import protocol
from guard.agent import Agent
from guard.local import Settings, SetupError
from guard.operations import Result
from guard.vault import Profile, Vault

OWNER, SECOND, BOT = 10555, 25678, 333


def message(text, *, incoming=False, number=None, quote=22, **kwargs):
    params = dict(
        id=number or (24 if incoming else 22),
        peer_id=types.PeerUser(BOT),
        from_id=types.PeerUser(BOT if incoming else OWNER),
        message=text,
        out=not incoming,
        date=datetime.now(UTC).replace(microsecond=0),
        reply_to=types.MessageReplyHeader(reply_to_msg_id=quote) if incoming else None,
    )
    return types.Message(**{**params, **kwargs})


def reply(agent, **kwargs):
    return message(protocol.ack(agent.panel), incoming=True, **kwargs)


@pytest.fixture
async def device(tmp_path, monkeypatch):
    vault = Vault.create(tmp_path / "accounts.vault", "local vault phrase", BOT)
    vault.add(Profile(OWNER, "first-private-session"))
    vault.add(Profile(SECOND, "second-private-session"))

    @asynccontextmanager
    async def connect(profile):
        assert profile.user_id == SECOND and profile.session == "second-private-session"
        yield secondary

    settings = Mock(connect=connect)
    controller = AsyncMock()
    secondary = AsyncMock()
    controller.send_message.return_value = SimpleNamespace(id=10)
    bot = types.User(BOT, bot=True)
    agent = Agent(settings, vault, controller, bot, live=True)
    await agent.publish()
    execute = AsyncMock(return_value=Result("Проверено"))
    monkeypatch.setattr("guard.agent.execute", execute)
    return SimpleNamespace(agent=agent, controller=controller, secondary=secondary, execute=execute)


@pytest.mark.parametrize("action", ["chats", "both", "delete"])
async def test_own_command_is_bound_to_selected_account_and_one_panel(device, action):
    agent = device.agent
    agent.passwords = {OWNER: "one", SECOND: "two"}
    simulated = message(protocol.button(action, agent.panel.accounts[1]), from_id=None)
    device.controller.get_messages.return_value = simulated
    initial = agent.panel
    ack = reply(agent)
    await agent.request(ack)
    await agent.request(ack)
    assert initial != agent.panel
    device.execute.assert_awaited_once_with(
        device.secondary, SECOND, action, live=True, two_factor="two"
    )
    for call in device.controller.send_message.await_args_list:
        assert "second-private-session" not in call.args[1]


@pytest.mark.parametrize(
    "overrides",
    [
        {"out": False},
        {"via_bot_id": 777},
        {"via_business_bot_id": 444},
        {"peer_id": types.PeerUser(123)},
        {"from_id": types.PeerUser(123)},
        {"fwd_from": True},
        {"offline": True},
        {"from_scheduled": True},
        {"edit_date": datetime.now(UTC)},
        {"number": 15},
        {"date": datetime.now(UTC) - timedelta(seconds=64)},
    ],
)
async def test_ignore_ineligible_outgoing_commands(device, overrides):
    agent = device.agent
    text = protocol.button("delete", agent.panel.accounts[0])
    device.controller.get_messages.return_value = message(text, **overrides)
    await agent.request(reply(agent))
    device.execute.assert_not_awaited()


@pytest.mark.parametrize(
    "overrides",
    [
        {"out": True},
        {"quote": None},
        {"quote": 1},
        {"quote": 28},
        {"from_id": types.PeerUser(123)},
        {"fwd_from": True},
        {"date": datetime.now(UTC) - timedelta(seconds=64)},
        {
            "reply_to": types.MessageReplyHeader(
                reply_to_msg_id=22, reply_to_peer_id=types.PeerUser(55)
            )
        },
    ],
)
async def test_ignore_untrusted_replies_without_fetching_user_message(device, overrides):
    await device.agent.request(reply(device.agent, **overrides))
    device.controller.get_messages.assert_not_awaited()
    device.execute.assert_not_awaited()


async def test_password_replay_rejected_and_controller_last(device):
    agent = device.agent
    code = agent.vault.issue_password(live=True)
    await agent.publish()
    device.controller.get_messages.return_value = message(code)
    await agent.request(reply(agent))
    assert not Vault.unlock(agent.vault.path, "local vault phrase").sos_hash
    assert device.controller.delete_messages.await_args.args == (agent.bot, [22])
    await agent.request(reply(agent))
    assert [c.args[1:] for c in device.execute.await_args_list] == [
        (SECOND, "both"),
        (OWNER, "both"),
    ]
    assert all(code not in c.args[1] for c in device.controller.send_message.await_args_list)


async def test_bad_password_does_not_change_accounts(device):
    agent = device.agent
    agent.vault.issue_password(live=True)
    await agent.publish()
    device.controller.get_messages.return_value = message("SOS-ABCDE-FGHIJ-KLMNO-PQRST")
    await agent.request(reply(agent))
    assert agent.panel and agent.vault.sos_hash
    device.execute.assert_not_awaited()


async def test_sos_persists_success_and_no_implicit_new_controller(device):
    agent = device.agent
    code = agent.vault.issue_password(live=True)
    await agent.publish()
    device.controller.get_messages.return_value = message(code)
    device.execute.side_effect = [OSError("unavailable"), Result("Успех", deleted=True)]
    await agent.request(reply(agent))
    saved = Vault.unlock(agent.vault.path, "local vault phrase")
    assert [p.user_id for p in saved.profiles] == [SECOND]
    assert not saved.owner_id and not agent.panel
    assert device.execute.await_count == 2


async def test_old_or_wrong_text_never_authorizes_action(device):
    agent = device.agent
    before = agent.panel
    await agent.publish(refresh=True)
    assert agent.panel == before
    await agent.publish()
    assert agent.panel != before
    for old in [None, message(protocol.button("delete", before.accounts[0])), message("12345")]:
        device.controller.get_messages.return_value = old
        await agent.request(reply(agent))
    device.execute.assert_not_awaited()
    device.controller.delete_messages.assert_not_awaited()


async def test_refresh_needs_owner_request(device):
    agent = device.agent
    previous = agent.panel
    refresh = message(protocol.REFRESH, incoming=True)
    device.controller.get_messages.return_value = message("other")
    await agent.request(refresh)
    assert previous == agent.panel
    device.controller.get_messages.return_value = message("/menu")
    await agent.request(refresh)
    assert agent.panel != previous
    device.execute.assert_not_awaited()


async def test_bot_id_pinned_to_local_vault():
    settings = Settings(1, "hidden", "guard_bot")
    client = AsyncMock()
    client.get_entity.return_value = types.User(BOT + 1, bot=True)
    with pytest.raises(SetupError):
        await settings.resolve(client, BOT)
    client.get_entity.return_value = types.User(BOT, bot=False)
    with pytest.raises(SetupError):
        await settings.resolve(client, BOT)


async def test_listen_filters_events_and_stops_when_controller_deleted(device):
    import asyncio

    agent = device.agent
    client = device.controller
    client.is_connected = Mock(return_value=True)
    client.add_event_handler = Mock()
    client.remove_event_handler = Mock()
    device.execute.return_value = Result("Подтверждено", deleted=True)
    ready = asyncio.Event()

    async def published(*args, **kwargs):
        ready.set()
        return SimpleNamespace(id=11)

    client.send_message.side_effect = published
    listening = asyncio.create_task(agent.listen())
    async with asyncio.timeout(2):
        await ready.wait()
        receive, event_filter = client.add_event_handler.call_args.args
        assert event_filter.incoming and event_filter.chats == [BOT]
        client.get_messages.return_value = message(
            protocol.button("delete", agent.panel.accounts[0])
        )
        answer = reply(agent)
        await receive(SimpleNamespace(raw_text="другой ответ", message=answer))
        await receive(SimpleNamespace(raw_text=answer.raw_text, message=answer))
        await listening
    device.execute.assert_awaited_once_with(client, OWNER, "delete", live=True, two_factor=None)
    client.remove_event_handler.assert_called_once_with(receive)
    assert agent.panel is None and not agent.vault.owner_id
