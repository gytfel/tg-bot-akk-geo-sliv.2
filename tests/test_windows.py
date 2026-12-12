import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from guard import windows


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("BOT_TOKEN", "BOT_USERNAME", "API_ID", "API_HASH", "ADMIN_ID", "GUARD_HOME"):
        monkeypatch.delenv(key, raising=False)
    Path(".env.example").write_text("BOT_TOKEN=\nADMIN_ID=0\nBOT_USERNAME=\nAPI_ID=\nAPI_HASH=\n")
    runner = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(windows.subprocess, "run", runner)
    return runner


def test_existing_bom_config_is_preserved(launcher, monkeypatch):
    data = "BOT_TOKEN=example\nADMIN_ID=7\n# не менять\n".encode("utf-8-sig")
    Path(".env").write_bytes(data)
    monkeypatch.setattr("builtins.input", Mock(side_effect=["1", "0"]))
    windows.menu()
    assert Path(".env").read_bytes() == data
    launcher.assert_called_once_with([sys.executable, "-m", "guard", "bot"])


def test_no_configuration_does_not_launch_bot(launcher, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(side_effect=["1", "", "0"]))
    windows.menu()
    assert Path(".env").read_bytes() == Path(".env.example").read_bytes()
    assert launcher.call_count == 1
    assert launcher.call_args.args[0][0].endswith("notepad.exe")
    assert launcher.call_args.args[0][1] == str(Path(".env").resolve())


def test_new_local_settings_reloaded_after_edit(launcher, monkeypatch):
    def save():
        Path(".env").write_text("BOT_USERNAME=sample_bot\nAPI_ID=1\nAPI_HASH=local\n")

    monkeypatch.setattr(windows, "edit_config", save)
    monkeypatch.setattr("builtins.input", Mock(side_effect=["2", "3", "0"]))
    windows.menu()
    assert launcher.call_args_list == [
        call([sys.executable, "-m", "guard", "link"]),
        call([sys.executable, "-m", "guard", "run"]),
    ]


def test_menu_does_not_accept_commands_or_real_deletion_flags(launcher, monkeypatch):
    monkeypatch.setattr(
        "builtins.input", Mock(side_effect=["run --live", "3 --live", "--live", "0"])
    )
    windows.menu()
    launcher.assert_not_called()
    assert set(windows.COMMANDS.values()) == {"bot", "run", "link", "password", "list", "check"}


def test_install_once(launcher, monkeypatch):
    Path("requirements.txt").write_text("example==1.0\n")
    monkeypatch.setattr(windows, "version", Mock(side_effect=["0.1", "1.0"]))
    monkeypatch.setattr(sys, "prefix", "local-venv")
    windows.install_if_needed()
    windows.install_if_needed()
    launcher.assert_called_once_with(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-r",
            "requirements.txt",
        ],
        check=True,
    )


def test_windows_entry_point():
    data = (Path(__file__).parents[1] / "start.cmd").read_bytes()
    assert data.isascii()
    assert b'pushd "%~dp0"' in data
    assert b'".venv\\Scripts\\python.exe" -m guard.windows' in data
    assert b"--live" not in data


@pytest.mark.parametrize("key", ["", "7"])
def test_quick_launch_starts_only_the_check_command(launcher, monkeypatch, key):
    Path(".guard").mkdir()
    Path(".guard/accounts.vault").touch()
    Path(".env").write_text(
        "BOT_TOKEN=example\nADMIN_ID=7\nBOT_USERNAME=bot\nAPI_ID=1\nAPI_HASH=local\n"
    )
    monkeypatch.setattr("builtins.input", Mock(side_effect=[key, "0"]))
    windows.menu()
    launcher.assert_called_once_with([sys.executable, "-m", "guard", "check"])


def test_bot_only_install_does_not_need_telegram_api_keys(launcher, monkeypatch):
    Path(".env").write_text("BOT_TOKEN=example\nADMIN_ID=7\n")
    monkeypatch.setattr("builtins.input", Mock(side_effect=["", "0"]))
    windows.menu()
    launcher.assert_called_once_with([sys.executable, "-m", "guard", "bot"])


def test_quick_launch_does_not_run_with_missing_settings(launcher, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(side_effect=["", "", "0"]))
    windows.menu()
    assert launcher.call_count == 1
    assert launcher.call_args.args[0][0].endswith("notepad.exe")
