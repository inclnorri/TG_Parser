import json
from unittest.mock import Mock

import pytest
import sqlalchemy as sa

from apartment_radar.normalization.rules import VERSION, normalize
from apartment_radar.review import edit, effective, export, layout, match, read_cards, show
from apartment_radar.storage.models import excluded, listings
from apartment_radar.storage.repository import Store


@pytest.mark.parametrize(
    "text",
    [
        "Сдам комнату в 2к квартире на год",
        "Сниму квартиру на длительный срок",
        "Сдается студия посуточно",
        "Сдаётся квартира на 2 месяца",
        "Сдам квартиру. Залог разбивается на 6 месяцев",
        "Сдам квартиру. Цена 35 000 в месяц",
        "Сдается дом. Планировка как в квартире. На длительный срок",
        "Сдам коттедж на Новый год, 4 дня, 200.000 ₽",
        "Ищем соседку в студию на год",
        "Сдам квартиру, но не на долгий срок",
    ],
)
def test_exclude(text):
    assert normalize(text).rental_term.value is None


@pytest.mark.parametrize(
    "text",
    [
        "Сдаю квартиру на 6 месяцев",
        "Сдается студия на долгий срок",
        "Квартира от собственника на год",
        "Сдам 2к минимум 11 месяцев",
        "Сдаётся студия на длительный срок. Комната 16 м².",
        "Сдам квартиру. Залог можно разбить на 2 месяца. Договор на 11 месяцев",
    ],
)
def test_accept(text):
    assert normalize(text).rental_term.value


def test_transport():
    f = normalize("м.Лиговский проспект\n15 минут пешком до метро Обводный Канал")
    assert (f.metro.value, f.walk_claimed.value) == ("Обводный Канал", 15)
    f = normalize("До метро Девяткино 20–25 минут пeшкoм. На автобусе 5 минут")
    assert (f.walk_claimed_min.value, f.walk_claimed.value) == (20, 25)
    f = normalize("м. Ломоносовская. До остановки 4 минуты пешком")
    assert f.walk_claimed.value is None
    assert normalize("Метро Лесная — 5 минут на машине").walk_claimed.value is None
    assert (
        normalize("Стоимость 46.500₽ + КУ + залог 40.000₽ (на 2 месяца)").base_price.value == 46500
    )


def test_missing_minutes_are_explicit():
    fields = normalize(
        "Сдам студию на год. Адрес: Октябрьская набережная, 122к4. Метро Ломоносовская. До остановки 4 минуты пешком."
    )
    card = dict(raw_id=20, permalink="https://t.me/example/20", automatic=fields, changes={})
    assert fields.metro.value == "Ломоносовская"
    assert fields.walk_claimed.value is fields.walk_calculated.value is None
    assert "время пешком в объявлении не указано" in show(card)
    card["changes"] = {"walk_manual": 15}
    assert "15 мин пешком (вручную)" in show(card)
    assert effective(card).walk_claimed.value is None


def test_selection_and_manual_edits(tmp_path, monkeypatch):
    store = Store(tmp_path)
    path, out = tmp_path / "corpus.jsonl", tmp_path / "results.jsonl"
    record = dict(
        raw_id=1,
        posted_at="2026-12-01",
        permalink="https://t.me/example/1",
        text="Сдам студию на год, 37.000 ₽. Метро Беговая — 12 минут пешком",
    )
    rejected = {
        **record,
        "raw_id": 2,
        "text": "Сниму квартиру",
        "permalink": "https://t.me/example/2",
    }
    data = "\n".join(map(json.dumps, (record, rejected)))
    path.write_text(data, "utf-8")
    try:
        cards = read_cards(store, path)
        assert len(cards) == 1
        card = cards[0]
        assert match(effective(card), 35000, "студия") is False
        answers = iter(("35000", "1", "17"))
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        edit(store, card)
        (card,) = read_cards(store, path)
        fields = effective(card)
        assert match(fields, 35000, layout("1")) is True
        assert (fields.rooms.value, fields.walk_manual.value, fields.walk_claimed.value) == (
            1,
            17,
            12,
        )
        assert "вручную" in show(card)
        export([card], out)
        assert json.loads(out.read_text("utf-8"))["fields"]["format"]["source"] == "вручную"
        assert path.read_text("utf-8") == data
        answers = iter(("", "авто", ""))
        edit(store, card)
        assert effective(read_cards(store, path)[0]).format.value == "студия"
    finally:
        store.engine.dispose()


def test_collector_skips_processed_rejections(tmp_path):
    from datetime import UTC, datetime

    from apartment_radar.collector import Collector, replay
    from apartment_radar.sources.base import Feed, Post

    store = Store(tmp_path)
    try:
        feed = Feed(-1000000000123, None, "тест")
        c = Collector(Mock(), store, 7)
        c.register(feed)
        for i, t in enumerate(("Сдам квартиру на год, 35к", "Сдаю комнату в квартире на год")):
            c.receive(Post(feed.id, i + 1, "post", datetime.now(UTC), text=t))
        assert replay(store) == 0
        with store.engine.connect() as conn:
            assert conn.scalar(sa.select(sa.func.count()).select_from(listings)) == 1
            assert conn.scalar(sa.select(excluded.c.parser_version)) == VERSION
        assert len(read_cards(store)) == 1
    finally:
        store.engine.dispose()
