"""Дополнительные признаки. Отсутствие маркера не означает запрет."""

import re

from .rental import fact

DISTRICTS = tuple(
    x + " район"
    for x in (
        "Адмиралтейский",
        "Василеостровский",
        "Выборгский",
        "Калининский",
        "Кировский",
        "Колпинский",
        "Красногвардейский",
        "Красносельский",
        "Кронштадтский",
        "Курортный",
        "Московский",
        "Невский",
        "Петроградский",
        "Петродворцовый",
        "Приморский",
        "Пушкинский",
        "Фрунзенский",
        "Центральный",
    )
)
DAY = r"(?:сут(?:ки|ок|кам|ках|ку|\.|\b)|ноч(?:ь|и|ей)|день\b)"
RATE = rf"(?:[/\\]|за\b|в\b)\s*{DAY}"
CASH = r"(\d{1,3}(?:[ ]\d{3})+|\d{1,7})(?:[,.](\d{1,2})(?!\d))?\s*(тыс\.?|т\.?р\.?|[кk]\b|руб\w*|₽|р\b)?"
DATE = r"(\d{1,2}[./]\d{1,2}(?:[./](?:20)?\d\d)?)"
RANGE = rf"(?:с\s+)?{DATE}\s*(?:по|до|[-–—])\s*{DATE}"
REMOVED = r"\b(?:уже\s+сдан[ао]?|снято\s+с\s+(?:аренды|публикации)|квартира\s+сдана|неактуально|объявление\s+закрыто)\b|(?:^|\n)\W*(?:сдан[ао]?|снято)(?:\W|$)"


def daily_offer(text):
    clean = re.sub(r"\bне\s+(?:сдается\s+)?посуточно\b", "", text.casefold().replace("ё", "е"))
    return bool(
        re.search(
            rf"посуточ\w*|\bсутки\b|\bсуточн\w+\s+(?:аренд|тариф)|₽\s*/\s*д\b|{RATE}|\b(?:от|на|минимум)\s+\d+\s*{DAY}",
            clean,
        )
    )


def cash(match):
    number = int(match[1].replace(" ", ""))
    unit = match[3] or ""
    if unit.startswith(("к", "k", "т")):
        return number * 1000 + int((match[2] or "").ljust(3, "0"))
    if not match[2]:
        return number
    return None


