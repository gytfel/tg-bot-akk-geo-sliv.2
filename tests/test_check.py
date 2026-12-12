"""Offline checks for launching the admin bot and owner client together."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from filelock import FileLock

from guard import __main__ as cli
from guard import agent, bot
from guard.local import SetupError


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "333:" + "x" * 25)
    monkeypatch.setenv("ADMIN_ID", "123")
    monkeypatch.setenv("BOT_USERNAME", "my_test_bot")
    monkeypatch.setenv("API_ID", "456")
    monkeypatch.setenv("API_HASH", "0" * 32)
    return SimpleNamespace(bot_id=333)


@pytest.mark.parametrize("stops_first", ["bot", "agent"])
async def test_check_stops_both_on_either_failure(monkeypatch, tmp_path, config, stops_first):
    ready = asyncio.Event()
    closed = asyncio.Event()

    async def run(role):
        if role == stops_first:
            await ready.wait()
            raise SetupError(role)
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def serve(token, admin, path):
        assert admin == 123 and path == tmp_path / "access.sqlite"
        await run("bot")

    async def client(settings, vault, *, live, ask_2fa):
        assert not live and not ask_2fa and vault is config
        await run("agent")

    monkeypatch.setattr(bot, "serve", serve)
    monkeypatch.setattr(agent, "run_agent", client)
    async with asyncio.timeout(3):
        with pytest.raises(SetupError, match=stops_first):
            await cli.start_bot(tmp_path, check_vault=config)
    assert closed.is_set()
    with FileLock(tmp_path / "bot.lock", timeout=0):
        pass


@pytest.mark.parametrize("admin,bot_id", [("0", 333), ("123", 555)])
async def test_check_does_not_start_with_other_bot_or_no_admin(
    monkeypatch, tmp_path, config, admin, bot_id
):
    monkeypatch.setenv("ADMIN_ID", admin)
    config.bot_id = bot_id
    monkeypatch.setattr(bot, "serve", AsyncMock())
    monkeypatch.setattr(agent, "run_agent", AsyncMock())
    with pytest.raises(SetupError):
        await cli.start_bot(tmp_path, check_vault=config)
    bot.serve.assert_not_awaited()
    agent.run_agent.assert_not_awaited()


def test_check_rejects_live_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["guard", "check", "--live"])
    with pytest.raises(SystemExit) as error:
        cli.parse_args()
    assert error.value.code == 2
