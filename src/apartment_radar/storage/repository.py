import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import URL

from .models import channels, excluded, joins, listing_events, listings, raw


def database_url(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return URL.create("sqlite", database=str((directory / "radar.sqlite3").resolve()))


def utc_naive(value):
    return value.astimezone(UTC).replace(tzinfo=None) if value else None


class Store:
    def __init__(self, directory: Path):
        url = database_url(directory)
        config = Config("alembic.ini")
        config.attributes["database_url"] = url
        command.upgrade(config, "head")
        self.engine = sa.create_engine(url)

        @sa.event.listens_for(self.engine, "connect")
        def setup(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")

        with self.engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
            conn.exec_driver_sql("CREATE VIRTUAL TABLE temp.fts_probe USING fts5(body)")

    def register(self, feed):
        with self.engine.begin() as conn:
            key = channels.c.telegram_id == feed.id
            if conn.scalar(sa.select(channels.c.telegram_id).where(key)) is None:
                conn.execute(
                    channels.insert().values(
                        telegram_id=feed.id, username=feed.username, topic=feed.topic
                    )
                )
            else:
                conn.execute(
                    channels.update().where(key).values(username=feed.username, topic=feed.topic)
                )

    def cursor(self, feed):
        with self.engine.connect() as conn:
            return conn.scalar(
                sa.select(channels.c.last_msg_id).where(channels.c.telegram_id == feed.id)
            )

    def append(self, feed, post, completed=None):
        stamp = utc_naive(post.edited_at)
        content = [post.kind, str(stamp), post.text, post.media, post.forwarded]
        revision = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        with self.engine.begin() as conn:
            if completed is not None:
                conn.execute(
                    channels.update()
                    .where(channels.c.telegram_id == feed.id, channels.c.last_msg_id < completed)
                    .values(last_msg_id=completed)
                )
            key = (
                raw.c.channel_id == feed.id,
                raw.c.msg_id == post.msg_id,
                raw.c.revision == revision,
            )
            if conn.scalar(sa.select(raw.c.id).where(*key)) is not None:
                return None
            path = feed.username or f"c/{-feed.id - 10**12}"
            result = conn.execute(
                raw.insert().values(
                    channel_id=feed.id,
                    msg_id=post.msg_id,
                    kind=post.kind,
                    revision=revision,
                    posted_at=utc_naive(post.posted_at),
                    edited_at=stamp,
                    collected_at=utc_naive(datetime.now(UTC)),
                    text=post.text,
                    media_refs=post.media,
                    forwarded_ref=post.forwarded,
                    permalink=f"https://t.me/{path}/{post.msg_id}",
                )
            )
            return result.inserted_primary_key[0]

    def project(self, raw_id, version, fields):
        table = listings if fields is not None else excluded
        with self.engine.begin() as conn:
            key = (table.c.raw_id == raw_id, table.c.parser_version == version)
            if conn.scalar(sa.select(table.c.raw_id).where(*key)) is None:
                values = dict(raw_id=raw_id, parser_version=version)
                if fields is not None:
                    values["fields"] = fields
                conn.execute(table.insert().values(**values))
                if fields is not None:
                    conn.execute(listing_events.insert().values(raw_id=raw_id))

    def pending(self, version, after, limit=200):
        exists = (
            sa.select(listings.c.raw_id)
            .where(listings.c.raw_id == raw.c.id, listings.c.parser_version == version)
            .exists()
        )
        with self.engine.connect() as conn:
            skipped = (
                sa.select(excluded.c.raw_id)
                .where(excluded.c.raw_id == raw.c.id, excluded.c.parser_version == version)
                .exists()
            )
            return conn.execute(
                sa.select(raw.c.id, raw.c.text)
                .where(raw.c.id > after, raw.c.kind != "delete", ~exists, ~skipped)
                .order_by(raw.c.id)
                .limit(limit)
            ).all()

    def reserve_join(self, now):
        # Попытка фиксируется до RPC, поэтому сбой процесса не обнуляет лимит.
        with self.engine.begin() as conn:
            times = conn.scalars(
                sa.select(joins.c.attempted_at)
                .where(joins.c.attempted_at > now - timedelta(days=1))
                .order_by(joins.c.attempted_at)
            ).all()
            retry = now
            if times:
                retry = max(retry, times[-1] + timedelta(minutes=4))
            if len(times) >= 50:
                retry = max(retry, times[-50] + timedelta(days=1))
            if retry > now:
                return (retry - now).total_seconds()
            conn.execute(joins.insert().values(attempted_at=now))
            return 0

    def posted_day(self, key):
        with self.engine.connect() as conn:
            dt = conn.scalar(sa.select(raw.c.posted_at).where(raw.c.id == key))
            return (dt + timedelta(hours=3)).date() if dt else None
