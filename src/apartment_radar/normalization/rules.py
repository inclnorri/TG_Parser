import re

from .details import RANGE, extract
from .models import Listing
from .rental import address, classify, eligible, fact, transport

VERSION = "rules-4"
NUMBER = r"(?:\d{1,3}(?:[ ]\d{3})+|\d{1,7})(?:[,.]\d{1,2})?"
UNIT = r"(?:тыс(?:яч[аи]?)?\.?|т\.?\s*р\.?|[кk](?![а-яa-z])|руб(?:лей|ля)?\.?|р\.(?!\w)|₽)"
MONEY = re.compile(rf"(?<![\w/+.-])(?P<amount>{NUMBER})\s*(?P<unit>{UNIT})?(?!\w|/(?!мес))")
ANCILLARY = r"(?:залог|депозит|комисси[яию]|кауци[яию]|задаток|коммуналка)"
DAILY = re.compile(r"посуточн|(?:[в/]\s*|за\s+)(?:сут|день)|₽\s*/\s*д")
PHONE = re.compile(r"(?<!\d)(?:\+7|8)[ ()-]*\d{3}[ ()-]*\d{3}[ -]*\d{2}[ -]*\d{2}(?!\d)")


def prices(text, result):
    text = PHONE.sub(" ", text)
    text = re.sub(r"(?<!\d)(\d{1,3})[.,](\d{3})(?!\d)", r"\1 \2", text)
    if re.search(r"\+\s*(?:ку\b|к/у\b|жку\b|коммунал)", text):
        result.utilities = fact("КУ отдельно", "utilities")
    elif re.search(r"\+\s*(?:по\s+)?счетчик", text):
        result.utilities = fact("счётчики отдельно", "meters")
    elif re.search(r"(?:ку|коммуналка)\s+включен", text):
        result.utilities = fact("КУ включены", "included")

    candidates = set()
    explicit = set()
    has_daily_rate = DAILY.search(text) is not None
    for part in re.split(r"[\n;!]|,\s+(?!\d{3}\b)", text):
        explicit_month = re.search(r"\bмесяц\b|/мес\b|помесячно|в\s+мес\b", part)
        if DAILY.search(part) or (has_daily_rate and not explicit_month):
            continue
        # Убираем суммы дополнительных платежей вместе с их собственными единицами.
        part = re.sub(rf"\b{ANCILLARY}\s*[:=—-]?\s*(?:от\s*)?{NUMBER}\s*(?:{UNIT}|%)?", " ", part)
        for match in MONEY.finditer(part):
            before, after = part[: match.start()].rstrip(), part[match.end() :].lstrip()
            if re.match(rf"{ANCILLARY}\b", after) or before.endswith("+"):
                continue
            unit = match["unit"] or ""
            number = float(match["amount"].replace(" ", "").replace(",", "."))
            if unit in {"к", "k"} and number < 10:
                continue
            lower = re.search(r"\bот$", before) is not None
            hint = re.search(
                r"(?:цена|стоимост[ьи]|аренда|месяц|плата|по оплате)\s*[:=—-]?$", before
            )
            extra = re.match(r"\+\s*(?:ку|к/у|жку|коммунал|счетчик)", after)
            monthly = re.match(r"(?:/|в\s+|за\s+)(?:мес|месяц)", after)
            if not (
                unit
                or lower
                or hint
                or extra
                or monthly
                or re.fullmatch(r"\d{1,3} \d{3}", match["amount"])
            ):
                continue
            if re.match(r"(?:мин|м²|м2|кв|этаж|лет|год|месяц|дней|метр|%)", after):
                continue
            if unit.startswith(("т", "к", "k")) or (not unit and number < 1000):
                number *= 1000
            if 1000 <= number <= 10_000_000 and number.is_integer():
                candidates.add((int(number), lower))
                if hint or monthly or extra:
                    explicit.add((int(number), lower))
    if explicit:
        candidates = explicit
    if len(candidates) == 1:
        amount, lower = candidates.pop()
        result.base_price = fact(amount, "rent")
        if lower:
            result.price_from = fact(True, "lower_bound")


def normalize(original: str, posted=None) -> Listing:
    result = Listing()
    text = original.lower().replace("ё", "е").replace("\u00a0", " ").replace("\u202f", " ")
    rent_text = re.sub(r"\bне\s+(?:сдается\s+)?посуточно\b", "", text)
    prices(
        re.sub(r"\b(?:ку|жку)\s*[:=—-]?\s*" + NUMBER + r"\s*(?:" + UNIT + r")?", "ку", rent_text),
        result,
    )
    euro = re.search(r"\bевро[\s-]*(двушк|трешк|двух|трех|[2-6])", text)
    layout_text = re.sub(r"(?:ку|комиссия|депозит|залог|цена|\+)\s*[:—-]?\s*\d+\s*к\b", " ", text)
    room = re.search(r"\b([1-9])\s*(?:-(?:х|хъ)?\s*)?(?:к\b|комн|комнат)", layout_text)
    if euro:
        token = euro[1]
        count = int(token) if token.isdigit() else (2 if token.startswith("дв") else 3)
        result.format = fact(f"евро-{count}", "euro")
        result.bedrooms = fact(count - 1, "euro")
    elif re.search(r"\bстуди[яиюей]", text):
        result.format = fact("студия", "studio")
    else:
        words = re.search(r"\b(однушк|двушк|трешк|однокомнат|двухкомнат|трехкомнат)", layout_text)
        if room or words:
            count = int(room[1]) if room else {"од": 1, "дв": 2, "тр": 3}[words[1][:2]]
            result.rooms = fact(count, "rooms")
            result.format = fact(f"{count}к", "rooms")

    triple = re.search(
        r"(?<![\d/])(\d{1,3}(?:[.,]\d+)?)\s*/\s*\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?(?![\d/])",
        text,
    )
    square = triple or re.search(r"\b(\d{1,3}(?:[.,]\d+)?)\s*(?:м²|м2\b|кв\.?\s*м)", text)
    if square and 5 <= (value := float(square[1].replace(",", "."))) <= 999:
        result.area = fact(value, "area")
    floor_text = text if not triple else text[: triple.start()] + " " + text[triple.end() :]
    floor_text = re.sub(RANGE, " ", floor_text)
    floor = re.search(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])", floor_text)
    if floor and 1 <= int(floor[1]) <= int(floor[2]):
        result.floor = fact(int(floor[1]), "floor")
        result.floors = fact(int(floor[2]), "floors")
        result.last_floor = fact(floor[1] == floor[2], "floor")
    elif re.search(r"\bпоследний\s+этаж\b", text):
        result.last_floor = fact(not bool(re.search(r"\bне\s+последний\s+этаж", text)), "last")
    classify(text, result)
    transport(original, result)
    if location := address(original):
        result.address_raw = fact(location, "street_house")
    if re.search(r"\b(?:я\s+собственник|от\s+собственника)\b", text):
        result.contact_type = fact("заявлен собственник", "owner_claim", 0.55)
    for name, noun in [("pets", "животными"), ("children", "детьми")]:
        allowed = re.search(rf"(можно|нельзя)\s+с\s+{noun}\b", text)
        if allowed:
            setattr(result, name, fact(allowed[1] == "можно", name))
    extract(original, text, result, eligible(text), posted)
    if result.segment.value != "long" and result.segment.value:
        result.rental_term = type(result.rental_term)()
    if result.segment.value == "daily":
        result.base_price = type(result.base_price)()
        result.price_from = type(result.price_from)()
    return result
