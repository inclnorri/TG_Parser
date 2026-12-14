"""Общий список источников для двух процессов. Явные изменения перекрывают YAML."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert

from ..settings import ChannelSpec
from .models import feeds, observations, preferences


def upsert(conn, table, keys, **values):
    stmt = insert(table).values(**keys, **values)
    if values:
        stmt = stmt.on_conflict_do_update(index_elements=list(keys), set_=values)
    else:
        stmt = stmt.on_conflict_do_nothing()
    conn.execute(stmt)


def catalog(engine, specs):
    entries = {str(s.ref).lower(): (s, True) for s in specs}
    with engine.connect() as conn:
        for name, segment, enabled in conn.execute(sa.select(feeds)):
            old = entries.get(name)
            entries[name] = (
                ChannelSpec(ref=name, segment=segment, topic=old[0].topic if old else "аренда"),
                enabled,
            )
    return {name: entry for name, entry in entries.items() if entry[0].segment != "daily"}


def enabled_specs(engine, specs):
    return [s for s, enabled in catalog(engine, specs).values() if enabled]


def set_feed(engine, name, segment, enabled):
    spec = ChannelSpec(ref=name.lower(), topic="аренда", segment=segment)
    with engine.begin() as conn:
        upsert(conn, feeds, dict(name=spec.ref), segment=spec.segment, enabled=enabled)


def setting(engine, key, default):
    with engine.connect() as conn:
        val = conn.scalar(sa.select(preferences.c.value).where(preferences.c.key == key))
        return default if val is None else val


def configure(engine, key, value):
    with engine.begin() as conn:
        upsert(conn, preferences, dict(key=key), value=value)


def observe(engine, post, tracks_deletion, photos):
    with engine.begin() as conn:
        upsert(
            conn,
            observations,
            dict(channel_id=post.channel_id, msg_id=post.msg_id),
            seen=datetime.now(UTC).replace(tzinfo=None),
            tracks_deletion=tracks_deletion,
            photos=photos,
        )
