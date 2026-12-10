import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import sqlalchemy as sa

from ..storage.models import (
    channels,
    edits,
    excluded,
    listing_events,
    listings,
    raw,
    shown,
    user_criteria,
)
from .criteria import bucket

PAGE_SIZE = 5


def now():
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass
class Card:
    id: int
    values: dict
    text: str
    channel: str
    posted: datetime
    url: str

    @property
    def cursor(self):
        return [self.posted.isoformat(), self.id]


def candidates(uid, target=None, sources=None):
    # Первый raw_id стабилен при правке поста или повторном разборе истории.
    group = (raw.c.channel_id, raw.c.msg_id)
    newest = sa.func.row_number().over(
        partition_by=group,
        order_by=(
            sa.case((raw.c.kind == "delete", 1), else_=0).desc(),
            sa.func.coalesce(raw.c.edited_at, raw.c.posted_at).desc(),
            raw.c.id.desc(),
        ),
    )
    rev = sa.select(
        raw, newest.label("rank"), sa.func.min(raw.c.id).over(partition_by=group).label("stable_id")
    )
    if target is not None:
        rev = rev.where(raw.c.channel_id == target[0], raw.c.msg_id == target[1])
    rev = rev.subquery()
    # Последнее решение парсера может быть исключением из выдачи.
    decisions = []
    for table in (listings, excluded):
        query = sa.select(table.c.raw_id, table.c.parser_version)
        if target is not None:
            query = query.where(
                table.c.raw_id.in_(
                    sa.select(raw.c.id).where(
                        raw.c.channel_id == target[0], raw.c.msg_id == target[1]
                    )
                )
            )
        decisions.append(query)
    versions = sa.union_all(*decisions).subquery()
    numeric = sa.cast(sa.func.substr(versions.c.parser_version, 7), sa.Integer)
    decision = sa.select(
        versions,
        sa.func.row_number()
        .over(partition_by=versions.c.raw_id, order_by=numeric.desc())
        .label("rank"),
    ).subquery()
    already_shown = (
        sa.select(shown.c.listing_id)
        .where(shown.c.user_id == uid, shown.c.listing_id == rev.c.stable_id)
        .exists()
    )
    query = (
        sa.select(
            rev.c.stable_id,
            rev.c.text,
            rev.c.posted_at,
            rev.c.permalink,
            channels.c.username,
            rev.c.msg_id,
            listings.c.fields,
        )
        .select_from(
            rev.join(channels, channels.c.telegram_id == rev.c.channel_id)
            .join(decision, sa.and_(decision.c.raw_id == rev.c.id, decision.c.rank == 1))
            .join(
                listings,
                sa.and_(
                    listings.c.raw_id == rev.c.id,
                    listings.c.parser_version == decision.c.parser_version,
                ),
            )
        )
        .where(
            rev.c.rank == 1,
            rev.c.kind != "delete",
            channels.c.username.is_not(None),
            rev.c.posted_at.is_not(None),
            ~already_shown,
        )
    )
    if sources is not None:
        query = query.where(sa.func.lower(channels.c.username).in_(sources))
    return query.order_by(rev.c.posted_at.desc(), rev.c.stable_id.desc())


