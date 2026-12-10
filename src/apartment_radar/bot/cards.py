from datetime import UTC, timedelta, timezone
from html import escape

from .criteria import room_group


def render(card):
    values = card.values

    def label(key, limit=72):
        value = values.get(key)
        return escape(str(value)[:limit]) if value is not None else "не указано"

    price = values.get("base_price")
    rent = (
        (f"{price:,}".replace(",", " ") + " ₽/мес")
        if isinstance(price, (int, float))
        else "цена не указана"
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
    return "\n".join(lines)
