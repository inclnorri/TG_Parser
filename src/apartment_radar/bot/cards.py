from datetime import UTC, timedelta, timezone
from html import escape
from urllib.parse import urlencode

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramServerError,
)
from aiogram.types import (
    BufferedInputFile,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
)

from ..normalization.rental import config
from ..photos import request_photos
from .criteria import room_group

STATUSES = ("Не звонил", "Звонил", "Просмотр назначен", "Отказ")


def short(value, n):
    return escape(str(value)[:n])


def render(card):
    values = card.values

    def label(key, limit=72):
        value = values.get(key)
        return short(value, limit) if value is not None else "не указано"

    price = values.get("base_price")
    daily = values.get("segment") == "daily"
    unknown = values.get("segment") == "unknown"
    unit = "₽/сутки" if daily else "₽/мес"
    rent = (
        (f"{price:,}".replace(",", " ") + " " + unit)
        if isinstance(price, (int, float))
        else ("срок не указан · ₽/мес или ₽/сутки" if unknown else f"цена не указана · {unit}")
    )
    if values.get("price_from") and price is not None:
        rent = "от " + rent
    layout = values.get("format") or (
        f"{room_group(values)} комн." if room_group(values) else "комнаты не указаны"
    )
    floor = label("floor")
    if values.get("floors") is not None:
        floor += "/" + label("floors")
    area = label("area") + (" м²" if values.get("area") is not None else "")
    lines = [f"<b>{rent} · {escape(str(layout)[:40])}</b>", f"Площадь {area} · Этаж {floor}"]
    if values.get("metro"):
        walking = values.get("walk_claimed")
        low = values.get("walk_claimed_min")
        duration = f"{low}–{walking}" if low else str(walking)
        walk = (
            f"{escape(duration[:30])} мин пешком по объявлению"
            if walking
            else "время пешком не указано"
        )
        if values.get("walk_manual"):
            walk += f" · {label('walk_manual')} мин (вручную)"
        lines.append(f"Метро {label('metro')} · {walk}")
    if values.get("district"):
        lines.append("Район " + label("district"))
    if not values.get("metro") and not values.get("district"):
        lines.append("Метро / район — не указано")
    if daily:
        lines.extend(
            [
                f"Гостей {label('guests')} · мест {label('beds')} · минимум ночей {label('nights')}",
                f"Выходные · доплата {label('weekend')}",
                "Свободно · " + label("dates", 120) if values.get("dates") else "Даты уточнить",
            ]
        )
    if values.get("address_raw") or values.get("complex"):
        lines.append(short(values.get("address_raw") or values["complex"], 100))
    lines += [
        "КУ · " + label("utilities"),
        "Залог · "
        + label("deposit")
        + (" ₽" if values.get("deposit") is not None else "")
        + " · комиссия "
        + label("commission"),
    ]
    if values.get("contact_type"):
        lines.append(label("contact_type"))
    if values.get("split") is True:
        lines.append("Залог можно разбить")
    if values.get("phone"):
        lines.append(label("phone"))
    if values.get("last_floor"):
        lines.append("Последний этаж")
    if (values.get("floor") or 0) >= 5 and values.get("lift") is None:
        lines.append("Лифт — не указано")
    if "+КУ неизвестно" in card.gaps or (
        not daily
        and values.get("utilities_cost") is None
        and values.get("utilities") in ("КУ отдельно", "счётчики отдельно")
    ):
        lines.append("+КУ неизвестно")
    gaps = [x for x in card.gaps if x not in ("+КУ неизвестно", "даты уточнить")]
    if gaps:
        lines.append("Не указано · " + short(", ".join(gaps), 240))
    if card.cheap:
        lines.append("⚠️ Подозрительно дёшево")
    if card.removed:
        lines.insert(0, "<b>Снято</b>")
    elif card.stale:
        lines.append("Давно не подтверждено")
    lines.append("Статус · " + STATUSES[card.personal.get("status", 0)])
    if card.personal.get("note"):
        lines.append("Заметка · " + short(card.personal["note"], 240))
    text = " ".join(card.text.split())
    if text:
        lines.extend(["", escape(text[:300]) + ("…" if len(text) > 300 else "")])
    posted = card.posted.replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=3)))
    lines.extend(
        [
            "",
            f"@{escape(card.channel)} · {posted:%d.%m.%Y %H:%M} МСК",
            f'<a href="{escape(card.url, quote=True)}">Открыть пост</a>',
        ]
    )
    while len("\n".join(lines).encode("utf-16-le")) > 8000:
        i = max(range(1, len(lines) - 2), key=lambda j: len(lines[j]))
        lines[i] = "…"
    return "\n".join(lines)


def action(card, text, command, index=0):
    return InlineKeyboardButton(
        text=text, callback_data=f"c:{int(card.mode == 'daily')}:{card.id}:{command}:{index}"
    )


def controls(card):
    v = card.values
    favorite = bool(card.personal.get("favorite"))
    rows = [
        [
            action(
                card,
                "Убрать из избранного" if favorite else "⭐ В избранное",
                "fav",
                int(not favorite),
            ),
            action(card, "Статус", "status"),
        ]
    ]
    contact = []
    if v.get("handle"):
        contact.append(InlineKeyboardButton(text="Написать", url="https://t.me/" + v["handle"]))
    if v.get("phone"):
        contact.append(
            InlineKeyboardButton(
                text="Позвонить · копировать №", copy_text=CopyTextButton(text=v["phone"])
            )
        )
    if not contact:
        contact.append(InlineKeyboardButton(text="Открыть пост", url=card.url))
    rows.append(contact)
    target = (
        v.get("address_raw")
        or ("ЖК " + v["complex"] if v.get("complex") else None)
        or ("метро " + v["metro"] if v.get("metro") else None)
    )
    if target:
        url = "https://yandex.ru/maps/?" + urlencode({"text": config().city + ", " + target})
        rows.append([InlineKeyboardButton(text="На карте", url=url)])
    rows.append([action(card, "Заметка", "note"), action(card, "Скрыть", "hide")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_card(bot, uid, card, settings, prefix="", allowed=None):
    try:
        images = await request_photos(settings, card)
        if images and (allowed is None or allowed()):
            files = [BufferedInputFile(data, filename=f"{i}.jpg") for i, data in enumerate(images)]
            if len(files) == 1:
                await bot.send_photo(uid, files[0])
            else:
                await bot.send_media_group(uid, [InputMediaPhoto(media=f) for f in files])
    except (OSError, TelegramNetworkError, TelegramServerError, TelegramBadRequest):
        pass
    if allowed and not allowed():
        return False
    await bot.send_message(uid, prefix + render(card), reply_markup=controls(card))
    return True
