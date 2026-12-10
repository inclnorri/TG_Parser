import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from telethon import errors, types, utils

from apartment_radar.sources.base import Feed
from apartment_radar.sources.telegram import TelegramSource, retry, snapshot


def test_snapshot_matches_history_and_update():
    now = datetime.now(UTC)
    photo = types.PhotoEmpty(id=345)
    message = types.Message(
        id=7,
        peer_id=types.PeerChannel(123),
        date=now,
        edit_date=now,
        message="Обновлено",
        grouped_id=88,
        media=types.MessageMediaPhoto(photo=photo),
        fwd_from=types.MessageFwdHeader(date=now, from_id=types.PeerChannel(777), channel_post=33),
    )
    post = snapshot(message)
    assert post.msg_id == 7 and post.kind == "edit" and post.channel_id == -1000000000123
    assert post.media["grouped_id"] == 88
    assert post.forwarded == {"channel_id": -1000000000777, "msg_id": 33}


def test_flood_and_network_retries(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    rpc = AsyncMock(
        side_effect=[
            errors.FloodWaitError(request=None, capture=29),
            OSError(),
            OSError(),
            "готово",
        ]
    )
    assert asyncio.run(retry(rpc)) == "готово"
    assert [call.args[0] for call in sleep.await_args_list] == [29, 1, 2]


def test_join_only_when_allowed():
    async def run():
        source = object.__new__(TelegramSource)
        source.entities, source.member_ids = {}, set()
        entity = types.Channel(
            id=123,
            title="тест",
            photo=types.ChatPhotoEmpty(),
            date=datetime.now(UTC),
            broadcast=True,
            left=True,
            username="example",
        )
        source.client = AsyncMock()
        source.client.get_entity.return_value = entity
        source.pace = AsyncMock()
        store = Mock()
        spec = SimpleNamespace(ref="example", topic="агрегатор")
        store.reserve_join.return_value = 240
        assert await source.resolve(spec, store) is None
        source.client.assert_not_awaited()
        store.reserve_join.return_value = 0
        assert await source.resolve(spec, store) == Feed(
            utils.get_peer_id(entity), "example", "агрегатор"
        )
        source.client.assert_awaited_once()
        entity.left = False
        await source.resolve(spec, store)
        source.client.assert_awaited_once()

    asyncio.run(run())
