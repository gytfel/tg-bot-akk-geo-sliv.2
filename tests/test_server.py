import logging
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.exceptions import TelegramConflictError, TelegramUnauthorizedError
from aiogram.methods import GetMe, GetUpdates

from guard import server

TOKEN = "12345:" + "x" * 35


@pytest.fixture
def vps(tmp_path, monkeypatch):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    (tmp_path / "bot.env").write_text(f"BOT_TOKEN={TOKEN}\nADMIN_ID=123\n")
    me = SimpleNamespace(id=12345, username="test")
    monkeypatch.setattr(server.Bot, "me", AsyncMock(return_value=me))
    monkeypatch.setattr(
        server.Bot, "get_webhook_info", AsyncMock(return_value=SimpleNamespace(url=""))
    )
    monkeypatch.setattr(server, "poll", AsyncMock())
    monkeypatch.setattr(server, "ready", Mock())
    return tmp_path


async def test_vps_preflight_and_persistent_db(vps):
    async def poll(menu):
        server.ready.assert_called_once()
        assert menu.profiles_only
        assert menu.access.state(123) == "approved"
        assert menu.access.bind(123, 123)

    server.poll.side_effect = poll
    assert await server.run() == 0
    server.Bot.me.assert_awaited_once()
    server.Bot.get_webhook_info.assert_awaited_once()
    db = server.Access(vps / "access-12345.sqlite", 123)
    assert db.binding(123).owner_id == 123
    db.close()

    async def different_bot(menu):
        assert not menu.access.bindings(123)

    server.Bot.me.return_value.id = 23456
    server.poll.side_effect = different_bot
    assert await server.run() == 0


async def test_vps_logs_conflict_without_request(capsys):
    update = GetUpdates()
    request = AsyncMock(side_effect=TelegramConflictError(method=update, message=TOKEN))
    with pytest.raises(TelegramConflictError):
        await server.report_conflicts(request, Mock(), update)
    log = capsys.readouterr().out
    assert TOKEN not in log and "Конфликт" in log


async def test_vps_existing_webhook_preserved(vps, monkeypatch, capsys):
    monkeypatch.setattr(server.Bot, "delete_webhook", AsyncMock())
    server.Bot.get_webhook_info.return_value.url = "https://example.com/private"
    assert await server.run() == server.CONFIG_ERROR
    server.Bot.delete_webhook.assert_not_awaited()
    server.ready.assert_not_called()
    server.poll.assert_not_awaited()
    assert "private" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "bad", ["", f"BOT_TOKEN={TOKEN}\nADMIN_ID=@user", "BOT_TOKEN=bad\nADMIN_ID=1"]
)
async def test_vps_rejects_invalid_config(vps, capsys, bad):
    (vps / "bot.env").write_text(bad)
    assert await server.run() == server.CONFIG_ERROR
    server.Bot.me.assert_not_awaited()
    server.ready.assert_not_called()
    assert TOKEN not in capsys.readouterr().out


@pytest.mark.parametrize("temporary", [False, True])
def test_vps_handles_rejected_token_or_network_failure(vps, capsys, temporary):
    server.Bot.me.side_effect = (
        OSError(TOKEN) if temporary else TelegramUnauthorizedError(method=GetMe(), message=TOKEN)
    )
    level = logging.root.manager.disable
    try:
        assert server.main() == (1 if temporary else server.CONFIG_ERROR)
    finally:
        logging.disable(level)
    server.ready.assert_not_called()
    result = capsys.readouterr()
    assert TOKEN not in result.out + result.err


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="systemd requires Unix sockets")
def test_notify_systemd_ready(tmp_path, monkeypatch):
    address = str(tmp_path / "notify")
    monkeypatch.setenv("NOTIFY_SOCKET", address)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(address)
        sock.settimeout(1)
        server.ready()
        assert sock.recv(42) == b"READY=1"
