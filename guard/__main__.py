"""Entry points for the bot host and the owner's local computer."""

import argparse
import asyncio
import logging
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from filelock import FileLock, Timeout

from .local import Settings, SetupError, enroll, secret
from .vault import Vault


def parse_args():
    parser = argparse.ArgumentParser(
        prog="python -m guard", description="Управление своими аккаунтами Telegram"
    )
    cmds = parser.add_subparsers(dest="cmd", required=True, title="Команды")
    cmds.add_parser("bot", help="запустить бота и панель администратора")
    cmds.add_parser("check", help="запустить своего бота и пробную проверку в одном окне")
    enroll_cmd = cmds.add_parser("link", help="подключить свой аккаунт по номеру или QR")
    enroll_cmd.add_argument("--method", choices=("phone", "qr"), help="способ входа в терминале")
    cmds.add_parser("list", help="показать привязанные Telegram ID на этом устройстве")
    password = cmds.add_parser("password", help="выпустить одноразовый пароль для проверки SOS")
    password.add_argument("--live", action="store_true", help="выпустить пароль для реального SOS")
    for cmd, help_text in (
        ("primary", "назначить управляющим один из своих аккаунтов"),
        ("unlink", "отключить локальный сеанс без удаления аккаунта"),
    ):
        sub = cmds.add_parser(cmd, help=help_text)
        sub.add_argument("id", type=int, help="Telegram ID из команды list")
        if cmd == "unlink":
            sub.add_argument(
                "--local-only", action="store_true", help="убрать уже отозванный сеанс"
            )
    run = cmds.add_parser("run", help="запустить локальную программу в пробном режиме")
    run.add_argument("--live", action="store_true", help="разрешить необратимые операции в меню")
    run.add_argument(
        "--ask-2fa", action="store_true", help="локально спросить пароли 2FA при запуске"
    )
    args = parser.parse_args()
    if args.cmd == "run" and args.ask_2fa and not args.live:
        parser.error("--ask-2fa нужен только для запуска с --live")
    return args


def _confirm(uid: int) -> None:
    if input(f"Для подтверждения введите ID {uid} или нажмите Enter для отмены: ").strip() != str(
        uid
    ):
        raise SetupError("Отменено.")


def choose_method() -> str:
    print("Как подключить свой аккаунт?\n1  По номеру телефона\n2  По QR-коду\n0  Отмена")
    while True:
        choice = input("Ваш выбор (Enter — QR): ").strip()
        if choice == "1":
            return "phone"
        if choice in ("2", ""):
            return "qr"
        if choice == "0":
            raise SetupError("Вход отменён.")
        print("Выберите 1, 2 или 0.")


async def link(path: Path, vault: Vault | None, method: str | None = None):
    settings = Settings.load()
    print(
        "Подключайте только свои аккаунты. Вход откроет полноценный сеанс Telegram на этом устройстве."
    )
    method = method or choose_method()
    password = ""
    if not vault:
        password = secret("Придумайте локальный пароль хранилища (от 12 символов): ")
        if len(password) < 12 or password != secret("Повторите пароль хранилища: "):
            raise SetupError("Слишком короткий пароль или пароли не совпадают.")
    async with enroll(settings, method) as (client, profile):
        bot = await settings.resolve(client, vault.bot_id if vault else None)
        if not vault:
            vault = Vault.create(path, password, bot.id)
        uid = profile.user_id
        owner = vault.owner_id or (uid if not vault.profiles else None)
        print(f"Бот @{settings.username} (ID {vault.bot_id}). Подключаемый аккаунт ID {uid}.")
        if owner:
            print(f"Управляющий ID {owner} сможет удалить этот аккаунт и его переписки.")
        else:
            print("Перед запуском назначьте управляющий аккаунт командой primary.")
        print("В режиме SOS удаление затронет и управляющий аккаунт.")
        _confirm(uid)
        vault.add(profile)
    print("Аккаунт добавлен. Для проверки SOS выполните python -m guard password.")


