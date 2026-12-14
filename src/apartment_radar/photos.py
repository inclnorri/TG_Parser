"""Кэш по запросу. Сессию читателя открывает только сборщик."""

import asyncio
import hashlib
import re
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import sqlalchemy as sa
from telethon import errors

from .storage.models import observations, raw


def directory(settings):
    path = settings.data_dir / "photos"
    path.mkdir(exist_ok=True, parents=True, mode=0o700)
    return path


def key_for(channel, msg, refs):
    return hashlib.sha256(f"{channel}/{msg}/{refs}".encode()).hexdigest()[:32]


def cached(folder, key):
    return sorted(folder.glob(key + "-?.jpg"))[:3]


async def request_photos(settings, card):
    if not card.photos or card.removed:
        return []
    folder = directory(settings)
    key = key_for(card.channel_id, card.msg_id, card.photos)
    pending = folder / f"{card.channel_id}_{card.msg_id}.request"
    paths = cached(folder, key)
    if not paths:
        pending.touch(mode=0o600)
        for _ in range(35):
            await asyncio.sleep(0.1)
            if not pending.exists():
                break
        paths = cached(folder, key)
    for p in paths:
        if p.exists():
            p.touch(exist_ok=True)
    return [
        p.read_bytes()
        for p in paths[: settings.photo_count]
        if 0 < p.stat().st_size <= settings.photo_bytes
    ]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url, limit):
    parts = urlsplit(url)
    if parts.scheme != "https" or not re.fullmatch(
        r"cdn\d*\.telesco\.pe|cdn\d*\.telegram-cdn\.org|(?:[a-z0-9-]+\.)?cdn-telegram\.org",
        parts.netloc,
    ):
        return None
    with build_opener(NoRedirect).open(
        Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=4
    ) as response:
        if not response.headers.get_content_type().startswith("image/"):
            return None
        return response.read(limit + 1)


def put(folder, key, index, data, settings):
    if (
        not data
        or not data.startswith(b"\xff\xd8")
        or len(data) > min(settings.photo_bytes, settings.photo_cache_bytes)
    ):
        return
    files = sorted(folder.glob("*.jpg"), key=lambda p: p.stat().st_mtime)
    size = sum(p.stat().st_size for p in files)
    for path in files:
        if size + len(data) <= settings.photo_cache_bytes:
            break
        size -= path.stat().st_size
        path.unlink(missing_ok=True)
    target = folder / f"{key}-{index}.jpg"
    temp = target.with_suffix(".part")
    temp.write_bytes(data)
    temp.replace(target)


async def read_album(source, store, channel, msg, group, settings):
    if channel not in source.entities:
        return
    ids = [msg]
    if group:
        with store.engine.connect() as conn:
            ids = list(
                conn.scalars(
                    sa.select(raw.c.msg_id)
                    .distinct()
                    .where(
                        raw.c.channel_id == channel,
                        raw.c.media_refs["grouped_id"].as_integer() == group,
                        raw.c.media_refs["type"].as_string() == "MessageMediaPhoto",
                    )
                    .order_by(raw.c.msg_id)
                    .limit(settings.photo_count)
                )
            )
    await source.pace()
    messages = await source.client.get_messages(source.entities[channel], ids=ids)
    for item in messages:
        if not item or not item.photo:
            continue
        sizes = [s for s in item.photo.sizes if 0 < getattr(s, "size", 0) <= settings.photo_bytes]
        if not sizes:
            continue
        thumb = max(sizes, key=lambda x: x.size)
        await source.pace()
        yield await source.client.download_media(item, file=bytes, thumb=thumb)


async def worker(settings, store, source=None):
    folder = directory(settings)
    while True:
        for path in list(folder.glob("*.request")):
            try:
                channel, msg = map(int, path.stem.split("_"))
                with store.engine.connect() as conn:
                    refs = conn.scalar(
                        sa.select(observations.c.photos).filter_by(channel_id=channel, msg_id=msg)
                    )
                if not refs:
                    continue
                key = key_for(channel, msg, refs)
                if cached(folder, key):
                    continue
                if isinstance(refs[0], str):
                    for i, url in enumerate(refs[: settings.photo_count]):
                        data = await asyncio.to_thread(download, url, settings.photo_bytes)
                        put(folder, key, i, data, settings)
                elif source:
                    i = 0
                    async for data in read_album(
                        source, store, channel, msg, refs[0].get("group"), settings
                    ):
                        put(folder, key, i, data, settings)
                        i += 1
            except errors.FloodWaitError as exc:
                if source:
                    source.next_request = max(
                        source.next_request, time.monotonic() + max(1, exc.seconds)
                    )
                await asyncio.sleep(max(1, exc.seconds))
            except (OSError, ValueError, TypeError, errors.RPCError):
                pass
            finally:
                path.unlink(missing_ok=True)
        await asyncio.sleep(0.25)
