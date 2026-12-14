import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import Update

from apartment_radar.bot.cards import render
from apartment_radar.bot.criteria import STEPS, Step, bucket, parse_choices, parse_price
from apartment_radar.bot.interface import Interface
from apartment_radar.bot.repository import Repository
from apartment_radar.sources.base import Feed, Post
from apartment_radar.storage.models import shown, user_criteria
from apartment_radar.storage.repository import Store


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path)
    yield instance
    instance.engine.dispose()


def insert(store, number, price=45000, rooms=1, **extra):
    feed = Feed(-1000000000123, "rental_test", "тест")
    store.register(feed)
    date = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=number)
    post = Post(feed.id, number, "post", date, text="<текст> & квартира " * 40)
    raw_id = store.append(feed, post)
    values = dict(
        base_price=price,
        rooms=rooms,
        format=f"{rooms}к" if rooms else None,
        rental_term="на год",
        metro="Беговая",
        **extra,
    )
    store.project(raw_id, "rules-3", {k: {"value": v} for k, v in values.items()})
    return raw_id


@pytest.mark.parametrize("value", ["45000", "45 000", "45к", "45 т.р.", "45 К"])
def test_price(value):
    assert parse_price(value) == 45000


@pytest.mark.parametrize("value", ["0", "-4к", "500", "ку", "45 00", "1234567890", "NaN"])
def test_invalid_price(value):
    with pytest.raises(ValueError):
        parse_price(value)


def test_user_isolation_and_revisions(store):
    repo = Repository(store.engine)
    repo.register(1, 1)
    with store.engine.begin() as conn:
        conn.execute(
            user_criteria.insert().values(
                user_id=2, chat_id=2, updated_at=datetime.now(UTC), is_active=True
            )
        )
    repo.save(1, {"max_price": 45000})
    repo.save(2, {"max_price": 100000})
    assert repo.criteria(1) != repo.criteria(2)
    a = insert(store, 1)
    b = insert(store, 2)
    c = insert(store, 3)
    d = insert(store, 4)
    insert(store, 5, rooms=4)
    unknown = insert(store, 6, price=None)
    repo.reserve(1, a)
    repo.delivery(1, a, "sent")
    stamp = datetime(2026, 1, 2, tzinfo=UTC)
    revised = store.append(
        Feed(-1000000000123, "rental_test", "тест"),
        Post(-1000000000123, 1, "edit", stamp, stamp + timedelta(days=30), text="правка"),
    )
    store.project(
        revised,
        "rules-3",
        {"base_price": {"value": 32000}, "rooms": {"value": 1}, "rental_term": {"value": "год"}},
    )
    store.append(Feed(-1000000000123, "rental_test", "тест"), Post(-1000000000123, 2, "delete"))
    store.project(c, "rules-10", None)
    assert [r.id for r in repo.page(1, {"rooms": ["1"]}, STEPS, "matches", None)[0]] == [d]
    rows, _, n = repo.page(2, {}, STEPS, "matches", None)
    assert [r.id for r in rows] == [d + 1, d, a] and n == 1
    assert b not in [r.id for r in rows]
    assert repo.page(2, {}, STEPS, "unknown", None)[0][0].id == unknown
    html = render(rows[0])
    assert len(html) < 4096 and "&lt;текст&gt;" in html and "https://t.me/rental_test/5" in html


class LocalSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.markup = None

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if getattr(method, "reply_markup", None):
            self.markup = method.reply_markup
        return True

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b""


class Conversation:
    def __init__(self, repo, steps=STEPS):
        self.seq = 0
        self.api = LocalSession()
        self.bot = Bot(f"{123}:{'x' * 40}", session=self.api)
        self.dp = Dispatcher()
        self.dp.include_router(Interface(repo, steps).router())

    async def update(self, uid=100, text=None, callback=None):
        self.seq += 1
        actor = dict(id=uid, is_bot=False, first_name="Тест")
        message = dict(
            message_id=self.seq,
            date=1,
            chat=dict(id=uid, type="private"),
            from_user=actor,
            text=text or "вопрос",
        )
        if callback is None:
            payload = dict(message=message)
        else:
            payload = dict(
                callback_query=dict(
                    id=str(self.seq),
                    from_user=actor,
                    chat_instance="1",
                    message=message,
                    data=callback,
                )
            )
        update = Update.model_validate(
            dict(update_id=self.seq, **payload), context={"bot": self.bot}
        )
        await self.dp.feed_update(self.bot, update)

    async def click(self, title):
        button = next(
            b
            for row in self.api.markup.inline_keyboard
            for b in row
            if b.text.removeprefix("✅ ") == title
        )
        assert len(button.callback_data.encode()) <= 64
        start = len(self.api.calls)
        await self.update(callback=button.callback_data)
        assert isinstance(self.api.calls[start], AnswerCallbackQuery)

    def texts(self):
        return [c.text for c in self.api.calls if isinstance(c, SendMessage)]


