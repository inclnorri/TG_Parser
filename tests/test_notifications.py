import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from apartment_radar.bot.notifications import distribute
from apartment_radar.bot.repository import Repository
from apartment_radar.collector import project
from apartment_radar.sources.base import Feed, Post
from apartment_radar.storage.repository import Store


def test_public_notifications(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    store = Store(tmp_path)
    repo = Repository(store.engine, ["testflats"])
    bot = Mock(send_message=AsyncMock())
    feed = Feed(-1000000000123, "testflats", "аренда")
    store.register(feed)

    def publish(num, price, old=False, source=feed):
        date = datetime.now(UTC) - timedelta(days=int(old))
        text = f"Сдам 1к на длительный срок, {price}к + КУ"
        raw_id = store.append(source, Post(source.id, num, "post", date, text=text))
        project(store, raw_id, text)
        return raw_id

    def drain():
        while asyncio.run(distribute(bot, repo)):
            pass

    for uid, budget in [(1, 40000), (2, 60000), (3, 30000)]:
        repo.register(uid, uid)
        repo.save(uid, {"max_price": budget, "rooms": ["1"]})
    publish(1, 35, old=True)
    publish(2, 50)
    publish(3, 35)
    other = Feed(-1000000000124, "otherflats", "архив")
    store.register(other)
    publish(1, 19, source=other)
    manual = publish(4, 45)
    repo.reserve(2, manual)
    repo.delivery(2, manual, "sent")
    drain()
    assert [
        (c.args[0], c.args[1].split("https://t.me/testflats/")[1].split('"')[0])
        for c in bot.send_message.await_args_list
    ] == [(1, "3"), (2, "2"), (2, "3")]
    repo = Repository(store.engine, ["testflats"])
    drain()
    assert bot.send_message.await_count == 3
    repo.pause(2)
    repo.save(1, None)
    publish(5, 50)
    drain()
    repo.resume(2)
    publish(6, 50)
    method = SendMessage(chat_id=2, text="объявление")
    bot.send_message.side_effect = [TelegramRetryAfter(method, "пауза", retry_after=1), True]
    drain()
    assert bot.send_message.await_count == 5
    publish(7, 50)
    bot.send_message.side_effect = TelegramForbiddenError(method, "заблокирован")
    drain()
    publish(8, 50)
    drain()
    assert bot.send_message.await_count == 6
    store.engine.dispose()
