import asyncio

import structlog
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

from .cards import render
from .criteria import STEPS, bucket

log = structlog.get_logger()


async def distribute(bot, repo):
    """За один проход отправляем не более одной карточки каждому подписчику."""
    progress = False
    for sub in repo.subscribers():
        for event in repo.events(sub.notify_cursor):
            if not repo.subscribed(sub):
                break
            card = None
            if event.posted_at and event.posted_at >= sub.notify_since:
                card = next(repo.cards(sub.user_id, (event.channel_id, event.msg_id)), None)
            if (
                not card
                or bucket(card.values, sub.criteria_json, STEPS) != "matches"
                or not repo.reserve(sub.user_id, card.id)
            ):
                repo.advance(sub, event.id)
                progress = True
                continue
            try:
                await bot.send_message(sub.chat_id, "Новое объявление\n" + render(card))
            except TelegramRetryAfter as exc:
                repo.delivery(sub.user_id, card.id, None)
                await asyncio.sleep(exc.retry_after + 0.1)
                return True
            except TelegramForbiddenError:
                repo.delivery(sub.user_id, card.id, None)
                repo.active(sub.user_id, False)
                break
            except TelegramBadRequest:
                repo.delivery(sub.user_id, card.id, "rejected")
                log.warning("Telegram отклонил карточку рассылки")
            except (TelegramNetworkError, TelegramServerError):
                repo.delivery(sub.user_id, card.id, "uncertain")
                log.warning("Доставка карточки не подтверждена")
            else:
                repo.delivery(sub.user_id, card.id, "sent")
            repo.advance(sub, event.id)
            progress = True
            await asyncio.sleep(0.055)
            break
    return progress


async def notify(bot, repo):
    while True:
        progress = await distribute(bot, repo)
        await asyncio.sleep(1.05 if progress else 3)