def test_dispatcher_flow_and_pagination(store):
    repo = Repository(store.engine)
    for n in range(1, 9):
        insert(store, n)
    for n in range(9, 16):
        insert(store, n, price=None)

    async def exercise():
        chat = Conversation(repo)
        await chat.update(uid=99, text="/start")
        assert chat.texts()[-1] == STEPS[0].prompt
        await chat.update(text="/start")
        assert chat.texts()[-1] == STEPS[0].prompt
        await chat.update(text="мусор")
        assert "например" in chat.texts()[-1]
        await chat.update(text="45к")
        await chat.click("1")
        await chat.click("2")
        await chat.click("Готово")
        assert repo.criteria(100) is None
        await chat.click("Искать")
        assert repo.criteria(100) == dict(rooms=["1", "2"], max_price=45000)
        assert len([t for t in chat.texts() if "Открыть пост" in t]) == 5
        await chat.click("Показать ещё")
        assert len([t for t in chat.texts() if "Открыть пост" in t]) == 8
        await chat.click("Без параметров (7)")
        await chat.click("Показать ещё")
        cards = [t for t in chat.texts() if "Открыть пост" in t]
        assert len(set(cards)) == len(cards) == 15
        await chat.update(text="/settings")
        await chat.click("Цена")
        await chat.update(text="25 т.р.")
        assert repo.criteria(100)["max_price"] == 45000
        await chat.click("Искать")
        assert repo.criteria(100) == dict(rooms=["1", "2"], max_price=25000)
        await chat.update(text="/start")
        await chat.click("Не важно")
        await chat.click("Не важно")
        await chat.click("Готово")
        await chat.click("Изменить")
        await chat.click("Комнаты")
        await chat.click("Студия")
        await chat.click("Готово")
        assert repo.criteria(100)["max_price"] == 25000
        await chat.click("Искать")
        assert repo.criteria(100) == dict(rooms=["студия"], max_price=None)
        await chat.update(uid=101, text="/search")
        assert chat.texts()[-1] == STEPS[0].prompt
        await chat.update(text="/reset")
        assert repo.criteria(100) is None
        await chat.update(text="/search")
        assert chat.texts()[-1] == STEPS[0].prompt
        with store.engine.connect() as conn:
            assert conn.scalar(sa.select(sa.func.count()).select_from(shown)) == 15

    asyncio.run(exercise())


def test_search_status_and_pause_buttons(store):
    repo = Repository(store.engine)

    async def exercise():
        chat = Conversation(repo)
        await chat.update(text="/status")
        assert "Уведомления выключены" in chat.texts()[-1]
        await chat.click("Настроить поиск")
        await chat.update(text="45к")
        await chat.click("Студия")
        await chat.update(text="/status")
        assert "после подтверждения" in chat.texts()[-1]
        await chat.click("Готово")
        await chat.click("Искать")
        result = chat.texts()[-1]
        assert "45 000" in result and "студия" in result and "Получать новые" in result
        assert repo.profile(100)[1] is False
        await chat.click("Да, уведомлять")
        assert "Уведомления включены" in chat.texts()[-1]
        assert "Новых подходящих квартир пока нет" in result
        await chat.update(text="/status")
        await chat.click("Поставить на паузу")
        assert "Уведомления на паузе" in chat.texts()[-1]
        await chat.click("Найти квартиры")
        assert "Уведомления на паузе" in chat.texts()[-1]
        await chat.update(text="/status")
        await chat.click("Включить уведомления")
        assert repo.profile(100) == ({"max_price": 45000, "rooms": ["студия"]}, True)
        await chat.update(uid=101, text="/status")
        assert "45 000" not in chat.texts()[-1]
        assert "Уведомления выключены" in chat.texts()[-1]

    asyncio.run(exercise())


def test_adding_metro_only_via_registry(store):
    repo = Repository(store.engine)
    insert(store, 1)
    metro = Step(
        "metro",
        "Метро",
        "Какие станции?",
        "multi",
        parse_choices,
        lambda v, c: v["metro"] in c if v.get("metro") else None,
        ", ".join,
        lambda r: r.options("metro"),
    )
    steps = (*STEPS, metro)

    async def exercise():
        chat = Conversation(repo, steps)
        await chat.update(text="/start")
        await chat.click("Не важно")
        await chat.click("Готово")
        assert chat.texts()[-1] == metro.prompt
        await chat.click("Беговая")
        await chat.click("Готово")
        await chat.click("Искать")
        assert repo.criteria(100)["metro"] == ["Беговая"]
        assert any("Открыть пост" in t for t in chat.texts())

    asyncio.run(exercise())
    assert (
        bucket(dict(rooms=1, base_price=35000, metro="Лесная"), {"metro": ["Беговая"]}, steps)
        is None
    )
