import argparse
import asyncio
import getpass
import json
import logging
import os
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
import structlog
from telethon import errors

from apartment_radar.errors import SetupError

from .acceptance import audit, measure, sample
from .collector import Collector, replay
from .photos import worker
from .review import review
from .settings import BotSettings, Settings, channels
from .sources.base import Feed
from .sources.preview import preview
from .sources.telegram import TelegramSource, retry
from .storage.catalog import enabled_specs
from .storage.models import channels as channel_table
from .storage.repository import Store

log = structlog.get_logger()


class LockBusy(SetupError):
    pass


class ReaderPending(SetupError):
    pass


@contextmanager
def exclusive(directory, filename="reader.lock"):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / filename).open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LockBusy("Каталог данных занят другим процессом") from exc
        yield


async def sign_in(source, settings):
    client = source.client
    if not await client.is_user_authorized():
        if not settings.reader_phone:
            raise SetupError("Заполните READER_PHONE в .env")
        phone = settings.reader_phone.get_secret_value()
        token = await client.send_code_request(phone)
        try:
            await client.sign_in(
                phone, getpass.getpass("Код Telegram: "), phone_code_hash=token.phone_code_hash
            )
        except errors.SessionPasswordNeededError:
            await client.sign_in(password=getpass.getpass("Пароль 2FA: "))
    await retry(lambda: source.verify_reader(settings))
    log.info("сессия читателя готова")


async def collect(source, collector, specs):
    await retry(source.members)
    active = {}
    while True:
        current = enabled_specs(collector.store.engine, specs)
        for ref in active.keys() - {s.ref for s in current}:
            collector.feeds.pop(active.pop(ref).id, None)
        for spec in current:
            feed = active.get(spec.ref)
            first = feed is None
            if first:
                try:
                    feed = await retry(lambda spec=spec: source.resolve(spec, collector.store))
                except (
                    errors.ChannelPrivateError,
                    errors.UsernameNotOccupiedError,
                    errors.UsernameInvalidError,
                    ValueError,
                    SetupError,
                ):
                    log.warning("Канал недоступен", channel=spec.ref)
                    continue
                if feed is None:
                    continue
                collector.register(feed)
                active[spec.ref] = feed
            await retry(lambda feed=feed, first=first: collector.reconcile(feed, full=first))
        await asyncio.sleep(60)


async def with_photos(operation, settings, store, source=None):
    task = asyncio.create_task(worker(settings, store, source))
    try:
        await operation
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def online(settings, store, args):
    source = TelegramSource(settings, collect_updates=args.command == "collect")
    client = source.client
    collector = None
    if args.command == "collect":
        specs = channels(settings.channels_file)
        collector = Collector(source, store, settings.backfill_days)
        # Восстанавливаем фильтр до connect, чтобы принять накопленные события Telethon.
        refs = {s.ref for s in enabled_specs(store.engine, specs)}
        with store.engine.connect() as conn:
            for row in conn.execute(sa.select(channel_table)):
                if row.username in refs or row.telegram_id in refs:
                    collector.feeds[row.telegram_id] = Feed(
                        row.telegram_id, row.username, row.topic
                    )
    task = None
    try:
        await retry(client.connect)
        if args.command == "login":
            await sign_in(source, settings)
            return
        if not await client.is_user_authorized():
            raise ReaderPending("Сначала выполните login для читателя")
        await retry(lambda: source.verify_reader(settings))
        if args.command == "audit":
            until = args.until or datetime.now(UTC)
            if until.tzinfo is None or until > datetime.now(UTC):
                raise SetupError("Укажите прошедшее время с часовым поясом")
            await retry(source.members)
            lost = total = 0
            for index, spec in enumerate(channels(settings.channels_file), start=1):
                feed = await retry(lambda spec=spec: source.resolve(spec, store, join=False))
                count, missing = await retry(lambda feed=feed: audit(source, feed, store, until))
                log.info(
                    "сверка за 24 часа",
                    channel_index=index,
                    until=until.isoformat(),
                    visible=count,
                    missing=len(missing),
                    msg_ids=missing,
                )
                total += count
                lost += len(missing)
            if lost or not total:
                raise SetupError("Гейт сверки не пройден")
            return
        log.info("Источник подключён", source="MTProto")
        replay(store)
        task = asyncio.create_task(
            with_photos(collect(source, collector, specs), settings, store, source)
        )
        done, _ = await asyncio.wait(
            [task, source.failure, client.disconnected], return_when=asyncio.FIRST_COMPLETED
        )
        for future in done:
            future.result()
        raise ConnectionError("Остановлено соединение с Telegram")
    finally:
        try:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        finally:
            await client.disconnect()


