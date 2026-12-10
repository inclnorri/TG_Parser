import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


def parse_price(answer):
    match = re.fullmatch(
        r"(\d+|\d{1,3}(?:[ \u00a0\u202f]\d{3})+)\s*(к|т\.?\s*р\.?)?", answer.strip().lower()
    )
    if match and len(match[1]) <= 12:
        value = int("".join(match[1].split())) * (1000 if match[2] else 1)
        if 1000 <= value <= 10_000_000:
            return value
    raise ValueError("Введите от 1 000 до 10 000 000 ₽, например 45 000 или 45к.")


def room_group(values):
    layout = values.get("format")
    if layout == "студия":
        return layout
    count = values.get("rooms")
    if count is None and (m := re.fullmatch(r"(?:евро-([1-9])|([1-9])к)", str(layout))):
        count = int(m[1] or m[2])
    if not isinstance(count, int) or count <= 0:
        return None
    return "3+" if count >= 3 else str(count)


def price_filter(values, ceiling):
    price = values.get("base_price")
    if price is None:
        return None
    if price > ceiling:
        return False
    return None if values.get("price_from") else True


def rooms_filter(values, selected):
    group = room_group(values)
    return group in selected if group else None


def parse_choices(values):
    return list(dict.fromkeys(values)) or None


@dataclass(frozen=True)
class Step:
    name: str
    label: str
    prompt: str
    kind: Literal["number", "multi", "list"]
    parse: Callable
    matches: Callable
    describe: Callable
    choices: Callable = lambda repo: ()


def describe_rooms(values):
    return ", ".join("студия" if v == "студия" else f"{v} комн." for v in values)


STEPS = (
    Step(
        "max_price",
        "Цена",
        "Максимальная цена в месяц без КУ?",
        "number",
        parse_price,
        price_filter,
        lambda n: "до " + f"{n:,}".replace(",", " ") + " ₽",
    ),
    Step(
        "rooms",
        "Комнаты",
        "Какие варианты рассматриваете?",
        "multi",
        parse_choices,
        rooms_filter,
        describe_rooms,
        lambda repo: ("студия", "1", "2", "3+"),
    ),
)


def bucket(values, criteria, steps):
    unknown = values.get("base_price") is None or room_group(values) is None
    for step in steps:
        if criteria.get(step.name) is None:
            continue
        result = step.matches(values, criteria[step.name])
        if result is False:
            return None
        unknown |= result is None
    return "unknown" if unknown else "matches"
