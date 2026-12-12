"""Strict protocol over a private Telegram chat.

A panel discloses only masked labels and random references. It never carries
sessions, Telegram login data, or a command the bot can execute by itself.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

MAX_ACCOUNTS = 40
REFRESH = (
    "Запрашиваю список. Если он не появился, запустите на своём компьютере "
    "python -m guard run и нажмите /menu."
)
ACTIONS = {
    "chats": "🧹 Удалить чаты у обоих",
    "delete": "🗑 Удалить аккаунт",
    "both": "🔥 Удалить чаты и аккаунт",
}
_KEY = re.compile(r"[A-Za-z0-9_-]{12}")
_PASSWORD = re.compile(r"(?:SOS|TEST)-(?:[A-Z2-7]{5}-){3}[A-Z2-7]{5}")


@dataclass(frozen=True)
class Account:
    key: str
    label: str
    primary: bool
    live: bool = False


@dataclass(frozen=True)
class Panel:
    key: str
    live: bool
    accounts: tuple[Account, ...]
    sos_ready: bool


def _account(key: str, index: int, suffix: str, live: bool) -> Account:
    return Account(key, f"№{index} •{suffix}", index == 1, live)


def new_panel(ids: list[int], live: bool, *, sos_ready: bool = False) -> Panel:
    """Order is local to this panel. The first account is the controller."""
    if not 1 <= len(ids) <= MAX_ACCOUNTS or len(set(ids)) != len(ids):
        raise ValueError("Некорректный список аккаунтов")
    accounts = tuple(
        _account(secrets.token_urlsafe(9), i, f"{uid % 10000:04d}", live)
        for i, uid in enumerate(ids, 1)
    )
    return Panel(secrets.token_urlsafe(9), live, accounts, sos_ready)


def encode_panel(panel: Panel) -> str:
    mode = "live" if panel.live else "test"
    if panel.sos_ready:
        mode += "+sos"
    refs = (f"{a.key}.{a.label[-4:]}" for a in panel.accounts)
    return " ".join(("/panel", panel.key, mode, *refs))


def parse_panel(text: str) -> Panel | None:
    parts = text.split(" ")
    if not 4 <= len(parts) <= MAX_ACCOUNTS + 3 or parts[0] != "/panel":
        return None
    if not _KEY.fullmatch(parts[1]) or parts[2] not in {"live", "test", "live+sos", "test+sos"}:
        return None
    live = parts[2].startswith("live")
    accounts = []
    seen = {parts[1]}
    for i, item in enumerate(parts[3:], 1):
        key, _, suffix = item.partition(".")
        if not _KEY.fullmatch(key) or key in seen or not re.fullmatch("[0-9]{4}", suffix):
            return None
        accounts.append(_account(key, i, suffix, live))
        seen.add(key)
    return Panel(parts[1], live, tuple(accounts), parts[2].endswith("+sos"))


def button(action: str, account: Account) -> str:
    mode = "" if account.live else "Тест · "
    return f"{mode}{ACTIONS[action]} {account.label} {account.key}"


def ack(panel: Panel) -> str:
    mode = "Удаление" if panel.live else "Проверка без удаления"
    return (
        f"{mode} · заявка {panel.key}\n"
        "Жду отчёт с вашего устройства. Если оно отключено, операция не начнётся."
    )


def is_offline(text: str, panel: Panel) -> bool:
    return text == f"/offline {panel.key}"


def is_password(text: str, *, live: bool | None = None) -> bool:
    if live is not None and text.startswith("SOS-") != live:
        return False
    return bool(_PASSWORD.fullmatch(text))
