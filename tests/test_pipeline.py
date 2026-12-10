import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from apartment_radar.acceptance import audit, measure, sample
from apartment_radar.collector import Collector, replay
from apartment_radar.normalization.rules import VERSION
from apartment_radar.sources.base import Feed, Post
from apartment_radar.storage.models import listings, raw
from apartment_radar.storage.repository import Store, database_url


class MemorySource:
    def __init__(self):
        self.posts = []
        self.interrupt = False
        self.live = None

    def listen(self, receive):
        self.receive = receive

    async def history(self, feed, after, since):
        for post in reversed(self.posts):
            if post.channel_id == feed.id and post.msg_id > after and post.posted_at >= since:
                yield post
                if self.live:
                    self.receive(self.live)
                if self.interrupt and post.msg_id == 12:
                    raise ConnectionError


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path)
    yield instance
    instance.engine.dispose()


feed = Feed(-1000000000123, None, "собственники")


def test_restart_after_offline_day_and_overlap(store, tmp_path):
    now = datetime.now(UTC)
    source = MemorySource()
    source.posts = [
        Post(feed.id, i + 1, "post", now - timedelta(hours=24 - i), text="1к, 45+ку")
        for i in range(24)
    ]
    collector = Collector(source, store, 7)
    collector.register(feed)
    source.live = Post(feed.id, 26, "post", now, text="студия 30к")
    source.interrupt = True
    with pytest.raises(ConnectionError):
        asyncio.run(collector.reconcile(feed, full=True))
    assert store.cursor(feed) == 0
    source.interrupt = False
    source.posts.append(source.live)
    second = Store(tmp_path)
    try:
        collector = Collector(source, second, 7)
        collector.register(feed)
        asyncio.run(collector.reconcile(feed, full=True))
        assert second.cursor(feed) == 26
        with second.engine.connect() as conn:
            ids = conn.scalars(sa.select(raw.c.msg_id)).all()
        assert sorted(ids) == [*range(1, 25), 26]
        count, missing = asyncio.run(audit(source, feed, second, now))
        assert (count, missing) == (24, [])
        assert replay(second) == 0
    finally:
        second.engine.dispose()


def test_edits_deletes_processing_and_sample(store, tmp_path):
    source = MemorySource()
    collector = Collector(source, store, 7)
    collector.register(feed)
    now = datetime.now(UTC)
    post = Post(feed.id, 3, "post", now, text="Сдам 1к на долгий срок, 30к")
    for event in [
        post,
        replace(post, kind="edit", edited_at=now, text="Сдам 1к на долгий срок, 35к"),
        Post(feed.id, 3, "delete"),
        Post(feed.id, 3, "delete"),
    ]:
        collector.receive(event)
    store.append(feed, replace(post, msg_id=4))
    assert replay(store) == 1
    assert replay(store) == 0
    with store.engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(raw)) == 4
        assert conn.scalar(sa.select(sa.func.count()).select_from(listings)) == 3
        assert (
            conn.scalar(sa.select(raw.c.permalink).where(raw.c.msg_id == 4))
            == "https://t.me/c/123/4"
        )
        assert conn.scalar(sa.select(listings.c.parser_version).limit(1)) == VERSION
    path = tmp_path / "sample.jsonl"
    assert sample(store, path) == 1
    with pytest.raises(FileExistsError):
        sample(store, path)
    with pytest.raises(ValueError):
        measure(path)
    label = json.loads(path.read_text(encoding="utf-8"))
    label.update(reviewed=True, is_listing=True, base_price=30000, format="1к")
    path.write_text(json.dumps(label), encoding="utf-8")
    assert measure(path)["доля_оба"] == 1
    for operation in (raw.update().values(text=""), raw.delete()):
        with pytest.raises(sa.exc.IntegrityError), store.engine.begin() as conn:
            conn.execute(operation)


def test_migration_roundtrip(tmp_path):
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = database_url(tmp_path)
    command.upgrade(cfg, "head")
    command.check(cfg)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def test_subscription_quota_persists(store, tmp_path):
    now = datetime(2026, 1, 1)
    for i in range(50):
        assert store.reserve_join(now + timedelta(minutes=i * 4)) == 0
    second = Store(tmp_path)
    try:
        assert second.reserve_join(now + timedelta(hours=4)) == 20 * 3600
        assert second.reserve_join(now + timedelta(days=1)) == 0
        assert second.reserve_join(now + timedelta(days=1, seconds=20)) == 220
    finally:
        second.engine.dispose()
