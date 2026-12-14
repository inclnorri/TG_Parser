import json
import re
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from .models import Fact


class RentalConfig(BaseModel):
    min_term_months: int = Field(ge=1)
    city: str


@lru_cache
def config():
    return RentalConfig.model_validate(yaml.safe_load(Path("config/rent.yaml").read_text("utf-8")))


def fact(value, rule, confidence=0.95):
    return Fact(value=value, confidence=confidence, source=f"regex:{rule}")


DWELLING = r"(?:квартир\w*|студи[яиюей]\w*|однушк\w*|двушк\w*|трешк\w*|евро[- ]?(?:двушк\w*|трешк\w*|\d)|\b[1-9]\s*-?\s*к\b)"
ROOM = r"(?:комнат[ауы]\b|койко[- ]?мест\w*|дол[яю]\b|подселен\w*|место\s+в\s+комнате)"
LONG = r"\b(?:надолго|долгосро[кч]\w*|(?:долгий|длительный|долгосрочный)\s+срок|длительн\w+\s+(?:аренду|проживание)|на\s+год\b|от\s+(?:одного\s+)?года\b)"
OFFER = r"\b(?:сда[юеёия]\w*|сдам|сдается|сдадим|аренда|от\s+собственника)\b"


def eligible(text):
    if not re.search(DWELLING, text):
        return
    for wanted in re.finditer(r"\b(?:ищу|ищем|нужна|требуется)\b([^.!?\n]{0,80})", text):
        phrase = wanted[1]
        if re.search(DWELLING, phrase) and not re.search(
            r"жильц|нанимател|квартирант|арендатор", phrase
        ):
            return
    if re.search(
        r"\b(?:сниму|снимем|подселюсь|подселю|продам|продается|сдается\s+койка)\b|"
        r"\b(?:ищу|ищем|нужна|нужен)\s+(?:(?:себе|уютную|небольшую|срочно|светлую|однокомнатную|двухкомнатную)\s+){0,3}(?:сосед|комнат|квартир|студи|жиль[её]\b)",
        text,
    ):
        return
    if re.search(r"\b(?:сдам|сдаю|сдается)\s+(?:частный\s+|загородный\s+)?дом\b", text):
        return
    if re.search(
        rf"^\W*{ROOM}|(?:сдам|сдается|сдаю|сдаются|сдаем)\b[^.!?\n]{{0,65}}\b{ROOM}|"
        r"\b(?:одну\s+из\s+комнат|коттедж\w*|койко-место|комнат[ау]\s+в\s+(?:коммунальн|[1-9]-?к))",
        text,
    ):
        return
    return True


def classify(text, result):
    if not eligible(text):
        return
    term_text = re.sub(r"\bне\s+(?:сдается\s+)?посуточно\b", "", text)
    if re.search(
        r"\b(?:посуточ\w*|почасов\w*|краткосроч\w*|на\s+(?:сутки|выходные|праздники|неделю))\b|"
        rf"\bне\s+(?:на\s+)?(?:{LONG})",
        term_text,
    ):
        return
    if not re.search(OFFER, text) and not re.search(DWELLING + r"\s+(?:на\s+)?" + LONG, text):
        return
    term = re.search(LONG, text)
    duration = None
    for candidate in re.finditer(
        r"(?:\bна\s+(?:срок\s+)?(?:от\s+)?|\bсрок\s+от\s+|\bминимум\s+)(\d+)\s*(месяц\w*|мес\b|год\w*|лет\b)",
        text,
    ):
        prefix = text[max(0, candidate.start() - 35) : candidate.start()]
        if re.search(r"(?:разби\w+|разде\w+|частями|платеж\w*)[^.!?,\n]*$", prefix):
            continue
        duration = candidate
        months = int(candidate[1]) * (1 if candidate[2].startswith("мес") else 12)
        if months < config().min_term_months:
            return
    if term or duration:
        evidence = (term or duration)[0]
        result.rental_term = fact(evidence, "term")


@lru_cache
def stations():
    return json.loads(Path("config/metro_spb.json").read_text("utf-8"))


@lru_cache
def station_names():
    aliases = {name.casefold().replace("ё", "е"): name for name in stations()}
    aliases.update(
        {
            "дыбенко": "Улица Дыбенко",
            "ветеранов": "Проспект Ветеранов",
            "большевиков": "Проспект Большевиков",
        }
    )
    expr = "|".join(re.escape(s) for s in sorted(aliases, key=len, reverse=True))
    return aliases, re.compile(rf"(?<!\w)(?:{expr})(?!\w)", re.I)


