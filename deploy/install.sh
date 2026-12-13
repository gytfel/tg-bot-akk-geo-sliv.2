#!/usr/bin/env bash
# Run from an interactive Ubuntu SSH terminal. Only the profile menu is installed.
set +x
set -euo pipefail
umask 022

if (( $# > 1 )) || [[ -n ${1:-} && $1 != --configure ]]; then
    echo 'Использование: bash deploy/install.sh [--configure]' >&2
    exit 2
fi
if (( EUID != 0 )); then
    exec sudo -- bash "$0" "$@"
fi
if [[ ! -d /run/systemd/system ]]; then
    echo 'Для запуска нужна Ubuntu с работающим systemd.' >&2
    exit 1
fi
cd -- "$(dirname -- "$0")/.."
app=/opt/telegram-guard
config=/etc/telegram-guard/bot.env
unit=telegram-guard.service

configure() {
    local token admin saved='' tmp
    if [[ -s $config ]]; then
        IFS= read -r saved < "$config"
        saved=${saved#BOT_TOKEN=}
        echo 'Нажмите Enter в поле токена, чтобы оставить прежний.'
    fi
    read -r -s -p 'BOT_TOKEN от @BotFather (ввод скрыт) > ' token
    echo
    token=${token:-$saved}
    if [[ ! $token =~ ^[1-9][0-9]+:[A-Za-z0-9_-]{20,}$ ]]; then
        echo 'Неверный формат BOT_TOKEN. Запустите установку ещё раз.' >&2
        exit 1
    fi
    read -r -p 'Ваш числовой Telegram ID (0, если неизвестен) > ' admin
    if [[ ! $admin =~ ^(0|[1-9][0-9]{0,15})$ ]]; then
        echo 'В ADMIN_ID нужны только цифры. Настройки не изменены.' >&2
        exit 1
    fi
    tmp=$(mktemp "$config.XXXXXXXX")
    printf 'BOT_TOKEN=%s\nADMIN_ID=%s\n' "$token" "$admin" > "$tmp"
    mv -fT -- "$tmp" "$config"
}

if [[ ${1:-} == --configure && -f /etc/systemd/system/$unit && -s $config ]]; then
    configure
else
    if ! /usr/bin/python3 -I -c 'import ensurepip, venv' 2>/dev/null || [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
        apt-get update
        apt-get install -y --no-install-recommends python3-venv ca-certificates
    fi
    /usr/bin/python3 -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Нужен Python 3.11 или новее.")'
    install -d -m 0755 "$app/guard"
    install -d -m 0700 /etc/telegram-guard
    /usr/bin/python3 -I -m venv "$app/venv"
    "$app/venv/bin/python" -I -m pip install --disable-pip-version-check \
        --only-binary=:all: --retries 6 --timeout 45 -r deploy/requirements.txt
    if [[ ! -s $config || ${1:-} == --configure ]]; then
        configure
    fi
    install -m 0644 guard/{__init__,access,profiles,protocol,bot,server}.py "$app/guard/"
    install -m 0644 "deploy/$unit" "/etc/systemd/system/$unit"
    systemctl daemon-reload
fi

systemctl enable "$unit"
if ! systemctl restart "$unit"; then
    journalctl --no-pager -u "$unit" -n 12
    echo 'Для замены токена или ID выполните bash deploy/install.sh --configure' >&2
    exit 1
fi
echo 'Служба запущена, автозапуск включён. Можно закрыть SSH.'
if grep -qx 'ADMIN_ID=0' "$config"; then
    echo 'Вход закрыт. Напишите боту /id и выполните bash deploy/install.sh --configure'
else
    echo 'Проверка в личном чате с ботом — /start, /login, /accounts и /users.'
fi