def extract(original, text, f, eligible):
    def set_value(key, value):
        if value is not None:
            setattr(f, key, fact(value, key))

    def number(field, pattern):
        m = re.search(pattern, text)
        if m and int(m[1]) > 0:
            set_value(field, int(m[1]))

    def yes_no(field, positive, negative):
        if re.search(negative, text):
            set_value(field, False)
        elif re.search(positive, text):
            set_value(field, True)

    if not eligible:
        return
    clean = re.sub(r"\bне\s+(?:сдается\s+)?посуточно\b", "", text)
    if daily_offer(text):
        set_value("segment", "daily")
        return
    monthly = bool(
        f.rental_term.value
        or re.search(r"(?:/\s*|в\s+|за\s+)мес(?:яц)?\b|помесячно|\bмесяц\s*[:—-]\s*\d", clean)
    )
    if (
        re.search(r"\b(?:на|от)\s+[1-5]\s*мес|\bне\s+(?:на\s+)?долг", clean)
        and not f.rental_term.value
    ):
        monthly = False
    mode = "long" if monthly else "unknown"
    set_value("segment", mode)
    if re.search(REMOVED, text):
        set_value("removed", True)
    if not f.floor.value:
        number("floor", r"(?:\b(\d{1,2})(?:-?(?:й|м|ом))?\s*этаж\b)")
        if not f.floor.value:
            number("floor", r"\bэтаж\s*[:—-]?\s*(\d{1,2})\b")
    if re.search(r"\bпоследний\b", text) and f.last_floor.value is None:
        set_value("last_floor", not bool(re.search(r"\bне\s+последний\b", text)))
    for district in DISTRICTS:
        stem = district.split()[0][:-2].lower()
        if re.search(rf"\b{stem}(?:ий|ый|ом|ого)\s+(?:район|р-н)", text):
            set_value("district", district)
            break
    if not f.district.value and "петроградк" in text:
        set_value("district", "Петроградский район")
    if m := re.search(
        r'\b[Жж][Кк]\s*[«"]([^»"\n,]{2,60})[»"]|\b[Жж][Кк]\s+([А-ЯЁA-Z][\w-]{2,35})', original
    ):
        set_value("complex", m[1] or m[2])
    if not f.address_raw.value and (
        m := re.search(
            r"(?i)\b(?:ул(?:ица|\.)|проспект|пр-т|наб(?:ережная|\.)|пер(?:еулок|\.))\s+([а-яё-]+(?:\s+[а-яё-]+){0,2}),?\s+(?:д\.?\s*)?\d{1,4}(?:к\d+)?\b",
            original,
        )
    ):
        set_value("address_raw", m[0])
    if m := re.search(r"(?<!\d)(?:\+?7|8)[ ()-]*\d{3}[ ()-]*\d{3}[ -]*\d{2}[ -]*\d{2}(?!\d)", text):
        set_value("phone", "+7" + re.sub(r"\D", "", m[0])[-10:])
    if m := re.search(r"(?<![\w])(?:@|t\.me/)([a-z][a-z0-9_]{3,31})(?![\w/])", text):
        set_value("handle", m[1])
    if re.search(
        r"без (?:залога|депозита)|(?:залог|депозит)\s*(?:не нужен|нет|отсутствует|0\b)", text
    ):
        set_value("deposit", 0)
    elif m := re.search(r"(?:залог|депозит)[\s:—=-]*" + CASH + r"(?![\d]|\s*%)", text):
        if (value := cash(m)) and value >= 100:
            set_value("deposit", value)
    yes_no(
        "split",
        r"залог[^,.!\n]{0,20}(?:разби|раздел|частями)|можно разбить залог",
        r"залог[^,.\n]{0,12}не разби|залог сразу",
    )
    if re.search(r"без комисси|комисси[ия]\s*(?:нет|отсутствует|[:—-]?\s*0\b)", text):
        set_value("commission", "0")
    elif m := re.search(r"комисси[яию][\s:—=-]*(\d[\d ]{0,8})\s*(%|₽|руб\w*|к\b)?", text):
        set_value("commission", m[1].strip() + (m[2] or ""))
    elif re.search(r"есть комиссия|с комиссией", text):
        set_value("commission", "есть")
    if re.search(
        r"\b(?:я |от )?(?:агент|ри[еэ]лтор)(?:а)?\b(?!\s+не)|агентство недвижимости|не собственник",
        re.sub(r"\b(?:без|не)\s+(?:агент\w*|ри[еэ]лтор\w*)", "", text),
    ):
        set_value("contact_type", "агент")
    elif re.search(r"\bсобственник\b", text) and not f.contact_type.value:
        f.contact_type = fact("заявлен собственник", "owner_claim", 0.55)
    if re.search(r"(?:все включено|ку включены|включая ку)", text):
        set_value("utilities_cost", 0)
        set_value("utilities", "КУ включены")
    elif m := re.search(r"(?:\bку\b|жку|коммунал\w*)[\s:—=-]*" + CASH, text) or re.search(
        r"\+\s*" + CASH + r"\s*(?:ку|жку|коммунал)", text
    ):
        if (value := cash(m)) and value >= 100:
            set_value("utilities_cost", value)
            set_value("utilities", f"КУ {value} ₽")
    for key, noun in {
        "lift": "лифт",
        "furnished": "мебел|меблирован",
        "washer": "стирал|стиральн|стир\\. маш",
        "fridge": "холодильник",
        "dishwasher": "посудомо",
        "ac": "кондиционер",
    }.items():
        pattern = rf"\b(?:{noun})\w*(?: машин\w*)?"
        yes_no(
            key,
            pattern,
            rf"(?:нет|без|отсутствует|не)\s+{pattern}|{pattern}\s*(?:[:—-]\s*)?(?:нет|отсутствует)",
        )
    for key, noun in (
        ("pets", r"животн\w*|питомц\w*"),
        ("children", r"детьми|детей|дети|ребенком"),
    ):
        yes_no(
            key,
            rf"(?:можно|разрешено|допускается) с (?:{noun})|(?:{noun})\s*[:—-]?\s*(?:можно|разрешены|да\b)",
            rf"(?:без |нельзя с |не допускаются |не разрешено с |против )(?:{noun})|(?:{noun})\s*[:—-]?\s*(?:нельзя|запрещены|не допускаются|нет\b|запрещено)",
        )

    together = r"(?:детьми (?:и|или) животными|животными (?:и|или) детьми)"
    if re.search(r"(?:нельзя с |без )(?:детей и животных|животных и детей|" + together + ")", text):
        set_value("pets", False)
        set_value("children", False)
    elif re.search("можно с " + together, text):
        for key in ("pets", "children"):
            if getattr(f, key).value is None:
                set_value(key, True)
