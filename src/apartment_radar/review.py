import hashlib
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import sqlalchemy as sa

from .errors import SetupError
from .normalization.models import Fact, Listing
from .normalization.rules import VERSION, normalize
from .storage.models import edits, raw


def latest(store):
    rank = sa.func.row_number().over(
        partition_by=(raw.c.channel_id, raw.c.msg_id),
        order_by=(
            sa.case((raw.c.kind == "delete", 1), else_=0).desc(),
            sa.func.coalesce(raw.c.edited_at, raw.c.posted_at).desc(),
            raw.c.id.desc(),
        ),
    )
    view = sa.select(
        raw.c.id.label("raw_id"),
        raw.c.permalink,
        raw.c.posted_at,
        raw.c.text,
        raw.c.kind,
        rank.label("rank"),
    ).subquery()
    with store.engine.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                sa.select(view)
                .where(view.c.rank == 1, view.c.kind != "delete")
                .order_by(view.c.posted_at.desc())
            ).mappings()
        ]


def read_cards(store, path=None):
    if path:
        records = [
            json.loads(line) for line in path.read_text("utf-8-sig").splitlines() if line.strip()
        ]
    else:
        records = latest(store)
    with store.engine.connect() as conn:
        overrides = dict(conn.execute(sa.select(edits.c.key, edits.c.value)).tuples().all())
    cards = []
    for row in records:
        text = row["text"]
        fields = normalize(text)
        if not fields.rental_term.value:
            continue
        key = hashlib.sha256((row["permalink"] + "\n" + text).encode()).hexdigest()
        card = {k: row[k] for k in ("raw_id", "permalink", "posted_at")}
        card.update(key=key, automatic=fields, changes=overrides.get(key, {}))
        cards.append(card)
    return cards


def effective(card):
    fields = card["automatic"].model_copy(deep=True)
    for name, value in card["changes"].items():
        setattr(fields, name, Fact(value=value, confidence=1, source="вручную"))
        if name == "base_price":
            fields.price_from = Fact(value=False, confidence=1, source="вручную")
        if name == "format":
            rooms = int(value[0]) if re.fullmatch(r"[1-9]к", value) else None
            bedrooms = int(value[-1]) - 1 if value.startswith("евро-") else None
            fields.rooms = Fact(value=rooms, confidence=1, source="вручную") if rooms else Fact()
            fields.bedrooms = (
                Fact(value=bedrooms, confidence=1, source="вручную") if bedrooms else Fact()
            )
    return fields


def export(cards, output):
    output.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile("w", dir=output.parent, delete=False, encoding="utf-8") as file:
        tmp = Path(file.name)
        try:
            for card in cards:
                row = {k: card[k] for k in ("raw_id", "permalink", "posted_at")}
                row.update(parser_version=VERSION, fields=effective(card).model_dump(mode="json"))
                file.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(output)
    finally:
        tmp.unlink(missing_ok=True)


def amount(value):
    clean = value.replace(" ", "").replace("\u00a0", "")
    if not re.fullmatch(r"[0-9]{1,8}", clean) or int(clean) <= 0:
        raise ValueError("Введите положительное целое число в рублях")
    return int(clean)


def layout(value):
    clean = value.strip().lower()
    if clean == "студия" or re.fullmatch(r"евро-[2-9]", clean):
        return clean
    if re.fullmatch(r"[1-9]к?", clean):
        return clean[0] + "к"
    raise ValueError("Введите число от 1 до 9, «студия» или «евро-2»…«евро-9»")


def minutes(value):
    if not re.fullmatch(r"\d{1,3}", value) or not 1 <= int(value) <= 999:
        raise ValueError("Введите время от 1 до 999 минут")
    return int(value)


def ask(label, parse, editing=False):
    while True:
        value = input(label).strip()
        if not value or (editing and value.casefold() == "авто"):
            return None if not value else "авто"
        try:
            return parse(value)
        except ValueError as exc:
            print(exc)


