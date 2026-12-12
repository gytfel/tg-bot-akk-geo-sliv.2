"""Offline checks of the local, interactive sign-in paths."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, call

import pytest
from telethon import errors, types

from guard import local
from guard.__main__ import choose_method

NUMBER = "+1 (202) 555-0123"
NORMALIZED = "+12025550123"
CODE = "00123"


@pytest.fixture
def device(monkeypatch):
    client = AsyncMock()
    client.send_code_request.return_value = types.auth.SentCode(
        types.auth.SentCodeTypeApp(length=5), phone_code_hash="temporary"
    )
    client.sign_in.return_value = types.User(1001, is_self=True)
    monkeypatch.setattr("builtins.input", Mock(return_value="1"))
    monkeypatch.setattr(local, "secret", Mock(side_effect=[NUMBER, CODE]))
    return client


@pytest.mark.parametrize(
    ("delivery", "hint"),
    [
        (types.auth.SentCodeTypeApp(5), "служебный чат"),
        (types.auth.SentCodeTypeSms(5), "SMS"),
        (types.auth.SentCodeTypeCall(5), "звонок"),
    ],
)
async def test_phone_delivery_prompt_and_leading_zeros(device, delivery, hint, capsys):
    device.send_code_request.return_value.type = delivery
    result = await local._login(device, "phone")
    assert result.id == 1001
    device.send_code_request.assert_awaited_once_with(NORMALIZED)
    device.sign_in.assert_awaited_once_with(
        phone=NORMALIZED, code=CODE, phone_code_hash="temporary"
    )
    device.send_message.assert_not_awaited()
    device.qr_login.assert_not_awaited()
    output = capsys.readouterr().out
    assert hint in output
    assert all(value not in output for value in [NUMBER, NORMALIZED, CODE, "temporary"])


@pytest.mark.parametrize("value", ["", "invalid", "123", "+0123456789", "+1:23456789"])
async def test_bad_input_or_blank_phone_never_sends(device, monkeypatch, value):
    monkeypatch.setattr(local, "secret", Mock(return_value=value))
    with pytest.raises(local.SetupError):
        await local._login(device, "phone")
    device.send_code_request.assert_not_awaited()


async def test_decline_before_request(device, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(return_value=""))
    with pytest.raises(local.SetupError, match="отменён"):
        await local._login(device, "phone")
    device.send_code_request.assert_not_awaited()


async def test_no_resend_for_blank_code(device, monkeypatch):
    monkeypatch.setattr(local, "secret", Mock(side_effect=[NUMBER, " "]))
    with pytest.raises(local.SetupError, match="отменён"):
        await local._login(device, "phone")
    device.send_code_request.assert_awaited_once()
    device.sign_in.assert_not_awaited()


async def test_typo_does_not_resend_code(device, monkeypatch):
    monkeypatch.setattr(local, "secret", Mock(side_effect=[NUMBER, "001", "00124", CODE]))
    device.sign_in.side_effect = [errors.PhoneCodeInvalidError(None), types.User(11)]
    assert (await local._login(device, "phone")).id == 11
    device.send_code_request.assert_awaited_once()
    assert [a.kwargs["code"] for a in device.sign_in.await_args_list] == ["00124", CODE]


@pytest.mark.parametrize("method", ["phone", "qr"])
async def test_second_factor_is_local_for_both_methods(device, method, monkeypatch, capsys):
    challenge = errors.SessionPasswordNeededError(None)
    if method == "phone":
        monkeypatch.setattr(local, "secret", Mock(side_effect=[NUMBER, CODE, "local-password"]))
        device.sign_in.side_effect = [challenge, types.User(200)]
    else:
        monkeypatch.setattr(local, "_qr_login", AsyncMock(side_effect=challenge))
        monkeypatch.setattr(local, "secret", Mock(return_value="local-password"))
        device.sign_in.return_value = types.User(200)
    assert (await local._login(device, method)).id == 200
    assert device.sign_in.await_args_list[-1] == call(password="local-password")
    assert "local-password" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (errors.PhoneCodeExpiredError(None), "больше не действует"),
        (errors.PhoneNumberInvalidError(None), "Проверьте номер"),
        (errors.FloodWaitError(None, capture=56), "56"),
        (errors.SendCodeUnavailableError(None), "QR"),
    ],
)
async def test_errors_end_the_current_attempt(device, error, message):
    device.sign_in.side_effect = error
    with pytest.raises(local.SetupError, match=message):
        await local._login(device, "phone")
    device.sign_in.assert_awaited_once()
    device.send_code_request.assert_awaited_once()


async def test_unsupported_method_returns_to_qr_without_asking_for_email_code(device):
    device.send_code_request.return_value.type = types.auth.SentCodeTypeEmailCode("***", 5)
    with pytest.raises(local.SetupError, match="QR"):
        await local._login(device, "phone")
    device.sign_in.assert_not_awaited()


async def test_declined_pairing_revokes_new_session(device):
    device.session = Mock()
    device.session.save.return_value = "session"

    @asynccontextmanager
    async def connect():
        yield device

    with pytest.raises(local.SetupError, match="decline"):
        async with local.enroll(Mock(connect=connect), "phone") as (_, profile):
            assert profile == local.Profile(1001, "session")
            raise local.SetupError("decline")
    device.log_out.assert_awaited_once()


@pytest.mark.parametrize(("key", "method"), [("1", "phone"), ("2", "qr"), ("", "qr")])
def test_windows_and_cli_choice(monkeypatch, key, method):
    monkeypatch.setattr("builtins.input", Mock(return_value=key))
    assert choose_method() == method


def test_no_echo_fallback_for_local_login(monkeypatch):
    import warnings

    def unavailable(prompt):
        warnings.warn("unavailable", local.GetPassWarning, stacklevel=2)
        pytest.fail("Should not read an unmasked secret")

    monkeypatch.setattr(local.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(local.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(local, "getpass", unavailable)
    with pytest.raises(local.SetupError, match="скрытый ввод"):
        local.secret("code")