def transport(original, result):
    aliases, pattern = station_names()
    # В объявлениях часто заменяют похожие кириллические буквы латинскими.
    text = original.lower().replace("ё", "е").translate(str.maketrans("aekmopctxy", "аекморстху"))
    marker = r"(?:\bметро|\bм\.)"
    time_span = r"(\d{1,3})(?:\s*[-–—]\s*(\d{1,3}))?\s*мин(?:ут(?:ах|ы|у|а)?|\.)?"
    minutes = time_span + r"\s*(?:пешком|ходьбы)"
    mentions = []
    for line in text.splitlines():
        for match in pattern.finditer(line):
            before, after = line[: match.start()], line[match.end() :]
            if not re.search(marker + r'[\s:«"—-]*$', before):
                continue
            name = aliases[match[0].casefold()]
            mentions.append(name)
            walk = re.match(r'^[»"\s(,:—-]*(?:около\s+|примерно\s+)?' + minutes, after)
            if not walk:
                walk = re.search(minutes + r"\s+(?:до|от)\s+" + marker + r'[\s«"]*$', before)
            if not walk:
                walk = re.match(r'^[»"\s(,:—-]*пешком\s+' + time_span, after)
            if not walk and re.search(r"пешком\s+(?:до|от)\s+" + marker + r'[\s«"]*$', before):
                walk = re.match(r'^[»"\s(,:—-]*' + time_span, after)
            if walk:
                low, high = int(walk[1]), int(walk[2] or walk[1])
                if 0 < low <= high <= 180:
                    result.metro = fact(name, "station_name")
                    result.walk_claimed = fact(high, "walk_claim")
                    if low != high:
                        result.walk_claimed_min = fact(low, "walk_claim")
                    return
    if not mentions:
        # Явное название сохраняется даже до добавления координат станции в справочник.
        unknown = re.search(
            r'(?i:\bметро|\bм\.)[ \t:]*[«"]([А-ЯЁа-яё][А-ЯЁа-яё -]{1,60})[»"]', original
        )
        if unknown:
            mentions.append(unknown[1].strip())
            nearby = re.match(r"^[ \t(,:—-]*" + minutes, text[unknown.end() :])
            if nearby and 0 < int(nearby[1]) <= int(nearby[2] or nearby[1]) <= 180:
                result.walk_claimed = fact(int(nearby[2] or nearby[1]), "walk_claim")
                if nearby[2]:
                    result.walk_claimed_min = fact(int(nearby[1]), "walk_claim")
    if mentions:
        result.metro = fact(mentions[0], "station_name")
        # Без названия в той же фразе минуты можно привязать только к единственной станции.
        if len(set(mentions)) == 1 and (
            walk := re.search(minutes + r"\s+(?:до|от)\s+метро\b(?!\s+[а-я])", text)
        ):
            low, high = int(walk[1]), int(walk[2] or walk[1])
            if 0 < low <= high <= 180:
                result.walk_claimed = fact(high, "walk_claim")
                if low != high:
                    result.walk_claimed_min = fact(low, "walk_claim")


def address(original):
    # Только дом на именованной улице. Номер квартиры и контакты не входят в запрос.
    house = r"\d+(?:/\d+)?(?:[ \t]*к(?:орпус)?\.?[ \t]*\d+[а-я]?|[ \t]*лит\.[ \t]*[а-я]|[а-я])?"
    word = r"[А-ЯЁа-яё][А-ЯЁа-яё-]+"
    street_pattern = rf"{word}(?:[ \t]+{word}){{0,2}}"
    match = re.search(
        rf"(?im)(?:адрес[: \t]+|по адресу[ \t]+|(?=\bул\.)|^(?:Мурино|Кудрово),[ \t]*)(?P<street>(?:ул\.[ \t]*)?{street_pattern})[, \t]+(?:д\.\s*)?(?P<house>{house})(?=\s|[,.;)]|$)",
        original,
    )
    if not match:
        match = re.search(
            rf"(?m)^(?P<street>[А-ЯЁ][а-яё-]+(?:ская|ский|ная|вая))[, \t]+(?P<house>{house})(?=\s|[,.;)]|$)",
            original,
        )
    if not match:
        return None
    street = match["street"].strip()
    if re.search(r"комнат|студи|этаж|минут|площад|залог|цен[аеы]|метро|плат|сдается", street, re.I):
        return None
    return f"{street}, {match['house'].strip()}"
