import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
import sqlalchemy as sa
from aiogram.methods import SendDocument, SendMessage
from alembic import command
from alembic.config import Config
from test_bot import Conversation

from apartment_radar.bot.actions import csv_file
from apartment_radar.bot.cards import controls, render, send_card
from apartment_radar.bot.criteria import (
    DEPOSIT,
    EQUIPMENT,
    FAMILY,
    FEE,
    FLOOR,
    SORTS,
    evaluate,
    registry,
)
from apartment_radar.bot.notifications import distribute
from apartment_radar.bot.repository import Repository
from apartment_radar.collector import project
from apartment_radar.normalization.rules import normalize
from apartment_radar.photos import directory, key_for, put
from apartment_radar.settings import BotSettings
from apartment_radar.sources.base import Feed, Post
from apartment_radar.storage.catalog import enabled_specs, observe, set_feed
from apartment_radar.storage.models import (
    daily,
    listing_events,
    listings,
    personal,
    pushes,
    raw,
    reasons,
    user_criteria,
)
from apartment_radar.storage.repository import Store, database_url

FEED = Feed(-1000000000123, "testflats", "тест")
LONG = "Сдам 1к на год, 45000 ₽/мес. Метро Лесная."
DAY = "Сдаётся студия посуточно, 3 500 ₽/сутки, от 2 суток, до 4 гостей, 3 спальных места, залог 5к, выходные +20%"
SPAN = " Свободно с 15.12.2027 по 20.12.2027"


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path)
    store.register(FEED)
    repo = Repository(
        store.engine,
        ["testflats"],
        BotSettings(_env_file=None, admin_ids="100", data_dir=tmp_path, market_min=3, push_limit=1),
    )
    for uid in (100, 101):
        repo.register(uid, uid)
    yield store, repo
    store.engine.dispose()


def add(store, i, text, kind="post"):
    now = datetime.now(UTC)
    post = Post(FEED.id, i, kind, now, now if kind == "edit" else None, text)
    key = store.append(FEED, post)
    if kind != "delete":
        project(store, key, text)
    return key


def test_preserve_legacy(tmp_path):
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = database_url(tmp_path)
    command.upgrade(cfg, "0004")
    engine = sa.create_engine(cfg.attributes["database_url"])
    with engine.begin() as conn:
        conn.exec_driver_sql(
            """INSERT INTO user_criteria VALUES (1,1,'{"rooms":["1"]}','2026-01-01',1,'2026-01-02',17)"""
        )
        before = conn.exec_driver_sql("select * from user_criteria").all()
    command.upgrade(cfg, "head")
    repo = Repository(engine)
    assert repo.profile(1) == ({"rooms": ["1"]}, True)
    with engine.begin() as conn:
        conn.execute(user_criteria.update().values(mode="daily"))
    assert repo.profile(1) == ({"rooms": ["1"]}, True)
    command.downgrade(cfg, "0004")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("select * from user_criteria").all() == before
    engine.dispose()


def test_only_long_and_unspecified(env):
    store, r = env
    for i, t in enumerate(
        [LONG, DAY + SPAN, DAY, "Сдам студию. Цена 35к", LONG + " 3000 ₽ за ночь"], 1
    ):
        add(store, i, t)
    r.save(100, {"max_price": 50000})

    def ids(group="matches"):
        return [c.id for c in r.search(100, r.criteria(100), registry(), group)[0]]

    assert ids() == [1]
    assert ids("unclassified") == [4]
    assert not ids("unknown")
    with store.engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(raw)) == 5
        assert conn.scalar(sa.select(sa.func.count()).select_from(listings)) == 2
        assert conn.scalar(sa.select(sa.func.count()).select_from(listing_events)) == 2
    assert normalize(DAY).base_price.value is None


@pytest.mark.parametrize(
    "marker",
    [
        "посуточно",
        "сутки",
        "за ночь",
        "от 3 суток",
        "3000 ₽/сутки",
        "2500 в день",
        "на 3 ночи",
        "суточная аренда",
        "3000 ₽/д",
    ],
)
def test_daily(marker):
    assert normalize(f"Сдам квартиру {marker}").segment.value == "daily"