class Repository:
    def __init__(self, engine, sources=None):
        self.engine = engine
        self.sources = sources

    def register(self, uid, chat):
        with self.engine.begin() as conn:
            if conn.dialect.name == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            key = user_criteria.c.user_id == uid
            if conn.scalar(sa.select(user_criteria.c.user_id).where(key)) is not None:
                conn.execute(
                    user_criteria.update()
                    .where(key, user_criteria.c.is_active.is_(False))
                    .values(is_active=True)
                )
                return
            conn.execute(
                user_criteria.insert().values(
                    user_id=uid, chat_id=chat, criteria_json=None, updated_at=now(), is_active=True
                )
            )

    def active(self, uid, value):
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update()
                .where(user_criteria.c.user_id == uid)
                .values(
                    **({"is_active": True} if value else {"is_active": False, "notify_since": None})
                )
            )

    def criteria(self, uid):
        with self.engine.connect() as conn:
            return conn.scalar(
                sa.select(user_criteria.c.criteria_json).where(user_criteria.c.user_id == uid)
            )

    def profile(self, uid):
        with self.engine.connect() as conn:
            return conn.execute(
                sa.select(
                    user_criteria.c.criteria_json,
                    user_criteria.c.is_active & user_criteria.c.notify_since.is_not(None),
                ).where(user_criteria.c.user_id == uid)
            ).tuples().one_or_none() or (None, False)

    def save(self, uid, criteria):
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update()
                .where(user_criteria.c.user_id == uid)
                .values(
                    criteria_json=criteria,
                    updated_at=now(),
                    notify_since=now() if criteria is not None else None,
                    notify_cursor=sa.select(
                        sa.func.coalesce(sa.func.max(listing_events.c.id), 0)
                    ).scalar_subquery(),
                )
            )

    def resume(self, uid):
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update()
                .where(user_criteria.c.user_id == uid, user_criteria.c.notify_since.is_(None))
                .values(
                    notify_since=now(),
                    notify_cursor=sa.select(
                        sa.func.coalesce(sa.func.max(listing_events.c.id), 0)
                    ).scalar_subquery(),
                )
            )

    def pause(self, uid):
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update()
                .where(user_criteria.c.user_id == uid)
                .values(notify_since=None)
            )

    def subscribers(self):
        with self.engine.connect() as conn:
            return conn.execute(
                sa.select(user_criteria)
                .where(
                    user_criteria.c.is_active.is_(True),
                    user_criteria.c.notify_since.is_not(None),
                    user_criteria.c.notify_cursor
                    < sa.select(sa.func.max(listing_events.c.id)).scalar_subquery(),
                )
                .order_by(user_criteria.c.user_id)
            ).all()

    def events(self, cursor):
        with self.engine.connect() as conn:
            return conn.execute(
                sa.select(listing_events.c.id, raw.c.channel_id, raw.c.msg_id, raw.c.posted_at)
                .select_from(listing_events.join(raw))
                .where(listing_events.c.id > cursor)
                .order_by(listing_events.c.id)
                .limit(25)
            ).all()

    def advance(self, sub, event_id):
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update()
                .where(
                    user_criteria.c.user_id == sub.user_id,
                    user_criteria.c.notify_since == sub.notify_since,
                    user_criteria.c.notify_cursor < event_id,
                )
                .values(notify_cursor=event_id)
            )

    def subscribed(self, sub):
        with self.engine.connect() as conn:
            return (
                conn.scalar(
                    sa.select(user_criteria.c.user_id).where(
                        user_criteria.c.user_id == sub.user_id,
                        user_criteria.c.notify_since == sub.notify_since,
                        user_criteria.c.is_active.is_(True),
                    )
                )
                is not None
            )

    def cards(self, uid, target=None):
        with self.engine.connect() as conn:
            overrides = dict(conn.execute(sa.select(edits.c.key, edits.c.value)).tuples().all())
            for row in conn.execute(candidates(uid, target, self.sources)):
                if not re.fullmatch(r"[a-zA-Z0-9_]{4,32}", row.username) or row.msg_id < 1:
                    continue
                values = {k: v.get("value") for k, v in row.fields.items() if isinstance(v, dict)}
                if not values.get("rental_term"):
                    continue
                if overrides:
                    key = hashlib.sha256((row.permalink + "\n" + row.text).encode()).hexdigest()
                    changes = overrides.get(key, {})
                    values.update(changes)
                    if "format" in changes:
                        values["rooms"] = None
                    if "base_price" in changes:
                        values["price_from"] = False
                yield Card(
                    row.stable_id,
                    values,
                    row.text,
                    row.username,
                    row.posted_at,
                    f"https://t.me/{row.username}/{row.msg_id}",
                )

    def page(self, uid, criteria, steps, mode, cursor):
        rows = []
        unknown = 0
        more = False
        for card in self.cards(uid):
            group = bucket(card.values, criteria, steps)
            if group == "unknown":
                unknown += 1
            if group != mode or (cursor and card.cursor >= cursor):
                continue
            if len(rows) == PAGE_SIZE:
                more = True
            else:
                rows.append(card)
        return rows, more, unknown

    def options(self, field):
        return sorted({c.values[field] for c in self.cards(None) if c.values.get(field)})

    def reserve(self, uid, listing_id):
        with self.engine.begin() as conn:
            key = (shown.c.user_id == uid, shown.c.listing_id == listing_id)
            if conn.scalar(sa.select(shown.c.listing_id).where(*key)) is not None:
                return False
            conn.execute(
                shown.insert().values(
                    user_id=uid, listing_id=listing_id, shown_at=now(), status="pending"
                )
            )
            return True

    def delivery(self, uid, listing_id, status):
        key = (shown.c.user_id == uid, shown.c.listing_id == listing_id)
        with self.engine.begin() as conn:
            if status is None:
                conn.execute(shown.delete().where(*key))
            else:
                conn.execute(shown.update().where(*key).values(status=status))
