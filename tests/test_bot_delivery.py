import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import sqlalchemy as sa
from aiogram.exceptions import TelegramConflictError, TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import GetMe, GetUpdates, SendMessage

from apartment_radar.bot.repository import Repository
from apartment_radar.bot.runtime import poll, resilient
from apartment_radar.errors import SetupError
from apartment_radar.storage.models import user_criteria
from apartment_radar.storage.repository import Store


def test_block_deactivates_and_conflict_stops(tmp_path):
    store = Store(tmp_path)
    try:
        repo = Repository(store.engine)
        repo.register(19, 19)
        update = SimpleNamespace(
            update_id=120, event=SimpleNamespace(from_user=SimpleNamespace(id=19))
        )
        bot = Mock()
        bot.get_updates = AsyncMock(
            side_effect=[[update], TelegramConflictError(GetUpdates(), "конфликт")]
        )
        dispatcher = Mock()
        dispatcher.feed_update = AsyncMock(
            side_effect=TelegramForbiddenError(
                SendMessage(chat_id=19, text="тест"), "blocked by the user"
            )
        )
        with pytest.raises(SetupError, match="Конфликт"):
            asyncio.run(poll(bot, dispatcher, repo))
        assert bot.get_updates.await_args.kwargs["offset"] == 121
        with store.engine.connect() as conn:
            assert conn.scalar(sa.select(user_criteria.c.is_active)) is False
    finally:
        store.engine.dispose()


def test_retry_network_backoff(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("apartment_radar.bot.runtime.asyncio.sleep", sleep)
    method = GetMe()
    request = AsyncMock(
        side_effect=[
            TelegramNetworkError(method, "сеть"),
            TelegramNetworkError(method, "сеть"),
            True,
        ]
    )
    assert asyncio.run(resilient(request, None, method)) is True
    assert [call.args[0] for call in sleep.await_args_list] == [1, 2]
    send = SendMessage(chat_id=3, text="карточка")
    request = AsyncMock(side_effect=TelegramNetworkError(send, "ответ потерян"))
    with pytest.raises(TelegramNetworkError):
        asyncio.run(resilient(request, None, send))
    assert request.await_count == 1
