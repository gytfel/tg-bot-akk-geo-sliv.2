"""Interactive Windows Terminal launcher. Only non-destructive CLI modes are exposed."""

import os
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

COMMANDS = {"1": "bot", "2": "link", "3": "run", "4": "password", "5": "list", "7": "check"}
MENU = """
Личный пульт для Telegram

1  Запустить бота — привязка внутри Telegram через /login
2  Добавить отдельный сеанс на ПК по номеру или QR
3  Запустить локальную проверку без удаления
4  Выпустить пробный пароль SOS (заменит предыдущий)
5  Показать сеансы на этом ПК
6  Открыть настройки .env
7  Запустить бота и локальную проверку вместе
0  Выход
"""


def install_if_needed() -> None:
    if not (3, 11) <= sys.version_info[:2] <= (3, 14) or sys.prefix == sys.base_prefix:
        raise RuntimeError("Для запуска нужен Python 3.11–3.14 в окружении .venv.")
    for requirement in Path("requirements.txt").read_text(encoding="utf-8").splitlines():
        name, pinned = requirement.split("==")
        try:
            if version(name) == pinned:
                continue
        except PackageNotFoundError:
            pass
        print("Устанавливаю зависимости в папку .venv…", flush=True)
        subprocess.run(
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
        break


def prepare_config() -> None:
    template = Path(".env.example").read_bytes()
    try:
        with Path(".env").open("xb") as stream:
            stream.write(template)
    except FileExistsError:
        pass


def edit_config() -> None:
    print(
        "Открою файл .env в Блокноте. Не отправляйте его другим людям.\n"
        "Сохраните изменения через Ctrl+S и закройте вкладку файла.",
        flush=True,
    )
    editor = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe"
    subprocess.run([str(editor), str(Path(".env").resolve())], check=True)
    # Windows 11 may reuse an existing Notepad window and return immediately.
    input("После сохранения файла нажмите Enter здесь. ")


def missing_settings(command: str) -> bool:
    from dotenv import dotenv_values

    settings = dotenv_values(".env", interpolate=False, encoding="utf-8-sig")
    required = ("BOT_TOKEN",) if command == "bot" else ("BOT_USERNAME", "API_ID", "API_HASH")
    if command == "check":
        required += ("BOT_TOKEN",)
    return any(not os.environ.get(k, settings.get(k)) for k in required)


def default_choice() -> str:
    from dotenv import dotenv_values

    settings = dotenv_values(".env", interpolate=False, encoding="utf-8-sig")
    root = Path(os.environ.get("GUARD_HOME", settings.get("GUARD_HOME")) or ".guard").expanduser()
    return "7" if (root / "accounts.vault").is_file() and not missing_settings("check") else "1"


def menu() -> None:
    prepare_config()
    while True:
        print(MENU)
        default = default_choice()
        choice = input(f"Номер пункта или Enter для пункта {default}: ").strip() or default
        if choice == "0":
            return
        if choice == "6":
            edit_config()
            continue
        command = COMMANDS.get(choice)
        if not command:
            print("Введите номер от 0 до 7.")
            continue
        if command in {"bot", "link", "run", "check"} and missing_settings(command):
            if command == "check":
                print(
                    "Для запуска в одном окне заполните BOT_TOKEN, ADMIN_ID, BOT_USERNAME, "
                    "API_ID и API_HASH в .env. Если вы не администратор, используйте пункты 2 и 3. "
                    "Узнать свой ID можно через пункт 1 и команду /id."
                )
            elif command == "bot":
                print(
                    "Заполните BOT_TOKEN от @BotFather и свой ADMIN_ID. "
                    "Если ID неизвестен, оставьте ADMIN_ID=0 и напишите боту /id после запуска."
                )
            else:
                print(
                    "Заполните BOT_USERNAME, API_ID и API_HASH с my.telegram.org/apps. "
                    "Никому не показывайте QR-код и не отправляйте коды входа в чат."
                )
            edit_config()
            if missing_settings(command):
                print("Нужные поля остались пустыми. Запуск отменён.")
                continue
        if command == "bot":
            print(
                "Откройте своего бота в Telegram и отправьте /start. Для привязки профиля "
                "нажмите «Привязать» или отправьте /login. Для остановки бота нажмите Ctrl+C.",
                flush=True,
            )
        result = subprocess.run([sys.executable, "-m", "guard", command])
        if result.returncode == 130:
            return


def main() -> int:
    try:
        install_if_needed()
        menu()
    except (KeyboardInterrupt, EOFError):
        return 0
    except RuntimeError as exc:
        print(exc)
        return 1
    except (OSError, subprocess.CalledProcessError):
        print(
            "Не удалось завершить настройку. Проверьте подключение к интернету, "
            "права на папку и наличие Блокнота в Windows."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