@pytest.mark.parametrize(
    "key,choice,violation",
    [
        ("floor_rules", [FLOOR[0]], {"floor": 1}),
        ("floor_rules", [FLOOR[1]], {"last_floor": True}),
        ("floor_rules", [FLOOR[2]], {"lift": False}),
        ("location", ["Лесная"], {"metro": "Беговая"}),
        ("fee", [FEE[0]], {"commission": "10%"}),
        ("fee", [FEE[1]], {"contact_type": "агент"}),
        ("deposit_rules", [DEPOSIT[0]], {"deposit": 1000}),
        ("deposit_rules", [DEPOSIT[1]], {"split": False}),
        ("max_deposit", 5000, {"deposit": 5001}),
        ("family", [FAMILY[0]], {"pets": False}),
        ("family", [FAMILY[1]], {"children": False}),
        *[("equipment", [k], {v: False}) for k, v in EQUIPMENT.items()],
    ],
)
def test_gaps(key, choice, violation):
    steps = registry()
    v = {"segment": "long", "rooms": 1, "base_price": 4000}
    reason, gaps = evaluate(v, {key: choice}, steps)
    assert not reason and gaps
    assert evaluate({**v, **violation}, {key: choice}, steps)[0]


def test_budget_and_metadata():
    f = normalize(
        LONG
        + " КУ 5000 ₽. 1 этаж, нет лифта, с животными нельзя, агент, залог 20к, без комиссии, есть холодильник, без стиральной машины"
    )
    v = {k: d["value"] for k, d in f.model_dump().items()}
    assert (v["base_price"], v["utilities_cost"], v["floor"], v["lift"]) == (45000, 5000, 1, False)
    assert (v["pets"], v["contact_type"], v["commission"], v["washer"], v["fridge"]) == (
        False,
        "агент",
        "0",
        False,
        True,
    )
    c = {"max_price": 46000, "budget": "Всё включено"}
    assert evaluate(v, c, registry())[0]
    assert evaluate({**v, "utilities_cost": None}, c, registry()) == (
        None,
        ["+КУ неизвестно"],
    )
    assert normalize("Сдам квартиру на год, 45к + КУ 5к").rooms.value is None
    assert normalize("Сдам 1к на год, 55к, не посуточно").base_price.value == 55000


def test_price_warning_stopwords_pagination(env):
    store, r = env
    for i in range(1, 7):
        add(store, i, LONG + f" {i + 20} м²")
    add(store, 7, LONG.replace("45000", "20000"))
    add(store, 8, LONG + " Доля")
    criteria = {"sort": SORTS[1], "fee": [FEE[0]]}
    rows, more, counts, cursor = r.search(100, criteria, registry(), "unknown")
    assert rows[0].cheap and counts["unknown"] == 7 and more
    assert len(r.search(100, criteria, registry(), "unknown", cursor)[0]) == 2
    with store.engine.connect() as conn:
        assert conn.scalar(sa.select(reasons.c.reason).filter_by(listing_id=8)) == "Стоп-слово"
    criteria = {"sort": SORTS[2]}
    rows, _, _, cursor = r.search(100, criteria, registry())
    assert [c.id for c in rows] == [6, 5, 4, 3, 2]
    assert [c.id for c in r.search(100, criteria, registry(), cursor=cursor)[0]] == [1, 7]


def test_favorites_hide_and_removal(env):
    store, r = env
    key = add(store, 1, LONG + " @agent_test")
    add(store, 2, LONG + " @Agent_test")
    for uid in (100, 101):
        r.reserve(uid, key)
        r.delivery(uid, key, "sent")
        card = r.personal_card(uid, key, "long")
        r.change(uid, card, favorite=True, note=f"={uid}", status=uid - 99)
    assert r.favorites(100, 1)[0].personal["note"] == "=100"
    assert not r.favorites(101, 1)
    assert "'=101" in csv_file(r.favorites(101)).decode("utf-8")
    r.hide(100, card, "contact")
    assert not list(r.cards(100)) and len(list(r.cards(101))) == 1
    add(store, 1, "", "delete")
    assert r.favorites(101)[0].removed
    r.hide(101, card, "channel")
    assert not list(r.cards(101))
    assert not r.favorites(101)


