"""Кнопки карточек, избранное и управление каналами."""

import csv
import io
import re
from datetime import timedelta
from html import escape

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup

from ..storage.catalog import configure, set_feed
from .cards import STATUSES, action, controls, render, send_card
from .criteria import STOP_WORDS, registry

SEGMENTS = {"long": "Длительно", "mixed": "Смешанный"}


def csv_file(rows):
    buf = io.StringIO(newline="")
    out = csv.writer(buf, delimiter=";")
    out.writerow(
        ["Пост", "Дата (МСК)", "Режим", "Цена, ₽", "Комнаты", "Статус", "Заметка", "Доступность"]
    )

    def safe(value):
        s = str(value or "")
        return (
            "'" + s
            if s.lstrip().startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n"))
            else s
        )

    for card in rows:
        out.writerow(
            [
                card.url,
                (card.posted + timedelta(hours=3)).strftime("%d.%m.%Y %H:%M"),
                SEGMENTS.get(card.values.get("segment"), "Неопознанное"),
                card.values.get("base_price"),
                safe(card.values.get("format")),
                STATUSES[card.personal["status"]],
                safe(card.personal["note"]),
                "Снято" if card.removed else "Давно не подтверждено" if card.stale else "",
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


async def export(repo, message, uid):
    rows = repo.favorites(uid)
    if not rows:
        return await message.answer("Избранное пока пусто.")
    if not repo.allow_export(uid):
        return await message.answer(
            f"Файл можно скачать раз в {repo.settings.export_seconds} сек. Попробуйте чуть позже."
        )
    await message.answer_document(BufferedInputFile(csv_file(rows), filename="favorites.csv"))


async def redraw(repo, message, uid, card, message_id):
    repo.decide(uid, card, repo.criteria(uid) or {}, registry(), repo.words())
    repo.mark_prices([card])
    try:
        await message.bot.edit_message_text(
            render(card), chat_id=uid, message_id=message_id, reply_markup=controls(card)
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            await message.answer("Изменения сохранились, но карточка в чате осталась прежней.")


async def handle_card(repo, message, uid, data, state):
    match = re.fullmatch(r"c:0:(\d{1,18}):([a-z]+):([0-9])", data)
    if not match:
        return
    mode = "long"
    card = repo.personal_card(uid, int(match[1]), mode)
    if not card:
        return
    cmd, index = match[2], int(match[3])
    if cmd == "status":
        rows = [[action(card, title, "set", i)] for i, title in enumerate(STATUSES)]
        rows.append([action(card, "Назад", "back")])
        return await message.edit_reply_markup(
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )
    if cmd == "back":
        return await message.edit_reply_markup(reply_markup=controls(card))
    if cmd == "hide":
        rows = [
            [action(card, title, "ban", i)]
            for i, title in enumerate(("Это объявление", "Этот контакт", "Весь канал"))
            if i != 1 or card.values.get("phone") or card.values.get("handle")
        ]
        return await message.answer(
            "Что скрыть? Отменить это действие нельзя.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
    if cmd == "ban" and index < 3:
        repo.hide(uid, card, ("post", "contact", "channel")[index])
        return await message.answer(
            (
                "Больше не покажу это объявление.",
                "Больше не покажу объявления с этим контактом.",
                "Больше не покажу объявления из этого канала.",
            )[index]
        )
    if cmd == "note":
        old = await state.get_data()
        await state.set_data(
            dict(
                scene="note",
                listing=card.id,
                mode=mode,
                original=message.message_id,
                previous=old.get("previous", old),
            )
        )
        previous = escape(card.personal.get("note", ""))
        return await message.answer(
            (f"Сейчас в заметке\n{previous}\n\n" if previous else "")
            + "Напишите заметку до 240 символов. Чтобы удалить её, отправьте знак «-»."
        )
    if cmd == "fav" and index < 2:
        repo.change(uid, card, favorite=bool(index))
    elif cmd == "set" and index < len(STATUSES):
        repo.change(uid, card, status=index)
    else:
        return
    updated = repo.personal_card(uid, card.id, mode)
    if not updated:
        return
    await redraw(repo, message, uid, updated, message.message_id)


async def note(repo, message, uid, data, text, state):
    if not text or len(text) > 240:
        return await message.answer("В заметке должно быть от 1 до 240 символов.")
    card = repo.personal_card(uid, data["listing"], data["mode"])
    await state.set_data(data["previous"])
    if card:
        repo.change(uid, card, note="" if text == "-" else text)
        updated = repo.personal_card(uid, card.id, card.mode)
        if updated:
            await redraw(repo, message, uid, updated, data["original"])
        await message.answer("Заметка удалена." if text == "-" else "Заметка сохранена.")


async def favorites(repo, message, uid, state, screen, keyboard, status=None, offset=0):
    all_cards = repo.favorites(uid)
    cards = [c for c in all_cards if status is None or c.personal["status"] == status]
    batch = cards[offset : offset + 5]
    repo.mark_prices(batch)
    for card in batch:
        await send_card(message.bot, uid, card, repo.settings)
    data = await screen(state, "favorites", status=status, offset=offset)
    rows = []
    if offset:
        rows.append([("Назад", 24, offset - 5)])
    if len(cards) > offset + 5:
        rows.append([("Показать ещё", 24, offset + 5)])
    rows.append([("Все", 25, 4)])
    rows.extend([[(label, 25, i)] for i, label in enumerate(STATUSES)])
    await message.answer(
        f"<b>Избранное</b>\n{len(cards)} из {len(all_cards)} · "
        + ("все статусы" if status is None else STATUSES[status]),
        reply_markup=keyboard(data, rows),
    )


async def channels_menu(repo, message, uid, state, screen, keyboard, offset=0):
    if uid not in repo.settings.admins:
        return
    catalog = repo.catalog()
    names = sorted(name for name in catalog if not name.startswith("-"))
    stats = repo.statistics(uid)
    data = await screen(state, "admin", names=names, offset=offset)
    lines = [
        "<b>Каналы</b>\nВсего постов / подходят вам / не удалось разобрать. Время последнего поста указано по Москве."
    ]
    rows = []
    for i in range(offset, min(offset + 6, len(names))):
        name = names[i]
        spec, enabled = catalog[name]
        total, passed, unknown, latest = stats.get(name, (0, 0, 0, None))
        stamp = (latest + timedelta(hours=3)).strftime("%d.%m %H:%M") if latest else "нет постов"
        lines.append(f"@{name} · {total} / {passed} / {unknown / max(total, 1):.0%} · {stamp}")
        rows.append(
            [(("🟢 " if enabled else "⚪ ") + name + " · " + SEGMENTS[spec.segment], 30, i)]
        )
    if offset:
        rows.append([("Назад", 31, offset - 6)])
    if offset + 6 < len(names):
        rows.append([("Далее", 31, offset + 6)])
    rows.append([("Добавить канал", 32, 0), ("Стоп-слова", 33, 0)])
    await message.answer("\n".join(lines), reply_markup=keyboard(data, rows))


async def edit_feed(repo, message, state, screen, keyboard, name):
    current = repo.catalog().get(name)
    data = await screen(state, "feed", name=name)
    rows = [[(label, 35, i)] for i, label in enumerate(SEGMENTS.values())]
    if current:
        rows.append([("Отключить" if current[1] else "Включить", 36, int(not current[1]))])
    await message.answer(
        f"@{name}\nВ канале только долгосрочная аренда или есть и другие объявления?",
        reply_markup=keyboard(data, rows),
    )


async def admin_callback(repo, message, uid, state, screen, keyboard, data, action, index):
    if uid not in repo.settings.admins:
        return
    if data["scene"] == "admin":
        if action == 30 and 0 <= index < len(data["names"]):
            return await edit_feed(repo, message, state, screen, keyboard, data["names"][index])
        if action == 31 and 0 <= index < len(data["names"]):
            return await channels_menu(repo, message, uid, state, screen, keyboard, index)
        if action == 32:
            await screen(state, "add")
            return await message.answer("Отправьте @username или ссылку на публичный канал.")
        if action == 33:
            await screen(state, "words")
            return await message.answer(
                escape(", ".join(repo.words()))
                + "\nПеречислите слова через запятую. Список действует для всех. Отправьте «-», чтобы очистить его, или «сброс», чтобы вернуть исходный список."
            )
    if data["scene"] != "feed":
        return
    name = data["name"]
    current = repo.catalog().get(name)
    if action == 35 and 0 <= index < len(SEGMENTS):
        set_feed(repo.engine, name, list(SEGMENTS)[index], current[1] if current else True)
    elif action == 36 and current and index in (0, 1):
        set_feed(repo.engine, name, current[0].segment, bool(index))
    else:
        return
    await channels_menu(repo, message, uid, state, screen, keyboard)


async def admin_text(repo, message, uid, state, screen, keyboard, data, text):
    if uid not in repo.settings.admins:
        return
    if data["scene"] == "add":
        match = re.fullmatch(
            r"(?:(?:https?://)?t\.me/(?:s/)?|@)?([a-zA-Z][a-zA-Z0-9_]{3,31})/?", text
        )
        if not match:
            return await message.answer("Проверьте ссылку или @username.")
        return await edit_feed(repo, message, state, screen, keyboard, match[1].lower())
    if data["scene"] == "words":
        words = list(
            dict.fromkeys(x.strip().casefold() for x in re.split(r"[,\n]", text) if x.strip())
        )
        if not words or len(text) > 600 or any(len(w) > 50 for w in words):
            return await message.answer("До 600 символов, каждое выражение до 50 символов.")
        configure(
            repo.engine,
            "stop_words",
            [] if text == "-" else STOP_WORDS if text == "сброс" else words,
        )
        await channels_menu(repo, message, uid, state, screen, keyboard)
