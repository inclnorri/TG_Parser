import json
from datetime import UTC, timedelta

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict

from apartment_radar.errors import SetupError

from .normalization.rules import normalize
from .storage.models import raw


async def audit(source, feed, store, until):
    since = until - timedelta(days=1)
    expected = {
        p.msg_id async for p in source.history(feed, 0, since) if since <= p.posted_at < until
    }
    with store.engine.connect() as conn:
        recorded = set(
            conn.scalars(
                sa.select(raw.c.msg_id).where(
                    raw.c.channel_id == feed.id,
                    raw.c.kind != "delete",
                    raw.c.posted_at >= since.astimezone(UTC).replace(tzinfo=None),
                    raw.c.posted_at < until.astimezone(UTC).replace(tzinfo=None),
                )
            )
        )
    return len(expected), sorted(expected - recorded)


def sample(store, path):
    rank = sa.func.row_number().over(
        partition_by=(raw.c.channel_id, raw.c.msg_id),
        order_by=(
            sa.case((raw.c.kind == "delete", 1), else_=0).desc(),
            sa.func.coalesce(raw.c.edited_at, raw.c.posted_at).desc(),
            raw.c.id.desc(),
        ),
    )
    revisions = sa.select(raw.c.id, raw.c.text, raw.c.kind, rank.label("rank")).subquery()
    query = (
        sa.select(revisions.c.id, revisions.c.text)
        .where(revisions.c.rank == 1, revisions.c.kind != "delete", revisions.c.text != "")
        .order_by(sa.func.random())
        .limit(30)
    )
    with store.engine.connect() as conn:
        rows = conn.execute(query).all()
    if not rows:
        raise SetupError("Для выборки нужны собранные сообщения")
    with path.open("x", encoding="utf-8") as file:
        for raw_id, text in rows:
            row = dict(
                raw_id=raw_id,
                text=text,
                reviewed=False,
                is_listing=None,
                base_price=None,
                format=None,
            )
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(rows)


class Label(BaseModel):
    model_config = ConfigDict(strict=True)
    raw_id: int
    text: str
    reviewed: bool
    is_listing: bool
    base_price: int | None
    format: str | None


def measure(path):
    rows = [
        Label.model_validate_json(line)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
    ]
    if not all(row.reviewed for row in rows) or len({row.raw_id for row in rows}) != len(rows):
        raise SetupError("Завершите разметку всех строк и исключите повторные ID")
    listings = [row for row in rows if row.is_listing]
    if not listings:
        raise SetupError("В разметке нет объявлений")
    price = plan = both = 0
    for row in listings:
        fields = normalize(row.text)
        p = row.base_price is not None and row.base_price == fields.base_price.value
        f = row.format is not None and row.format == fields.format.value
        price += p
        plan += f
        both += p and f
    return {
        "объявлений": len(listings),
        "цена": price,
        "формат": plan,
        "оба": both,
        "доля_оба": both / len(listings),
    }