async def start_bot(root: Path, *, check_vault: Vault | None = None):
    from .bot import serve

    token = os.getenv("BOT_TOKEN", "")
    admin = os.getenv("ADMIN_ID") or "0"
    if not re.fullmatch(r"[1-9][0-9]+:[A-Za-z0-9_-]{20,}", token):
        raise SetupError("Укажите BOT_TOKEN от @BotFather в .env на устройстве администратора.")
    if not re.fullmatch("[0-9]{1,16}", admin):
        raise SetupError("ADMIN_ID должен содержать только цифры.")
    if check_vault is not None:
        if not int(admin):
            raise SetupError("Узнайте ID через /id в режиме bot и укажите ADMIN_ID в .env.")
        if int(token.partition(":")[0]) != check_vault.bot_id:
            raise SetupError("BOT_TOKEN относится к другому боту. Проверьте настройки .env.")
    if not int(admin):
        print("Вход закрыт. Напишите боту /id и укажите свой ADMIN_ID в .env. Перезапустите бота.")
    else:
        print(f"Запускаю бота. Администратор — ID {int(admin)}. Откройте /start.")
    with FileLock(root / "bot.lock", timeout=0):
        if check_vault is None:
            await serve(token, int(admin), root / "access.sqlite")
            return

        from .agent import run_agent

        settings = Settings.load()
        print("Бот и проверка в одном окне. Удаление отключено. Для остановки нажмите Ctrl+C.")
        tasks = [
            asyncio.create_task(serve(token, int(admin), root / "access.sqlite")),
            asyncio.create_task(run_agent(settings, check_vault, live=False, ask_2fa=False)),
        ]
        # The combined command should never leave one service running alone.
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def local_command(args, root: Path):
    from .agent import run_agent

    path = root / "accounts.vault"
    vault = None
    if path.exists():
        try:
            vault = Vault.unlock(path, secret("Локальный пароль хранилища: "))
        except ValueError as exc:
            raise SetupError(str(exc)) from None
    if args.cmd == "link":
        try:
            await link(path, vault, args.method)
        except ValueError:
            raise SetupError(
                "Проверьте имя бота, список уже добавленных аккаунтов и лимит."
            ) from None
        return
    if not vault:
        raise SetupError("Сначала подключите свой аккаунт через пункт 2 или python -m guard link.")
    if args.cmd == "check":
        await start_bot(root, check_vault=vault)
    elif args.cmd in ("primary", "unlink"):
        try:
            target = vault.find(args.id)
        except ValueError as exc:
            raise SetupError(str(exc)) from None
        if args.cmd == "primary":
            print("Этот аккаунт получит управление всеми привязками, включая их удаление.")
            _confirm(args.id)
            vault.set_owner(args.id)
            print("Управляющий аккаунт изменён. Откройте /start с него и получите одобрение.")
        else:
            _confirm(args.id)
            if not args.local_only:
                async with Settings.load().connect(target) as client:
                    if not await client.log_out():
                        raise SetupError(
                            "Telegram не подтвердил выход. Проверьте список устройств."
                        )
            else:
                print("Проверьте, что сеанс закрыт в Telegram → Настройки → Устройства.")
            vault.remove(target)
            print("Привязка снята. Сам аккаунт сохранён.")
        print("Предыдущий пароль SOS отключён.")
    elif args.cmd == "password":
        if not vault.owner_id:
            raise SetupError("Сначала выберите управляющий аккаунт командой primary.")
        print("Сохраните в менеджере паролей. Прошлый пароль SOS больше не действует.")
        print("Реальное удаление" if args.live else "Только для проверки")
        print(vault.issue_password(live=args.live))
    elif args.cmd == "list":
        for i, profile in enumerate(vault.profiles, 1):
            role = " (управляющий)" if profile.user_id == vault.owner_id else ""
            print(f"№{i} — Telegram ID {profile.user_id}{role}")
        if vault.sos_hash:
            print(
                "Выпущен пароль для реального SOS."
                if vault.sos_ready(True)
                else "Выпущен пробный пароль."
            )
        else:
            print("Пароля SOS пока нет.")
    elif args.cmd == "run":
        if args.live:
            print("ВНИМАНИЕ! Реальное удаление. Команды в боте необратимы.")
            if args.ask_2fa:
                print("Введённые пароли 2FA останутся в памяти до остановки программы.")
            else:
                print("Для удаления аккаунтов с двухэтапной защитой нужен параметр --ask-2fa.")
        else:
            print("Пробный режим. Удаления аккаунтов и личных переписок не будет.")
        if not vault.sos_ready(args.live):
            option = " --live" if args.live else ""
            print(
                f"SOS отключён. Для активации перед запуском выполните python -m guard password{option}."
            )
        await run_agent(Settings.load(), vault, live=args.live, ask_2fa=args.ask_2fa)


def setup() -> Path:
    os.umask(0o077)
    load_dotenv(Path.cwd() / ".env", interpolate=False, encoding="utf-8-sig")
    root = Path(os.getenv("GUARD_HOME") or ".guard").expanduser()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


async def main(args, root):
    if args.cmd == "bot":
        await start_bot(root)
    else:
        with FileLock(root / "accounts.lock", timeout=0):
            await local_command(args, root)


def cli() -> int:
    args = parse_args()
    # Avoid logging exception payloads containing private requests or bot tokens.
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main(args, setup()))
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Остановлено.")
        return 130
    except Timeout:
        print("Программа уже работает. Сначала остановите её через Ctrl+C.", file=sys.stderr)
    except SetupError as error:
        print(str(error), file=sys.stderr)
    except Exception as error:
        print(
            f"Ошибка {type(error).__name__}. Проверьте настройки, доступ к файлам и соединение "
            "с Telegram. Перед повтором проверьте результат предыдущей операции.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(cli())
