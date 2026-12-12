from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from telethon import types

from guard import local
from guard.local import Settings, SetupError
from guard.vault import Profile


def test_settings_requires_no_bot_secret(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.setenv("API_ID", "77")
    monkeypatch.setenv("API_HASH", "a" * 32)
    monkeypatch.setenv("BOT_USERNAME", "@personal_control_bot")
    settings = Settings.load()
    assert settings.username == "personal_control_bot"
    assert settings.api_hash not in repr(settings)
    monkeypatch.setenv("API_HASH", "secret")
    with pytest.raises(SetupError):
        Settings.load()


@pytest.mark.parametrize("controller", [True, False])
async def test_no_implicit_retries_or_reauthorization(monkeypatch, controller):
    stub = Mock()
    stub.connect = AsyncMock()
    stub.get_me = AsyncMock(return_value=types.User(999))
    stub.disconnect = AsyncMock()
    factory = Mock(return_value=stub)
    monkeypatch.setattr(local, "TelegramClient", factory)
    settings = Settings(123, "abcdef", "mybot")
    with pytest.raises(SetupError):
        async with settings.connect(Profile(111, ""), controller=controller):
            pytest.fail("Wrong session accepted")
    assert not factory.call_args.kwargs["auto_reconnect"]
    assert factory.call_args.kwargs["request_retries"] == 0
    assert factory.call_args.kwargs["receive_updates"] is controller
    stub.disconnect.assert_awaited_once()
    stub.start.assert_not_called()


@pytest.mark.parametrize("accept", [True, False])
async def test_enrollment_logs_out_on_decline(monkeypatch, accept):
    stub = Mock()
    stub.session.save.return_value = "temporary-session"
    stub.log_out = AsyncMock()

    @asynccontextmanager
    async def connect():
        yield stub

    settings = Mock(connect=connect)
    monkeypatch.setattr(local, "_qr_login", AsyncMock(return_value=types.User(121)))
    if accept:
        async with local.enroll(settings) as (_, profile):
            assert profile == Profile(121, "temporary-session")
        stub.log_out.assert_not_called()
    else:
        with pytest.raises(SetupError):
            async with local.enroll(settings):
                raise SetupError("Отменено")
        stub.log_out.assert_awaited_once()
