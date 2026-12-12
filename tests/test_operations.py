"""Offline checks using real Telethon request types and an in-memory fake client."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from telethon import errors, functions, types

from guard import operations
from guard.operations import execute

OWNER = 100
PASSWORD_OFF = SimpleNamespace(has_password=False)
PASSWORD_ON = SimpleNamespace(has_password=True)
HISTORY = functions.messages.DeleteHistoryRequest
CHECK = functions.account.GetPasswordRequest
DELETE = functions.account.DeleteAccountRequest


def dialog(user_id, *, last=30, archived=False, **flags):
    return SimpleNamespace(
        entity=types.User(user_id, **flags),
        input_entity=types.InputPeerUser(user_id, 42),
        dialog=SimpleNamespace(top_message=last),
        archived=archived,
    )


def history(offset=0):
    return types.messages.AffectedHistory(pts=1, pts_count=1, offset=offset)


def make_client(*dialogs, responses=()):
    client = AsyncMock(side_effect=responses)
    client.get_me.return_value = types.User(OWNER, is_self=True)

    async def iterator(*, limit, folder):
        assert limit is None and folder is None
        for item in dialogs:
            yield item

    client.iter_dialogs = Mock(side_effect=iterator)
    return client


def requests(client):
    return [c.args[0] for c in client.await_args_list]


@pytest.mark.parametrize(
    "me", [None, types.User(9), types.User(OWNER, bot=True), types.User(OWNER, deleted=True)]
)
async def test_invalid_session_never_touches_dialogs_or_account(me):
    client = make_client()
    client.get_me.return_value = me
    result = await execute(client, OWNER, "both", live=True)
    assert not result.deleted
    client.iter_dialogs.assert_not_called()
    client.assert_not_awaited()


async def test_invalid_arguments_fail_closed():
    client = make_client()
    with pytest.raises(ValueError):
        await execute(client, OWNER, "unknown", live=True)
    with pytest.raises(ValueError):
        await execute(client, OWNER, "delete", live="false")
    client.assert_not_awaited()


@pytest.mark.parametrize("action", ["both", "chats", "delete"])
async def test_test_mode_only_reads(action):
    client = make_client(dialog(2), responses=[PASSWORD_ON])
    result = await execute(client, OWNER, action, live=False, two_factor="example")
    assert not result.deleted and "Пробный режим" in result.text
    assert [type(r) for r in requests(client)] == ([] if action == "chats" else [CHECK])
    assert client.iter_dialogs.called == (action != "delete")


async def test_only_personal_chats_through_snapshot_cutoff_and_all_pages():
    client = make_client(
        dialog(OWNER),
        dialog(7, is_self=True),
        dialog(8, support=True),
        dialog(9, bot=True),
        dialog(333000),
        dialog(777000),
        dialog(42777),
        SimpleNamespace(entity=types.ChatEmpty(1)),
        SimpleNamespace(entity=types.ChannelForbidden(2, 3, title="group")),
        dialog(10, last=0),
        dialog(11, last=45, archived=True),
        dialog(12, last=97, deleted=True),
        responses=[history(2), history(1), history(), history()],
    )
    result = await execute(client, OWNER, "chats", live=True)
    assert "2 из 2" in result.text and not result.deleted
    sent = requests(client)
    assert all(isinstance(r, HISTORY) and r.revoke and not r.just_clear for r in sent)
    assert [(r.peer.user_id, r.max_id) for r in sent] == [(11, 45)] * 3 + [(12, 97)]


async def test_failed_snapshot_cannot_cause_partial_change():
    bad = dialog(10)
    bad.input_entity = types.InputPeerChat(10)
    client = make_client(dialog(9), bad)
    result = await execute(client, OWNER, "both", live=True)
    assert not result.deleted and "остановлена" in result.text
    client.assert_not_awaited()


async def test_inaccessible_peer_does_not_skip_next_peer_but_stops_account_deletion():
    client = make_client(
        dialog(9), dialog(10), responses=[errors.PeerIdInvalidError(None), history()]
    )
    result = await execute(client, OWNER, "both", live=True)
    assert "1 из 2" in result.text and "пропущено" in result.text and not result.deleted
    assert [r.peer.user_id for r in requests(client)] == [9, 10]


async def test_flood_stops_immediately_and_preserves_progress():
    client = make_client(
        dialog(9),
        dialog(10),
        dialog(11),
        responses=[history(), errors.FloodWaitError(None, capture=135)],
    )
    result = await execute(client, OWNER, "both", live=True)
    assert "1 из 3" in result.text and "135 с" in result.text and not result.deleted
    assert client.await_count == 2


async def test_endless_offset_cannot_trigger_account_deletion(monkeypatch):
    monkeypatch.setattr(operations, "_MAX_PARTS", 2)
    client = make_client(dialog(10), responses=[history(1), history(1)])
    result = await execute(client, OWNER, "both", live=True)
    assert "0 из 1" in result.text and not result.deleted
    assert client.await_count == 2


async def test_recheck_the_session_after_clearing_chats():
    client = make_client(dialog(10), responses=[history()])
    client.get_me.side_effect = [types.User(OWNER), types.User(900)]
    result = await execute(client, OWNER, "both", live=True)
    assert not result.deleted and "1 из 1" in result.text
    assert [type(r) for r in requests(client)] == [HISTORY]


async def test_combined_action_order_and_no_password():
    client = make_client(dialog(7), responses=[history(), PASSWORD_OFF, True])
    result = await execute(client, OWNER, "both", live=True)
    assert result.deleted and "1 из 1" in result.text
    assert [type(r) for r in requests(client)] == [HISTORY, CHECK, DELETE]
    assert requests(client)[-1].password is None


async def test_no_personal_chats_allows_explicit_combined_action():
    client = make_client(dialog(OWNER), responses=[PASSWORD_OFF, True])
    result = await execute(client, OWNER, "both", live=True)
    assert result.deleted and "Нет личных чатов" in result.text
    assert [type(r) for r in requests(client)] == [CHECK, DELETE]


async def test_unknown_protection_status_can_never_trigger_account_deletion():
    client = make_client(responses=[SimpleNamespace(has_password=None)])
    result = await execute(client, OWNER, "delete", live=True)
    assert not result.deleted and "проверить защиту" in result.text
    assert [type(r) for r in requests(client)] == [CHECK]


async def test_protected_account_never_requests_reset_if_local_password_missing():
    client = make_client(dialog(7), responses=[history(), PASSWORD_ON])
    result = await execute(client, OWNER, "both", live=True)
    assert "1 из 1" in result.text and "--ask-2fa" in result.text and not result.deleted
    assert [type(r) for r in requests(client)] == [HISTORY, CHECK]


async def test_protected_account_uses_only_srp_proof(monkeypatch):
    proof = types.InputCheckPasswordSRP(1, b"a", b"b")
    compute = Mock(return_value=proof)
    monkeypatch.setattr(operations.password, "compute_check", compute)
    client = make_client(responses=[PASSWORD_ON, True])
    result = await execute(client, OWNER, "delete", live=True, two_factor="private")
    assert result.deleted and "private" not in result.text
    assert compute.call_args_list == [call(PASSWORD_ON, "private")]
    client.iter_dialogs.assert_not_called()
    assert requests(client)[-1].password is proof


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (errors.TwoFaConfirmWaitError(None, capture=345), "отложил удаление на 345 с"),
        (errors.PasswordHashInvalidError(None), "отклонил"),
        (TimeoutError("private"), "не подтверждено"),
        (False, "не подтвердил"),
        (None, "не подтвердил"),
    ],
)
async def test_deletion_unknown_or_delayed_never_retried_or_reported_as_success(response, expected):
    client = make_client(responses=[PASSWORD_OFF, response])
    result = await execute(client, OWNER, "delete", live=True)
    assert not result.deleted and expected in result.text and "private" not in result.text
    assert [type(r) for r in requests(client)] == [CHECK, DELETE]
