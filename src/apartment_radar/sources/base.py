from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol


@dataclass(frozen=True)
class Feed:
    id: int
    username: str | None
    topic: str


@dataclass(frozen=True)
class Post:
    channel_id: int
    msg_id: int
    kind: Literal["post", "edit", "delete"]
    posted_at: datetime | None = None
    edited_at: datetime | None = None
    text: str = ""
    media: dict = field(default_factory=dict)
    forwarded: dict = field(default_factory=dict)
    photos: tuple[str, ...] = ()


class Source(Protocol):
    def listen(self, receive: Callable[[Post], None]) -> None: ...
    def history(self, feed: Feed, after: int, since: datetime) -> AsyncIterator[Post]: ...
