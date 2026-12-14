import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ..normalization.details import DISTRICTS
from ..normalization.rental import stations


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
    if values.get("budget") == "Всё включено":
        cost = values.get("utilities_cost")
        if cost is None:
            return None
        if price + cost > ceiling:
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
    searchable: bool = False


def describe_rooms(values):
    return " или ".join(values)


STEPS = (
    Step(
        "max_price",
        "Цена",
        "Сколько готовы платить в месяц? Напишите сумму, например 45 000 или 45к.",
        "number",
        parse_price,
        price_filter,
        lambda n: "до " + f"{n:,}".replace(",", " ") + " ₽",
    ),
    Step(
        "rooms",
        "Комнаты",
        "Сколько комнат вам нужно? Можно выбрать несколько вариантов.",
        "multi",
        parse_choices,
        rooms_filter,
        describe_rooms,
        lambda repo: ("студия", "1", "2", "3+"),
    ),
)


SORTS = ("Сначала новые", "Сначала дешёвые", "По площади")
EQUIPMENT = {
    "Мебель": "furnished",
    "Стиральная машина": "washer",
    "Холодильник": "fridge",
    "Посудомойка": "dishwasher",
    "Кондиционер": "ac",
}
FLOOR = ("Не первый", "Не последний", "Нужен лифт")
FEE = ("Без комиссии", "Только собственник")
DEPOSIT = ("Без залога", "Можно разбить")
FAMILY = ("С животными", "С детьми")
STOP_WORDS = ["койко-место", "подселение", "доля", "общежитие", "апартаменты"]


def money(text):
    if re.fullmatch(r"\d{1,3}", text) and int(text) > 0:
        return int(text)
    return parse_price(text)


def locations(v, chosen):
    groups = {"metro": [], "district": []}
    for item in chosen:
        groups["district" if item in DISTRICTS else "metro"].append(item)
    matches = [
        v.get(key) in options if v.get(key) else None for key, options in groups.items() if options
    ]
    return True if True in matches else None if None in matches else False


def checks(v):
    floor = v.get("floor")
    last = v.get("last_floor")
    if last is None and floor and v.get("floors"):
        last = floor == v["floors"]
    commission = v.get("commission")
    owner = v.get("contact_type")
    return {
        FLOOR[0]: floor != 1 if floor else None,
        FLOOR[1]: not last if last is not None else None,
        FLOOR[2]: v.get("lift"),
        FEE[0]: str(commission) == "0" if commission is not None else None,
        FEE[1]: True
        if owner in ("заявлен собственник", "собственник")
        else False
        if owner == "агент"
        else None,
        DEPOSIT[0]: v.get("deposit") == 0 if v.get("deposit") is not None else None,
        DEPOSIT[1]: True if v.get("deposit") == 0 else v.get("split"),
        FAMILY[0]: v.get("pets"),
        FAMILY[1]: v.get("children"),
        **{label: v.get(key) for label, key in EQUIPMENT.items()},
    }


def flags(v, chosen):
    fields = checks(v)
    results = [fields.get(item) for item in chosen]
    return False if False in results else None if None in results else True


def multi(name, label, options):
    return Step(
        name,
        label,
        label + "\nОтметьте, без чего квартира вам не подойдёт.",
        "multi",
        parse_choices,
        flags,
        ", ".join,
        lambda r: options,
    )


def select(name, label, options):
    return Step(name, label, label, "list", str, lambda v, c: True, str, lambda r: options)


def limit(key):
    def accept(v, n):
        if v.get(key) is None:
            return None
        return v[key] <= n

    return accept


COMMON = (
    Step(
        "location",
        "Метро / район",
        "Какие станции или районы вам подходят?\nНапишите часть названия, например «лесн», и отметьте нужные варианты. Чтобы вернуться к полному списку, отправьте *.",
        "multi",
        parse_choices,
        locations,
        ", ".join,
        lambda r: sorted([*stations(), *DISTRICTS]),
        True,
    ),
    multi("floor_rules", "Этаж и лифт", FLOOR),
    multi("fee", "Комиссия / собственник", FEE),
    Step(
        "max_deposit",
        "Залог",
        "Сколько готовы оставить в залог? Укажите сумму в рублях.",
        "number",
        money,
        limit("deposit"),
        lambda n: f"до {n:,} ₽".replace(",", " "),
    ),
    multi("deposit_rules", "Условия залога", DEPOSIT),
    multi("family", "Животные / дети", FAMILY),
    multi("equipment", "Мебель и техника", tuple(EQUIPMENT)),
    select("sort", "Сортировка", SORTS),
)
BUDGET = select("budget", "Бюджет", ("Только база", "Всё включено"))


def registry(steps=STEPS):
    return (*steps, BUDGET, *COMMON)


def blocked(text, words):
    text = text.casefold().replace("ё", "е")
    for word in words:
        pattern = re.escape(word.casefold().replace("ё", "е")).replace(r"\-", r"[-‑– ]")
        if re.search(r"(?<!\w)" + pattern + r"(?!\w)", text):
            return True
    return False


def evaluate(values, criteria, steps):
    v = {**values, "budget": criteria.get("budget")}
    gaps = []
    if v.get("base_price") is None:
        gaps.append("цена")
    if v.get("price_from"):
        gaps.append("точная цена")
    if room_group(v) is None:
        gaps.append("комнаты")
    if v.get("budget") == "Всё включено" and v.get("utilities_cost") is None:
        gaps.append("+КУ неизвестно")
    for step in steps:
        chosen = criteria.get(step.name)
        if chosen is None:
            continue
        result = step.matches(v, chosen)
        if result is False:
            if step.matches is flags:
                return next(x for x in chosen if checks(v).get(x) is False), []
            return step.label, []
        if result is None:
            if step.matches is flags:
                gaps.extend(x for x in chosen if checks(v).get(x) is None)
            elif step.name not in ("max_price", "rooms"):
                gaps.append(step.label)
    return None, list(dict.fromkeys(gaps))


def bucket(values, criteria, steps):
    reason, gaps = evaluate(values, criteria, steps)
    return None if reason else "unknown" if gaps else "matches"
