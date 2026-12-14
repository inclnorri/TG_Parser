import asyncio

import structlog
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

from .cards import send_card
from .criteria import registry

log = structlog.get_logger()


async def distribute(bot, repo):
    """За один проход отправляем не более одной карточки каждому подписчику."""
    progress = False
    for uid, total in repo.summaries():
        try:
            await bot.send_message(
                uid, f"Ещё {total} новых, смотри поиск /search. Проверьте нужный режим через /mode."
            )
        except TelegramForbiddenError:
            repo.active(uid, False)
        except (TelegramBadRequest, TelegramNetworkError, TelegramServerError, TelegramRetryAfter):
            log.warning("Не удалось подтвердить отправку счётчика")
    words = repo.words()
    for sub in repo.subscribers():
        for event in repo.events(sub.notify_cursor):
            if not repo.subscribed(sub):
                break
            card = None
            if event.posted_at and event.posted_at >= sub.notify_since:
                card = next(
                    repo.cards(sub.user_id, (event.channel_id, event.msg_id), sub.mode), None
                )
            if card:
                result = repo.decide(
                    sub.user_id, card, sub.criteria_json, registry(sub.mode), words
                )
                repo.record(sub.user_id, sub.mode, {card.id: result})
                if result != "matches" or card.stale or repo.quota(sub.user_id, card) != "card":
                    card = None
            if not card or not repo.reserve(sub.user_id, card.id):
                repo.advance(sub, event.id)
                progress = True
                continue
            repo.mark_prices([card])
            try:

                def allowed(sub=sub, event=event, card=card):
                    if not repo.subscribed(sub):
                        return False
                    latest = next(
                        repo.cards(
                            sub.user_id,
                            (event.channel_id, event.msg_id),
                            sub.mode,
                            include_shown=True,
                        ),
                        None,
                    )
                    return bool(
                        latest
                        and latest.text == card.text
                        and repo.decide(
                            sub.user_id, latest, sub.criteria_json, registry(sub.mode), repo.words()
                        )
                        == "matches"
                    )

                if not await send_card(
                    bot, sub.chat_id, card, repo.settings, "Новое объявление\n", allowed
                ):
                    repo.retry_push(sub.user_id, card.id)
                    break
            except TelegramRetryAfter as exc:
                repo.retry_push(sub.user_id, card.id)
                await asyncio.sleep(exc.retry_after + 0.1)
                return True
            except TelegramForbiddenError:
                repo.retry_push(sub.user_id, card.id)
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
