import asyncio
import logging
from contextlib import suppress
from urllib.request import getproxies, proxy_bypass

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramConflictError,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import SendDocument, SendMediaGroup, SendMessage, SendPhoto
from aiogram.types import BotCommand, BotCommandScopeChat
from aiogram.utils.token import TokenValidationError

from ..errors import SetupError
from ..settings import channels
from ..storage.catalog import configure, setting
from ..storage.repository import Store
from .interface import ADMIN_COMMANDS, COMMANDS, Interface
from .notifications import notify
from .repository import Repository

log = structlog.get_logger()


async def resilient(make_request, bot, method):
    for attempt in range(4):
        try:
            return await make_request(bot, method)
        except TelegramRetryAfter as exc:
            # Ответ 429 однозначно отклоняет только текущий запрос, даже после альбома.
            if attempt == 3:
                raise
            await asyncio.sleep(exc.retry_after + 0.1)
        except (TelegramNetworkError, TelegramServerError):
            # После тайм-аута sendMessage доставка могла состояться.
            if (
                isinstance(method, (SendMessage, SendDocument, SendPhoto, SendMediaGroup))
                or attempt == 3
            ):
                raise
            await asyncio.sleep(2**attempt)


async def poll(bot, dispatcher, repo):
    offset = None
    delay = 1
    connected = False
    while True:
        try:
            updates = await bot.get_updates(
                offset=offset,
                timeout=30 if connected else 0,
                allowed_updates=["message", "callback_query", "my_chat_member"],
                request_timeout=45,
            )
        except TelegramConflictError as exc:
            raise SetupError(
                "Конфликт polling. Остановите другой процесс этого бота или отключите активный webhook."
            ) from exc
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 0.1)
            continue
        except (TelegramNetworkError, TelegramServerError):
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
            continue
        delay = 1
        if not connected:
            log.info("получение обновлений подключено")
            connected = True
        for update in updates:
            event = update.event
            sender = getattr(event, "from_user", None)
            try:
                await dispatcher.feed_update(bot, update)
            except TelegramForbiddenError:
                if sender:
                    repo.active(sender.id, False)
            except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter):
                log.warning("Не удалось подтвердить доставку ответа Telegram")
            except TelegramBadRequest:
                log.warning("Telegram отклонил ответ на обновление")
            offset = update.update_id + 1


async def run_bot(settings):
    if not settings.bot_token:
        raise SetupError("Заполните BOT_TOKEN в локальном .env")
    proxy = settings.bot_proxy_url.get_secret_value() if settings.bot_proxy_url else None
    if not proxy and not proxy_bypass("api.telegram.org"):
        proxy = getproxies().get("https")
    try:
        bot = Bot(
            settings.bot_token.get_secret_value(),
            session=AiohttpSession(proxy=proxy, timeout=20),
            default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
        )
    except TokenValidationError:
        raise SetupError("Проверьте формат BOT_TOKEN в .env") from None
    logging.getLogger("aiogram").addHandler(logging.NullHandler())
    logging.getLogger("aiogram").propagate = False
    bot.session.middleware(resilient)
    store = None
    dp = Dispatcher()
    try:
        me = await bot.get_me()
        log.info("бот готов", username=me.username)
        store = Store(settings.data_dir)
        repo = Repository(store.engine, channels(settings.channels_file), settings)
        (settings.data_dir / "bot-start.txt").unlink(missing_ok=True)
        ui = Interface(repo)
        dp.include_router(ui.router())
        await bot.set_my_commands(
            [BotCommand(command=c, description=d) for c, d in COMMANDS.items()]
        )
        previous = set(setting(store.engine, "admin_menus", []))
        installed = set()
        for uid in previous | settings.admins:
            scope = BotCommandScopeChat(chat_id=uid)
            try:
                if uid in settings.admins:
                    await bot.set_my_commands(
                        [
                            BotCommand(command=c, description=d)
                            for c, d in (COMMANDS | ADMIN_COMMANDS).items()
                        ],
                        scope=scope,
                    )
                    installed.add(uid)
                else:
                    await bot.delete_my_commands(scope=scope)
            except (TelegramBadRequest, TelegramForbiddenError):
                log.warning("Не удалось обновить меню администратора")
        configure(store.engine, "admin_menus", sorted(installed))
        tasks = [asyncio.create_task(poll(bot, dp, repo)), asyncio.create_task(notify(bot, repo))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except TelegramUnauthorizedError:
        raise SetupError("Telegram отклонил BOT_TOKEN. Проверьте токен в .env") from None
    finally:
        with suppress(Exception):
            await dp.storage.close()
        await bot.session.close()
        if store:
            store.engine.dispose()
