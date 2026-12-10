import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from apartment_radar import __main__ as cli
from apartment_radar.sources.preview import Preview


def test_preview_preserves_identity_and_text():
    view = base64.urlsafe_b64encode(json.dumps({"c": -123}).encode()).decode().rstrip("=")
    parser = Preview()
    parser.feed(
        f'<a class="tme_messages_more" href="?before=18"></a>'
        f'<div class="tgme_widget_message" data-post="testflats/18" data-view="{view}">'
        '<div class="tgme_widget_message_text">Сдам &amp; <b>покажу</b><br>студию</div>'
        '<time datetime="2026-01-01T10:00:00+00:00"></time></div>'
    )
    (post,) = parser.messages("testflats")
    assert post.channel_id == -1000000000123 and post.msg_id == parser.before == 18
    assert post.text == "Сдам & покажу\nстудию"
    assert list(parser.messages("another")) == []


def test_login_switches_off_preview(tmp_path, monkeypatch):
    current = SimpleNamespace(
        api_id=None,
        api_hash=None,
        data_dir=tmp_path,
        backfill_days=7,
        channels_file=tmp_path / "channels.yaml",
    )
    current.channels_file.write_text("channels: [{ref: testflats, topic: test}]", encoding="utf-8")
    current.reader_dir = tmp_path
    stopped = []

    async def fallback(*args):
        try:
            current.api_id, current.api_hash = 1, "test"
            (tmp_path / "reader.session").touch()
            await asyncio.Future()
        finally:
            stopped.append(True)

    async def mtproto(*args):
        assert stopped == [True]

    original = asyncio.wait

    async def fast_wait(tasks, timeout):
        return await original(tasks, timeout=0.005)

    monkeypatch.setattr(cli, "Settings", lambda: current)
    monkeypatch.setattr(cli, "replay", Mock())
    monkeypatch.setattr(cli, "reader_authorized", AsyncMock(return_value=True))
    monkeypatch.setattr(cli, "online", AsyncMock(side_effect=mtproto))
    monkeypatch.setattr(cli, "preview", fallback)
    monkeypatch.setattr(asyncio, "wait", fast_wait)
    asyncio.run(cli.collect_auto(current, Mock(), Mock()))
    cli.online.assert_awaited_once()