async def reader_authorized(settings):
    # Отдельный короткий запрос позволяет продолжать предпросмотр при незавершённом входе.
    source = TelegramSource(settings, collect_updates=False)
    try:
        async with asyncio.timeout(20):
            await source.client.connect()
            return await source.client.is_user_authorized()
    except errors.FloodWaitError as exc:
        await asyncio.sleep(max(1, exc.seconds))
        return False
    except (OSError, errors.ServerError):
        return False
    finally:
        await source.client.disconnect()


async def collect_auto(settings, store, args):
    replay(store)
    specs = channels(settings.channels_file)
    fallback = None
    authorized = False
    try:
        while True:
            current = Settings()
            session = current.reader_dir / "reader.session"
            if current.api_id and current.api_hash and session.is_file():
                try:
                    with exclusive(current.reader_dir):
                        if not authorized:
                            authorized = await reader_authorized(current)
                        if not authorized:
                            raise ReaderPending("Ожидание авторизации")
                        if fallback:
                            fallback.cancel()
                            with suppress(asyncio.CancelledError):
                                await fallback
                            fallback = None
                        await online(current, store, args)
                        return
                except ReaderPending:
                    authorized = False
                except LockBusy:
                    pass
                except ConnectionError:
                    log.warning("Соединение MTProto прервано, переподключение")
                    await asyncio.sleep(5)
                    continue
            if fallback is None:
                log.info("Ожидание авторизации читателя", source="public_preview")
                fallback = asyncio.create_task(
                    with_photos(preview(store, specs, settings.backfill_days), settings, store)
                )
            done, _ = await asyncio.wait([fallback], timeout=30)
            if done:
                fallback.result()
                raise SetupError("Сбор предпросмотра завершился")
    finally:
        if fallback:
            fallback.cancel()
            with suppress(asyncio.CancelledError):
                await fallback


def main():
    os.umask(0o077)
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ]
    )
    parser = argparse.ArgumentParser(description="Сбор объявлений об аренде")
    parser.add_argument(
        "command",
        choices=[
            "login",
            "collect",
            "replay",
            "audit",
            "sample",
            "measure",
            "review",
            "export",
            "bot",
        ],
        nargs="?",
        default="collect",
    )
    parser.add_argument("--until", type=datetime.fromisoformat, help="конец окна сверки, ISO 8601")
    parser.add_argument("--file", type=Path, help="локальная выборка JSONL")
    parser.add_argument("--output", type=Path, help="файл результатов JSONL")
    args = parser.parse_args()
    if args.command == "bot":
        from .bot.runtime import run_bot

        bot_settings = BotSettings()
        with exclusive(bot_settings.data_dir, "bot.lock"):
            asyncio.run(run_bot(bot_settings))
        return
    settings = Settings()
    path = args.file or settings.data_dir / "corpus.jsonl"
    if args.command in {"review", "export"}:
        store = Store(settings.data_dir)
        try:
            output = args.output
            if not output and args.command == "export":
                output = settings.data_dir / "results.jsonl"
            review(store, args.file, output, interactive=args.command == "review")
        finally:
            store.engine.dispose()
        return
    if args.command == "measure":
        print(json.dumps(measure(path), ensure_ascii=False))
        return
    reader_command = args.command in {"login", "audit"}
    directory = settings.reader_dir if reader_command else settings.data_dir
    with exclusive(directory, "reader.lock" if reader_command else "collector.lock"):
        store = Store(settings.data_dir)
        try:
            if args.command == "replay":
                log.info("повторный разбор завершён", processed=replay(store))
            elif args.command == "sample":
                log.info("выборка для разметки", rows=sample(store, path))
            elif args.command == "collect":
                asyncio.run(collect_auto(settings, store, args))
            else:
                asyncio.run(online(settings, store, args))
        finally:
            store.engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Произвольные исключения библиотек могут содержать телефон, текст или параметры SQL.
        reason = str(exc) if isinstance(exc, SetupError) else type(exc).__name__
        log.error("остановка", reason=reason)
        raise SystemExit(1) from None