def test_push_modes_rate_restart(env, monkeypatch):
    store, r = env
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    r.save(100, {"rooms": ["1"]})
    with store.engine.begin() as conn:
        conn.execute(
            daily.insert().values(
                user_id=101,
                updated_at=datetime.now(UTC),
                notify_since=datetime.now(UTC),
                criteria_json={"guests": 3},
            )
        )
    bot = Mock(send_message=AsyncMock())
    add(store, 1, LONG + " @hidden_contact")
    r.hide(100, next(r.cards(100)), "contact")
    add(store, 2, DAY)
    add(store, 3, DAY + SPAN)
    add(store, 4, LONG)
    add(store, 5, LONG)
    add(store, 6, LONG + " @hidden_contact")

    async def drain():
        for _ in range(12):
            if not await distribute(bot, r):
                return
        pytest.fail("курсор рассылки не продвигается")

    asyncio.run(drain())
    assert bot.send_message.await_count == 1
    with store.engine.begin() as conn:
        conn.execute(pushes.update().values(window=datetime.now(UTC) - timedelta(days=1)))
    r = Repository(store.engine, ["testflats"], r.settings)
    asyncio.run(drain())
    asyncio.run(drain())
    assert bot.send_message.await_count == 2
    assert "₽/мес" in bot.send_message.await_args_list[0].args[1]
    assert "Ещё 1" in bot.send_message.await_args.args[1]


def test_actual_dispatcher(env):
    store, r = env
    key = add(store, 1, LONG + " @example_name")

    async def flow():
        chat = Conversation(r)
        await chat.update(text="/start")
        assert all(
            "Посуточно" not in b.text for row in chat.api.markup.inline_keyboard for b in row
        )
        assert not any("/mode" in t for t in chat.texts())
        await chat.update(text="50к")
        await chat.click("1")
        await chat.click("Готово")
        await chat.click("Искать")
        card = next(
            x for x in chat.api.calls if isinstance(x, SendMessage) and "Открыть пост" in x.text
        )
        buttons = {
            b.text: b.callback_data for row in card.reply_markup.inline_keyboard for b in row
        }
        for _ in range(2):
            await chat.update(callback=buttons["⭐ В избранное"])
        assert len(r.favorites(100)) == 1 and not r.favorites(101)
        await chat.update(callback=buttons["Заметка"])
        await chat.update(text="<моя заметка>")
        await chat.update(callback=buttons["Статус"])
        await chat.click("Звонил")
        assert r.favorites(100, 1)[0].personal["note"] == "<моя заметка>"
        await chat.update(text="/favorites")
        await chat.click("Звонил")
        await chat.update(text="/export")
        await chat.update(text="/export")
        assert sum(isinstance(c, SendDocument) for c in chat.api.calls) == 1
        await chat.update(text="/settings")
        await chat.click("Метро / район")
        for partial, full in [("лесн", "Лесная"), ("приморск", "Приморский район")]:
            await chat.update(text=partial)
            await chat.click(full)
        await chat.click("Готово")
        await chat.click("Искать")
        assert set(r.criteria(100)["location"]) == {"Лесная", "Приморский район"}
        await chat.update(uid=101, text="/channels")
        assert "только администратору" in chat.texts()[-1]
        await chat.update(text="/channels")
        await chat.click("Добавить канал")
        await chat.update(text="https://t.me/long_test")
        assert all(
            "Посуточно" not in b.text for row in chat.api.markup.inline_keyboard for b in row
        )
        await chat.click("Длительно")
        assert r.catalog()["long_test"][0].segment == "long"
        await chat.click("Стоп-слова")
        await chat.update(text="офис, склад")
        assert r.words() == ["офис", "склад"]
        await chat.update(callback=buttons["Скрыть"])
        await chat.click("Это объявление")
        assert not r.personal_card(100, key, "long")

    asyncio.run(flow())


def test_source_state_photos_and_card(env):
    store, r = env
    post = Post(FEED.id, 3, "post", datetime.now(UTC), text=LONG + " @rent_manager ЖК «Тест»")
    refs = ["one", "two", "three"]
    observe(store.engine, post, False, refs)
    add(store, 3, post.text)
    card = next(r.cards(100))
    assert not card.stale
    folder = directory(r.settings)
    key = key_for(FEED.id, 3, refs)
    for i in range(3):
        put(folder, key, i, b"\xff\xd8test", r.settings)
    bot = Mock(send_message=AsyncMock(), send_media_group=AsyncMock())
    asyncio.run(send_card(bot, 100, card, r.settings))
    assert len(bot.send_media_group.await_args.args[1]) == 3
    assert bot.send_message.await_count == 1
    buttons = [b for row in controls(card).inline_keyboard for b in row]
    assert all(len((b.callback_data or "").encode()) <= 64 for b in buttons)
    assert any("yandex.ru/maps" in (b.url or "") for b in buttons)
    set_feed(store.engine, "testflats", "mixed", False)
    assert not list(r.cards(100)) and not enabled_specs(store.engine, r.sources)
    set_feed(store.engine, "testflats", "long", True)
    assert len(list(r.cards(100))) == 1


