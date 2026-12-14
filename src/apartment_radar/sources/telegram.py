import asyncio
import time
from datetime import UTC, datetime

import structlog
from telethon import TelegramClient, errors, events, functions, types, utils

from apartment_radar.errors import SetupError

from .base import Feed, Post

log = structlog.get_logger()


def snapshot(message):
    header = message.fwd_from
    forwarded = {}
    if header and header.from_id and header.channel_post:
        forwarded = {"channel_id": utils.get_peer_id(header.from_id), "msg_id": header.channel_post}
    media = {}
    if message.media:
        media["type"] = type(message.media).__name__
        item = message.photo or message.document
        if item:
            media["id"] = item.id
        if message.grouped_id:
            media["grouped_id"] = message.grouped_id
    return Post(
        message.chat_id,
        message.id,
        "edit" if message.edit_date else "post",
        message.date,
        message.edit_date,
        message.message or "",
        media,
        forwarded,
    )


class TelegramSource:
    def __init__(self, settings, collect_updates=True):
        if not settings.api_id or not settings.api_hash:
            raise SetupError("Заполните API_ID и API_HASH в .env")
        self.tracks_deletion = collect_updates
        self.client = TelegramClient(
            str(settings.reader_dir / "reader"),
            settings.api_id,
            settings.api_hash.get_secret_value(),
            catch_up=collect_updates,
            receive_updates=collect_updates,
            sequential_updates=True,
            flood_sleep_threshold=0,
        )
        self.entities = {}
        self.member_ids = set()
        self.next_request = 0.0
        self.request_lock = asyncio.Lock()
        self.failure = asyncio.get_running_loop().create_future()

    async def pace(self):
        async with self.request_lock:
            await asyncio.sleep(max(0, self.next_request - time.monotonic()))
            self.next_request = time.monotonic() + 1

    def listen(self, receive):
        async def message(event):
            try:
                if isinstance(event.message, types.Message) and event.is_channel:
                    receive(snapshot(event.message))
            except Exception as exc:
                if not self.failure.done():
                    self.failure.set_exception(exc)

        async def deleted(event):
            try:
                for msg_id in event.deleted_ids:
                    receive(Post(event.chat_id, msg_id, "delete"))
            except Exception as exc:
                if not self.failure.done():
                    self.failure.set_exception(exc)

        self.client.add_event_handler(message, events.NewMessage())
        self.client.add_event_handler(message, events.MessageEdited())
        self.client.add_event_handler(deleted, events.MessageDeleted())

    async def members(self):
        await self.pace()
        self.member_ids = {d.id async for d in self.client.iter_dialogs() if d.is_channel}

    async def verify_reader(self, settings):
        account = await self.client.get_me()
        if account.bot:
            raise SetupError("Требуется пользовательский аккаунт")
        if settings.reader_phone:
            digits = "".join(c for c in settings.reader_phone.get_secret_value() if c.isdigit())
            if digits != account.phone:
                raise SetupError("Номер в .env отличается от номера активной сессии")
        security = await self.client(functions.account.GetPasswordRequest())
        if not security.has_password:
            raise SetupError("Включите двухэтапную аутентификацию для аккаунта-читателя")

    async def resolve(self, spec, store, join=True):
        await self.pace()
        entity = await self.client.get_entity(spec.ref)
        if not isinstance(entity, types.Channel) or not entity.broadcast:
            raise SetupError("Укажите Telegram-канал. Группы и личные чаты не поддерживаются.")
        peer_id = utils.get_peer_id(entity)
        if entity.left:
            if not join:
                raise SetupError("Для сверки необходим доступ читателя к каналу")
            if isinstance(spec.ref, int):
                raise SetupError("Приватный канал должен быть заранее доступен читателю")
            if len(self.member_ids) >= 500:
                raise SetupError("Достигнут лимит каналов читателя")
            delay = store.reserve_join(datetime.now(UTC).replace(tzinfo=None))
            if delay:
                return None
            await self.pace()
            await self.client(functions.channels.JoinChannelRequest(entity))
        self.member_ids.add(peer_id)
        self.entities[peer_id] = entity
        return Feed(peer_id, entity.username, spec.topic)

    async def history(self, feed, after, since):
        await self.pace()
        async for message in self.client.iter_messages(
            self.entities[feed.id], min_id=after, wait_time=1
        ):
            if message.date < since:
                break
            if isinstance(message, types.Message):
                yield snapshot(message)


async def retry(operation):
    delay = 1
    while True:
        try:
            return await operation()
        except errors.FloodWaitError as exc:
            log.warning("пауза Telegram", seconds=exc.seconds)
            await asyncio.sleep(max(1, exc.seconds))
        except (OSError, TimeoutError, errors.ServerError) as exc:
            log.warning("повтор запроса", reason=type(exc).__name__, seconds=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)
