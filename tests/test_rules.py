import pytest

from apartment_radar.normalization.rules import normalize


@pytest.mark.parametrize(
    ("text", "price"),
    [
        ("1к, 45+ку", 45000),
        ("40 000 + счётчики", 40000),
        ("от 35", 35000),
        ("однушка 30к", 30000),
        ("30 т.р.", 30000),
        ("Цена 52 500 ₽/мес", 52500),
        ("залог 20к, комиссия 15к, аренда 40к", 40000),
        ("Студия, залог 30к", None),
        ("2 500 руб за сутки", None),
        ("Посуточно, студия, цена 3000 руб", None),
        ("3000 ₽/сутки; месяц: 55к", 55000),
        ("45/20/9 5/9", None),
        ("1к", None),
        ("цена уточняется", None),
        ("40к или 55к", None),
        ("40к + 5к КУ", 40000),
        ("+7 999 123 45 67", None),
        ("метро в 15 минутах", None),
    ],
)
def test_base_price(text, price):
    assert normalize(text).base_price.value == price


@pytest.mark.parametrize(
    ("text", "layout", "rooms", "bedrooms"),
    [
        ("🏠 евродвушка", "евро-2", None, 1),
        ("евро-3", "евро-3", None, 2),
        ("студия", "студия", None, None),
        ("однушка", "1к", 1, None),
        ("1к", "1к", 1, None),
        ("2-комнатная", "2к", 2, None),
        ("ищу квартиру", None, None, None),
    ],
)
def test_layout(text, layout, rooms, bedrooms):
    result = normalize(text)
    assert (result.format.value, result.rooms.value, result.bedrooms.value) == (
        layout,
        rooms,
        bedrooms,
    )


def test_partial_facts():
    result = normalize("45/20/9, этаж 5/9. м. Парк Победы, 8 минут пешком. От собственника. 45+ку")
    assert result.area.value == 45
    assert (result.floor.value, result.floors.value, result.last_floor.value) == (5, 9, False)
    assert result.metro.value == "Парк Победы"
    assert result.walk_claimed.value == 8
    assert result.walk_calculated.value is None
    assert result.contact_type.confidence < 0.6
    assert result.utilities.value == "КУ отдельно"
    for field in result.model_dump().values():
        assert field["source"] and 0 <= field["confidence"] <= 1


def test_unknown_stays_unknown():
    result = normalize("На Петроградке, последний этаж, район хороший")
    assert result.last_floor.value is True
    assert (
        result.floor.value
        is result.metro.value
        is result.pets.value
        is result.children.value
        is None
    )
    assert normalize("45/20/9").floor.value is None
    assert normalize("от 35").price_from.value is True
    assert normalize("нельзя с детьми").children.value is False
    assert normalize("не последний этаж").last_floor.value is False
