from datetime import UTC, datetime, timedelta

import structlog

from .normalization.rules import VERSION, normalize
from .sources.base import Source
from .storage.catalog import observe

log = structlog.get_logger()


def project(store, raw_id, text):
    fields = normalize(text, store.posted_day(raw_id))
    if not fields.segment.value or fields.removed.value:
        store.project(raw_id, VERSION, None)
        return
    store.project(raw_id, VERSION, fields.model_dump(mode="json"))
    # Для консоли выбираем поля с ограниченным набором значений, без текста и контактов.
    log.info(
        "разбор",
        raw_id=raw_id,
        base_price=fields.base_price.value,
        layout=fields.format.value,
        metro=fields.metro.value,
        walk_claimed=fields.walk_claimed.value,
        walk_claimed_min=fields.walk_claimed_min.value,
        area=fields.area.value,
        floor=fields.floor.value,
    )


def replay(store):
    after = count = 0
    while rows := store.pending(VERSION, after):
        for raw_id, text in rows:
            project(store, raw_id, text)
            after = raw_id
            count += 1
    return count


class Collector:
    def __init__(self, source: Source, store, days):
        self.source = source
        self.store = store
        self.days = days
        self.feeds = {}
        source.listen(self.receive)

    def register(self, feed):
        self.store.register(feed)
        self.feeds[feed.id] = feed

    def receive(self, post, completed=None):
        feed = self.feeds.get(post.channel_id)
        if feed is None:
            return
        if post.kind != "delete":
            photos = []
            if post.media.get("type") == "MessageMediaPhoto":
                photos = [{"id": post.media.get("id"), "group": post.media.get("grouped_id")}]
            observe(
                self.store.engine,
                post,
                getattr(self.source, "tracks_deletion", False) is True,
                photos,
            )
        raw_id = self.store.append(feed, post, completed)
        if raw_id is not None and post.kind != "delete":
            project(self.store, raw_id, post.text)

    async def reconcile(self, feed, full=False):
        after = 0 if full else self.store.cursor(feed)
        since = datetime.now(UTC) - timedelta(days=self.days)
        highest = after
        last = None
        async for post in self.source.history(feed, after, since):
            self.receive(post)
            last = post
            highest = max(highest, post.msg_id)
        if last is not None:
            # Подтверждаем последнюю строку и верхнюю границу обхода одной транзакцией.
            self.store.append(feed, last, completed=highest)