def show(card):
    f = effective(card)
    price = (
        f"{f.base_price.value:,}".replace(",", " ") + " ₽"
        if f.base_price.value
        else "цена не указана"
    )
    if f.price_from.value:
        price = "от " + price
    if f.base_price.source == "вручную":
        price += " (вручную)"
    format_label = f.format.value or "формат не указан"
    if f.format.source == "вручную":
        format_label += " (вручную)"
    metro = f.metro.value or "станция не указана"
    walk = []
    if f.walk_claimed.value:
        low = f.walk_claimed_min.value
        duration = f"{low}–{f.walk_claimed.value}" if low else str(f.walk_claimed.value)
        walk.append(f"{duration} мин пешком по объявлению")
    if f.walk_manual.value:
        walk.append(f"{f.walk_manual.value} мин пешком (вручную)")
    if f.metro.value and not f.walk_claimed.value:
        walk.append("время пешком в объявлении не указано")
    return (
        f"[{card['raw_id']}] {price} · {format_label} · {metro}"
        + (" · " + " · ".join(walk) if walk else "")
        + "\n    "
        + card["permalink"]
    )


def match(fields: Listing, price, kind):
    unknown = False
    if price is not None:
        if fields.base_price.value is None:
            unknown = True
        elif fields.base_price.value > price:
            return False
        elif fields.price_from.value:
            unknown = True
    if kind:
        if not fields.format.value:
            unknown = True
        elif fields.format.value != kind:
            return False
    return None if unknown else True


def display(cards, price, kind):
    matches, pending = [], []
    for card in cards:
        decision = match(effective(card), price, kind)
        if decision is True:
            matches.append(card)
        elif decision is None:
            pending.append(card)
    print(f"\nНайдено квартир: {len(matches)}")
    for card in matches:
        print(show(card))
    if pending:
        print(f"\nТребуют уточнения цены или формата: {len(pending)}")
        for card in pending:
            print(show(card))


def edit(store, card):
    print(show(card))
    print("Enter оставляет значение, «авто» снимает вашу правку.")
    updates = {}
    for key, label, parse in (
        ("base_price", "Цена аренды без КУ, ₽: ", amount),
        ("format", "Комнаты или студия: ", layout),
        ("walk_manual", "Пешком до указанного метро, минут: ", minutes),
    ):
        if key == "walk_manual" and not card["automatic"].metro.value:
            continue
        value = ask(label, parse, editing=True)
        if value is not None:
            updates[key] = value
    if not updates:
        return
    key = card["key"]
    with store.engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = conn.scalar(sa.select(edits.c.value).where(edits.c.key == key).with_for_update())
        changes = dict(row or {})
        for name, value in updates.items():
            if value == "авто":
                changes.pop(name, None)
            else:
                changes[name] = value
        if row is None:
            conn.execute(edits.insert().values(key=key, value=changes))
        else:
            conn.execute(edits.update().where(edits.c.key == key).values(value=changes))
    card["changes"] = changes
    print("Сохранено.")


def review(store, path, output, interactive):
    if interactive and not path:
        with store.engine.connect() as conn:
            has_history = conn.scalar(sa.select(raw.c.id).limit(1)) is not None
        if not has_history:
            directory = Path(store.engine.url.database).parent
            samples = sorted(directory.glob("public-run-*/corpus.jsonl"), reverse=True)
            if samples:
                path = samples[0]
                output = output or path.with_name("results.jsonl")
    if interactive:
        print(f"Источник: {path or 'собранные сообщения SQLite'}")
    if path and output and output.resolve() == path.resolve():
        raise SetupError("Выберите отдельный файл для результатов")
    cards = read_cards(store, path)
    if output:
        export(cards, output)
    if not interactive:
        print(f"Квартир в выдаче: {len(cards)}")
        return
    print(f"ApartmentRadar · долгосрочная аренда · {len(cards)} публикаций")
    price = ask("Максимальная базовая цена в рублях (Enter — любая): ", amount)
    kind = ask("Количество комнат или «студия» (Enter — любой формат): ", layout)
    while True:
        display(cards, price, kind)
        cmd = input("\n1 — изменить поиск, 2 — исправить карточку, Enter — выход: ").strip()
        if not cmd:
            return
        if cmd == "1":
            price = ask("Максимальная базовая цена, ₽ (Enter — любая): ", amount)
            kind = ask("Комнаты или «студия» (Enter — любой формат): ", layout)
        elif cmd == "2":
            raw_id = input("Номер карточки в квадратных скобках: ").strip()
            card = next((c for c in cards if str(c["raw_id"]) == raw_id), None)
            if card:
                edit(store, card)
                if output:
                    export(cards, output)
            else:
                print("Карточка не найдена.")
