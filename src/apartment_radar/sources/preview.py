"""Временный сбор текстов из предпросмотра публичных каналов до входа читателя."""

import asyncio
import base64
import json
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import structlog

from ..collector import project
from ..storage.catalog import enabled_specs, observe
from .base import Feed, Post

log = structlog.get_logger()


class Preview(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts = []
        self.before = None
        self.row = None
        self.depth = self.text_depth = self.row_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "a" and "tme_messages_more" in classes:
            match = re.search(r"[?&]before=(\d+)", attrs.get("href", ""))
            if match:
                self.before = int(match[1])
        if tag == "div":
            self.depth += 1
            if "tgme_widget_message" in classes and "data-post" in attrs:
                self.row = dict(
                    ref=attrs["data-post"],
                    view=attrs.get("data-view", ""),
                    at=None,
                    pieces=[],
                    photos=[],
                )
                self.posts.append(self.row)
                self.row_depth = self.depth
            if self.row and "tgme_widget_message_text" in classes and not self.text_depth:
                self.text_depth = self.depth
        if self.row:
            if "tgme_widget_message_photo_wrap" in classes and len(self.row["photos"]) < 3:
                image = re.search(r"""url\(['"]?(https://[^)'"]+)""", attrs.get("style", ""))
                if image:
                    self.row["photos"].append(image[1])
            if tag == "time" and "datetime" in attrs:
                self.row["at"] = attrs["datetime"]
            if self.text_depth and tag == "br":
                self.row["pieces"].append("\n")

    def handle_endtag(self, tag):
        if tag == "div":
            if self.depth == self.text_depth:
                self.text_depth = 0
            if self.depth == self.row_depth:
                self.row = None
            self.depth -= 1

    def handle_data(self, data):
        if self.row and self.text_depth:
            self.row["pieces"].append(data)

    def messages(self, name):
        for row in self.posts:
            owner, _, number = row["ref"].partition("/")
            if owner.lower() != name.lower() or not number.isdecimal() or not row["at"]:
                continue
            # В предпросмотре c — идентификатор канала без префикса MTProto.
            value = json.loads(base64.urlsafe_b64decode(row["view"] + "==="))
            channel = abs(int(value["c"]))
            if not 0 < channel < 10**12:
                raise ValueError("Неизвестный формат идентификатора канала")
            stamp = datetime.fromisoformat(row["at"])
            if stamp.tzinfo is None:
                raise ValueError("Дата без часового пояса")
            yield Post(
                -(10**12 + channel),
                int(number),
                "post",
                stamp,
                photos=tuple(row["photos"]),
                text="".join(row["pieces"]).strip(),
            )


def fetch(name, before):
    url = f"https://t.me/s/{name}" + (f"?before={before}" if before else "")
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as response:
        parser = Preview()
        parser.feed(response.read().decode("utf-8"))
        parser.close()
        return parser


async def watch(spec, store, days, pace):
    high = 0
    delay = 2
    feed = None
    while True:
        before = None
        latest = high
        since = datetime.now(UTC) - timedelta(days=days)
        try:
            while True:
                async with pace:
                    await asyncio.sleep(1)
                    page = await asyncio.to_thread(fetch, spec.ref, before)
                posts = list(page.messages(spec.ref))
                if not posts:
                    raise ValueError("Пустой предпросмотр")
                for post in posts:
                    if feed is None or feed.id != post.channel_id:
                        feed = Feed(post.channel_id, spec.ref, spec.topic)
                        store.register(feed)
                    latest = max(latest, post.msg_id)
                    if (
                        post.posted_at >= since
                        and post.text
                        and post.text != "Please open Telegram to view this post"
                    ):
                        observe(store.engine, post, False, list(post.photos))
                        key = store.append(feed, post)
                        if key is not None:
                            project(store, key, post.text)
                if (
                    min(p.posted_at for p in posts) < since
                    or min(p.msg_id for p in posts) <= high
                    or not page.before
                    or (before is not None and page.before >= before)
                ):
                    break
                before = page.before
            high = latest
            delay = 2
            await asyncio.sleep(25)
        except (URLError, TimeoutError, ValueError, KeyError, OSError) as exc:
            wait = delay
            if isinstance(exc, HTTPError) and exc.code == 429:
                header = exc.headers.get("Retry-After", "")
                wait = max(delay, int(header) if header.isdecimal() else 60)
            log.warning(
                "Предпросмотр временно недоступен",
                channel=spec.ref,
                reason=type(exc).__name__,
                seconds=wait,
            )
            await asyncio.sleep(wait)
            delay = min(delay * 2, 300)


async def preview(store, specs, days):
    pace = asyncio.Lock()
    async with asyncio.TaskGroup() as group:
        running = {}
        while True:
            current = {
                s.ref: s for s in enabled_specs(store.engine, specs) if isinstance(s.ref, str)
            }
            for name in running.keys() - current.keys():
                running.pop(name).cancel()
            for name, spec in current.items():
                if name not in running:
                    running[name] = group.create_task(watch(spec, store, days, pace))
            await asyncio.sleep(4)
