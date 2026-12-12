"""Telegram operations for one already authorized local user session."""

import asyncio
from dataclasses import dataclass

from telethon import TelegramClient, errors, functions, password, types

# Service users from Telegram Android's UserObject.isService.
_SERVICE_IDS = {333000, 777000, 42777}
_MAX_PARTS = 1000
_RPC_TIMEOUT = 45


@dataclass(frozen=True, slots=True)
class Result:
    text: str
    deleted: bool = False


def _hint(error: Exception) -> str:
    """Never interpolate raw RPC errors, requests, peer IDs or session data."""
    if isinstance(error, (errors.FloodWaitError, errors.FloodPremiumWaitError)):
        return f"Telegram ограничил запросы на {error.seconds} с."
    if isinstance(error, (errors.UnauthorizedError, errors.AuthKeyError)):
        return "Проверьте сеанс на своём устройстве."
    if isinstance(error, (errors.PasswordTooFreshError, errors.SessionTooFreshError)):
        return "Telegram временно ограничил действие после смены пароля или входа."
    if isinstance(error, (errors.PasswordHashInvalidError, errors.SrpPasswordChangedError)):
        return "Telegram отклонил двухэтапную проверку."
    if isinstance(error, (OSError, errors.ServerError, errors.TimedOutError)):
        return "Не получен ответ Telegram."
    return "Не удалось выполнить запрос к Telegram."


async def _matches(client: TelegramClient, expected_id: int) -> bool:
    async with asyncio.timeout(_RPC_TIMEOUT):
        me = await client.get_me()
    return isinstance(me, types.User) and me.id == expected_id and not me.bot and not me.deleted


async def _snapshot(
    client: TelegramClient, expected_id: int
) -> list[tuple[types.InputPeerUser, int]]:
    # Finish pagination before changing dialog order. folder=None includes the archive.
    targets = []
    async with asyncio.timeout(180):
        async for dialog in client.iter_dialogs(limit=None, folder=None):
            user = dialog.entity
            if (
                not isinstance(user, types.User)
                or user.bot
                or user.support
                or user.is_self
                or user.id == expected_id
                or user.id in _SERVICE_IDS
            ):
                continue
            peer = dialog.input_entity
            last = dialog.dialog.top_message
            if not isinstance(peer, types.InputPeerUser) or peer.user_id != user.id:
                raise ValueError("Unexpected peer")
            if last < 0:
                raise ValueError("Unexpected history boundary")
            if last:
                targets.append((peer, last))
    return targets


async def _clear(
    client: TelegramClient, targets: list[tuple[types.InputPeerUser, int]]
) -> tuple[int, str]:
    done = 0
    for peer, last in targets:
        # Telegram may process a long history in parts. Keep the same upper
        # bound on each call so newer messages are outside this operation.
        request = functions.messages.DeleteHistoryRequest(peer=peer, max_id=last, revoke=True)
        try:
            for _ in range(_MAX_PARTS):
                async with asyncio.timeout(_RPC_TIMEOUT):
                    result = await client(request)
                if result.offset == 0:
                    done += 1
                    break
                if result.offset < 0:
                    return done, "Telegram не подтвердил обработку всей истории."
            else:
                return done, "Достигнут предел запросов для одной переписки."
        except (errors.BadRequestError, errors.ForbiddenError):
            # A single inaccessible peer needn't prevent clearing other chats.
            continue
        except Exception as error:
            return done, _hint(error)
    return done, "" if done == len(targets) else "Часть диалогов недоступна."


async def _remove_account(
    client: TelegramClient, two_factor: str | None, live: bool, summary: str
) -> Result:
    async with asyncio.timeout(_RPC_TIMEOUT):
        state = await client(functions.account.GetPasswordRequest())
    if not isinstance(state.has_password, bool):
        return Result(summary + "Не удалось проверить защиту аккаунта.")
    if state.has_password and not two_factor:
        # Omitting proof on a protected account can start a delayed reset.
        return Result(
            summary + "Для удаления аккаунта запустите программу локально с --ask-2fa. "
            "Не отправляйте пароль в чат."
        )
    if not live:
        return Result(summary + "Запрос на удаление аккаунта не отправлялся.")

    proof = None
    if state.has_password:
        proof = await asyncio.to_thread(password.compute_check, state, two_factor)
    request = functions.account.DeleteAccountRequest(reason="", password=proof)
    try:
        async with asyncio.timeout(_RPC_TIMEOUT):
            deleted = await client(request)
    except errors.TwoFaConfirmWaitError as error:
        return Result(
            summary + f"Telegram отложил удаление на {error.seconds} с. "
            "Проверьте служебное сообщение Telegram."
        )
    except Exception as error:
        return Result(
            summary
            + "Удаление аккаунта не подтверждено. "
            + _hint(error)
            + " Проверьте аккаунт перед повторной попыткой."
        )
    if deleted is True:
        return Result(summary + "Telegram подтвердил удаление аккаунта.", deleted=True)
    return Result(summary + "Telegram не подтвердил удаление аккаунта.")


async def execute(
    client: TelegramClient,
    expected_id: int,
    action: str,
    *,
    live: bool,
    two_factor: str | None = None,
) -> Result:
    """Run an owner-confirmed action. The caller disables Telethon RPC retries."""
    if action not in ("chats", "delete", "both") or not isinstance(live, bool):
        raise ValueError("Invalid action or mode")

    summary = "" if live else "Пробный режим. Изменений нет. "
    mismatch = "Сеанс не принадлежит выбранному аккаунту или недействителен."
    try:
        if not await _matches(client, expected_id):
            return Result(summary + mismatch)
        if action != "delete":
            targets = await _snapshot(client, expected_id)
            if live:
                done, issue = await _clear(client, targets)
                summary = (
                    f"По данным Telegram, у обоих очищено {done} из {len(targets)} личных чатов. "
                    if targets
                    else "Нет личных чатов для очистки. "
                )
                if issue:
                    summary += issue
                    if action == "both":
                        summary += " Удаление аккаунта пропущено."
                    return Result(summary)
            else:
                summary += f"Личных чатов для очистки — {len(targets)}. "
            if action == "chats":
                return Result(summary.rstrip())
            if live and not await _matches(client, expected_id):
                return Result(summary + mismatch)
        return await _remove_account(client, two_factor, live, summary)
    except Exception as error:
        return Result(summary + "Операция остановлена. " + _hint(error))