def test_web_stale_and_edit_taken_down(env):
    from apartment_radar.storage.models import observations

    store, r = env
    key = add(store, 4, LONG)
    post = Post(FEED.id, 4, "post", datetime.now(UTC), text=LONG)
    observe(store.engine, post, False, [])
    with store.engine.begin() as conn:
        conn.execute(observations.update().values(seen=datetime.now(UTC) - timedelta(days=4)))
    assert next(r.cards(100)).stale
    observe(store.engine, post, True, [])
    card = next(r.cards(100))
    assert not card.stale
    r.reserve(100, key)
    r.delivery(100, key, "sent")
    r.change(100, card, favorite=True)
    add(store, 4, "Сдано!", "edit")
    assert not list(r.cards(101))
    assert "Снято" in render(r.favorites(100)[0])


def test_contact_map_limits_and_duplicate_click(env):
    store, r = env
    add(store, 1, LONG + " ул. Мира, 10. +7 (999) 000-00-01")
    card = next(r.cards(100))
    buttons = {b.text: b for row in controls(card).inline_keyboard for b in row}
    assert buttons["Позвонить · копировать №"].copy_text.text == "+79990000001"
    assert buttons["На карте"].url.startswith("https://yandex.ru/maps/?text=")
    card.text = "<>&" * 500
    card.personal["note"] = ">" * 240
    card.gaps = ["&" * 500]
    assert len(render(card).encode("utf-16-le")) <= 2 * 4096

    async def wizard():
        chat = Conversation(r)
        await chat.update(text="/start")
        await chat.update(text="50000")
        await chat.click("1")
        data = chat.api.calls[-2]
        assert data.callback_query_id
        button = next(b for row in chat.api.markup.inline_keyboard for b in row if b.text == "2")
        for _ in range(2):
            await chat.update(callback=button.callback_data)
        await chat.click("Готово")
        await chat.click("Искать")
        assert r.criteria(100)["rooms"] == ["1", "2"]

    asyncio.run(wizard())


def test_ambiguous_prices_and_minimum():
    assert normalize("Сдам 1к посуточно").base_price.value is None
    assert (
        normalize("Сдам квартиру на год или посуточно, 55000 в месяц, 3000 за ночь").segment.value
        == "daily"
    )
    assert normalize("Сдам квартиру на год, без детей и животных").pets.value is False
    assert normalize("Сдам квартиру на год, можно с детьми и животными").children.value is True
    assert normalize("Сдам квартиру на год, метро Лесная, 5/9").last_floor.value is False


def test_inactive_daily_profile_and_buttons(env):
    store, r = env
    key = add(store, 1, LONG)
    r.save(100, {"max_price": 47000}, False)
    r.reserve(100, key)
    r.delivery(100, key, "sent")
    with store.engine.begin() as conn:
        conn.execute(user_criteria.update().filter_by(user_id=100).values(mode="daily"))
        conn.execute(
            daily.insert().values(
                user_id=100,
                updated_at=datetime.now(UTC),
                notify_since=datetime.now(UTC),
                criteria_json={"max_daily": 3500},
            )
        )
    add(store, 2, LONG)
    assert r.profile(100) == ({"max_price": 47000}, False)
    assert not r.subscribers()
    chat = Conversation(r)
    asyncio.run(chat.update(callback=f"c:1:{key}:fav:1"))
    with store.engine.connect() as conn:
        assert not conn.scalar(sa.select(sa.func.count()).select_from(personal))
        assert conn.scalar(sa.select(daily.c.criteria_json)) == {"max_daily": 3500}


def test_legacy_daily_posts_ignored(env):
    store, r = env
    for i, segment in enumerate(["daily", "unknown"], 1):
        key = store.append(FEED, Post(FEED.id, i, "post", datetime.now(UTC), text=DAY))
        store.project(
            key, "rules-4", {"segment": {"value": segment}, "daily_price": {"value": 3500}}
        )
    assert not list(r.cards(100))
    set_feed(store.engine, "oldtest", "daily", True)
    assert "oldtest" not in r.catalog()
    assert [s.ref for s in enabled_specs(store.engine, r.sources)] == ["testflats"]


def test_legacy_overflow_ignored(env):
    store, r = env
    r.save(100, {"max_price": 50000})
    key = add(store, 1, LONG)
    with store.engine.begin() as conn:
        conn.execute(
            pushes.insert().values(
                user_id=100,
                listing_id=key,
                mode="daily",
                window=datetime.now(UTC) - timedelta(days=1),
                state="extra",
            )
        )
    assert not list(r.summaries())
