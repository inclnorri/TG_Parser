import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from statistics import median

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert

from ..settings import BotSettings, ChannelSpec
from ..storage.catalog import catalog, setting, upsert
from ..storage.models import (
    channels,
    daily,
    edits,
    excluded,
    hidden,
    listing_events,
    listings,
    observations,
    personal,
    pushes,
    raw,
    reasons,
    shown,
    user_criteria,
)
from .criteria import SORTS, STOP_WORDS, blocked, evaluate, registry, room_group

PAGE_SIZE = 5


def now():
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass
class Card:
    id: int
    values: dict
    text: str
    channel: str
    posted: datetime
    url: str

    mode: str = "long"
    gaps: list = field(default_factory=list)
    personal: dict = field(default_factory=dict)
    removed: bool = False
    stale: bool = False
    cheap: bool = False
    photos: list = field(default_factory=list)
    channel_id: int = 0
    msg_id: int = 0

    @property
    def cursor(self):
        return [self.posted.isoformat(), self.id]


def candidates(uid, target=None, sources=None, archive=False):
    # Первый raw_id стабилен при правке поста или повторном разборе истории.
    group = (raw.c.channel_id, raw.c.msg_id)
    newest = sa.func.row_number().over(
        partition_by=group,
        order_by=(
            sa.case((raw.c.kind == "delete", 1), else_=0).desc(),
            sa.func.coalesce(raw.c.edited_at, raw.c.posted_at).desc(),
            raw.c.id.desc(),
        ),
    )
    rev = sa.select(
        raw, newest.label("rank"), sa.func.min(raw.c.id).over(partition_by=group).label("stable_id")
    )
    if target is not None:
        rev = rev.where(raw.c.channel_id == target[0], raw.c.msg_id == target[1])
    rev = rev.subquery()
    # Последнее решение парсера может быть исключением из выдачи.
    decisions = []
    for table in (listings, excluded):
        query = sa.select(table.c.raw_id, table.c.parser_version)
        if target is not None:
            query = query.where(
                table.c.raw_id.in_(
                    sa.select(raw.c.id).where(
                        raw.c.channel_id == target[0], raw.c.msg_id == target[1]
                    )
                )
            )
        decisions.append(query)
    versions = sa.union_all(*decisions).subquery()
    numeric = sa.cast(sa.func.substr(versions.c.parser_version, 7), sa.Integer)
    decision = sa.select(
        versions,
        sa.func.row_number()
        .over(partition_by=versions.c.raw_id, order_by=numeric.desc())
        .label("rank"),
    ).subquery()
    already_shown = (
        sa.select(shown.c.listing_id)
        .where(shown.c.user_id == uid, shown.c.listing_id == rev.c.stable_id)
        .exists()
    )
    query = (
        sa.select(
            rev.c.stable_id,
            rev.c.channel_id,
            rev.c.id,
            rev.c.collected_at,
            rev.c.kind,
            observations.c.seen,
            observations.c.tracks_deletion,
            observations.c.photos,
            rev.c.text,
            rev.c.posted_at,
            rev.c.permalink,
            channels.c.username,
            rev.c.msg_id,
            listings.c.fields,
        )
        .select_from(
            rev.join(channels, channels.c.telegram_id == rev.c.channel_id)
            .outerjoin(
                observations,
                sa.and_(
                    observations.c.channel_id == rev.c.channel_id,
                    observations.c.msg_id == rev.c.msg_id,
                ),
            )
            .outerjoin(decision, sa.and_(decision.c.raw_id == rev.c.id, decision.c.rank == 1))
            .outerjoin(
                listings,
                sa.and_(
                    listings.c.raw_id == rev.c.id,
                    listings.c.parser_version == decision.c.parser_version,
                ),
            )
        )
        .where(
            rev.c.rank == 1,
            channels.c.username.is_not(None),
        )
    )
    if not archive:
        query = query.where(
            rev.c.kind != "delete",
            rev.c.posted_at.is_not(None),
            listings.c.fields.is_not(None),
            ~already_shown,
        )
    if sources is not None:
        query = query.where(sa.func.lower(channels.c.username).in_(sources))
    return query.order_by(rev.c.posted_at.desc(), rev.c.stable_id.desc())


class Repository:
    def __init__(self, engine, sources=None, settings=None):
        self.engine = engine
        self.settings = settings or BotSettings(_env_file=None)
        self.sources = (
            None
            if sources is None
            else [
                x if isinstance(x, ChannelSpec) else ChannelSpec(ref=x, topic="аренда")
                for x in sources
            ]
        )

    def register(self, uid, chat):
        with self.engine.begin() as conn:
            if conn.dialect.name == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            key = user_criteria.c.user_id == uid
            if conn.scalar(sa.select(user_criteria.c.user_id).where(key)) is not None:
                conn.execute(
                    user_criteria.update()
                    .where(key, user_criteria.c.is_active.is_(False))
                    .values(is_active=True)
                )
                return
            conn.execute(
                user_criteria.insert().values(
                    user_id=uid, chat_id=chat, criteria_json=None, updated_at=now(), is_active=True
                )
            )

    def active(self, uid, value):
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update()
                .where(user_criteria.c.user_id == uid)
                .values(
                    **({"is_active": True} if value else {"is_active": False, "notify_since": None})
                )
            )

            if not value:
                conn.execute(daily.update().where(daily.c.user_id == uid).values(notify_since=None))

    def mode(self, uid):
        with self.engine.connect() as conn:
            return (
                conn.scalar(sa.select(user_criteria.c.mode).where(user_criteria.c.user_id == uid))
                or "long"
            )

    def switch(self, uid, mode):
        if mode not in ("long", "daily"):
            raise ValueError
        with self.engine.begin() as conn:
            conn.execute(
                user_criteria.update().where(user_criteria.c.user_id == uid).values(mode=mode)
            )
            if mode == "daily":
                conn.execute(
                    insert(daily).values(user_id=uid, updated_at=now()).on_conflict_do_nothing()
                )

    def table(self, uid, mode=None):
        return daily if (mode or self.mode(uid)) == "daily" else user_criteria

    def criteria(self, uid, mode=None):
        return self.profile(uid, mode)[0]

    def profile(self, uid, mode=None):
        table = self.table(uid, mode)
        query = sa.select(
            table.c.criteria_json, user_criteria.c.is_active & table.c.notify_since.is_not(None)
        ).where(table.c.user_id == uid)
        if table is daily:
            query = query.select_from(daily.join(user_criteria))
        with self.engine.connect() as conn:
            return conn.execute(query).tuples().one_or_none() or (None, False)

    def save(self, uid, criteria, enabled=True):
        table = self.table(uid)
        with self.engine.begin() as conn:
            conn.execute(
                table.update()
                .where(table.c.user_id == uid)
                .values(
                    criteria_json=criteria,
                    updated_at=now(),
                    notify_since=now() if criteria is not None and enabled else None,
                    notify_cursor=sa.select(
                        sa.func.coalesce(sa.func.max(listing_events.c.id), 0)
                    ).scalar_subquery(),
                )
            )

    def resume(self, uid):
        criteria, enabled = self.profile(uid)
        if criteria is not None and not enabled:
            self.save(uid, criteria, True)

    def pause(self, uid):
        table = self.table(uid)
        with self.engine.begin() as conn:
            conn.execute(table.update().where(table.c.user_id == uid).values(notify_since=None))

    def subscribers(self):
        rows = []
        with self.engine.connect() as conn:
            for mode, t in (("long", user_criteria), ("daily", daily)):
                query = (
                    sa.select(
                        t.c.user_id,
                        user_criteria.c.chat_id,
                        t.c.notify_cursor,
                        t.c.notify_since,
                        t.c.criteria_json,
                        sa.literal(mode).label("mode"),
                    )
                    .where(
                        user_criteria.c.is_active.is_(True),
                        t.c.notify_since.is_not(None),
                        t.c.notify_cursor
                        < sa.select(sa.func.max(listing_events.c.id)).scalar_subquery(),
                    )
                    .order_by(t.c.user_id)
                )
                if t is daily:
                    query = query.select_from(daily.join(user_criteria))
                rows.extend(conn.execute(query).all())
        return rows

    def events(self, cursor):
        with self.engine.connect() as conn:
            return conn.execute(
                sa.select(listing_events.c.id, raw.c.channel_id, raw.c.msg_id, raw.c.posted_at)
                .select_from(listing_events.join(raw))
                .where(listing_events.c.id > cursor)
                .order_by(listing_events.c.id)
                .limit(25)
            ).all()

    def advance(self, sub, event_id):
        t = self.table(sub.user_id, sub.mode)
        with self.engine.begin() as conn:
            conn.execute(
                t.update()
                .where(
                    t.c.user_id == sub.user_id,
                    t.c.notify_since == sub.notify_since,
                    t.c.notify_cursor < event_id,
                )
                .values(notify_cursor=event_id)
            )

    def subscribed(self, sub):
        t = self.table(sub.user_id, sub.mode)
        with self.engine.connect() as conn:
            return (
                conn.scalar(
                    sa.select(t.c.user_id).where(
                        t.c.user_id == sub.user_id,
                        t.c.notify_since == sub.notify_since,
                    )
                )
                is not None
            )

    def reserve(self, uid, listing_id):
        with self.engine.begin() as conn:
            result = conn.execute(
                insert(shown)
                .on_conflict_do_nothing()
                .values(user_id=uid, listing_id=listing_id, shown_at=now(), status="pending")
            )
            return bool(result.rowcount)

    def delivery(self, uid, listing_id, status):
        key = (shown.c.user_id == uid, shown.c.listing_id == listing_id)
        with self.engine.begin() as conn:
            if status is None:
                conn.execute(shown.delete().where(*key))
            else:
                conn.execute(shown.update().where(*key).values(status=status))

    def catalog(self):
        return catalog(self.engine, self.sources or [])

    def words(self):
        return setting(self.engine, "stop_words", STOP_WORDS)

    def cards(self, uid, target=None, mode=None, archive=False, include_shown=False):
        mode = mode or self.mode(uid)
        entries = self.catalog()
        with self.engine.connect() as conn:
            overrides = dict(conn.execute(sa.select(edits.c.key, edits.c.value)).tuples().all())
            prefs = {
                r.listing_id: dict(r._mapping)
                for r in conn.execute(
                    sa.select(personal).where(personal.c.user_id == uid, personal.c.mode == mode)
                )
            }
            bans = set(
                conn.execute(
                    sa.select(hidden.c.kind, hidden.c.digest).where(hidden.c.user_id == uid)
                )
                .tuples()
                .all()
            )
            for row in conn.execute(
                candidates(None if archive or include_shown else uid, target, archive=archive)
            ):
                if not re.fullmatch(r"[a-zA-Z0-9_]{4,32}", row.username) or row.msg_id < 1:
                    continue
                source = entries.get(row.username.lower()) or entries.get(str(row.channel_id))
                if not archive and (
                    (source and not source[1]) or (not source and self.sources is not None)
                ):
                    continue
                if (
                    archive
                    and uid is not None
                    and target is None
                    and not prefs.get(row.stable_id, {}).get("favorite")
                ):
                    continue
                removed = row.kind == "delete" or not row.fields
                if removed and uid is None:
                    continue
                latest = row
                fields = row.fields
                if removed:
                    latest = conn.execute(
                        sa.select(raw, listings.c.fields)
                        .join(listings)
                        .where(raw.c.channel_id == row.channel_id, raw.c.msg_id == row.msg_id)
                        .order_by(
                            raw.c.id.desc(),
                            sa.cast(
                                sa.func.substr(listings.c.parser_version, 7), sa.Integer
                            ).desc(),
                        )
                    ).first()
                    if not latest:
                        continue
                    fields = latest.fields
                values = {k: v.get("value") for k, v in fields.items() if isinstance(v, dict)}
                segment = values.get("segment") or ("long" if values.get("rental_term") else None)
                if not segment:
                    continue
                if (
                    not archive
                    and source
                    and source[0].segment not in ("mixed", segment)
                    and segment != "unknown"
                ):
                    continue
                if overrides:
                    key = hashlib.sha256(
                        (latest.permalink + "\n" + latest.text).encode()
                    ).hexdigest()
                    changes = overrides.get(key, {})
                    values.update(changes)
                    if "format" in changes:
                        values["rooms"] = None
                    if "base_price" in changes:
                        values["price_from"] = False
                values["segment"] = segment
                if segment == "daily":
                    values["base_price"] = values.get("daily_price")
                    values["price_from"] = values.get("daily_from")
                if segment == "unknown":
                    values["base_price"] = None
                if values.get("handle") == row.username.lower():
                    values["handle"] = None
                card = Card(
                    row.stable_id,
                    values,
                    latest.text,
                    row.username,
                    latest.posted_at,
                    f"https://t.me/{row.username}/{row.msg_id}",
                    mode=mode,
                    personal=prefs.get(row.stable_id, {}),
                    removed=removed,
                    stale=not row.tracks_deletion
                    and (row.seen or row.collected_at)
                    < now() - timedelta(hours=self.settings.stale_hours),
                    photos=row.photos or [],
                    channel_id=row.channel_id,
                    msg_id=row.msg_id,
                )
                if bans.intersection(identities(card)):
                    continue
                yield card

    def decide(self, uid, card, criteria, steps, words):
        reason = None
        if blocked(card.text, words):
            reason = "Стоп-слово"
        elif card.values["segment"] == "unknown":
            return "unclassified"
        elif card.values["segment"] != card.mode:
            reason = "Другой режим"
        else:
            reason, card.gaps = evaluate(card.values, criteria, steps)
        if reason:
            return reason
        return "unknown" if card.gaps else "matches"

    def record(self, uid, mode, decisions):
        if not decisions:
            return
        with self.engine.begin() as conn:
            accepted = []
            rejected = []
            for key, reason in decisions.items():
                if reason in ("matches", "unknown", "unclassified"):
                    accepted.append(key)
                else:
                    rejected.append(dict(user_id=uid, mode=mode, listing_id=key, reason=reason))
            for i in range(0, len(accepted), 500):
                conn.execute(
                    reasons.delete()
                    .filter_by(user_id=uid, mode=mode)
                    .where(reasons.c.listing_id.in_(accepted[i : i + 500]))
                )
            if rejected:
                stmt = insert(reasons)
                conn.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["user_id", "mode", "listing_id"],
                        set_={"reason": stmt.excluded.reason},
                    ),
                    rejected,
                )

    def search(self, uid, criteria, steps, group="matches", cursor=None):
        mode = self.mode(uid)
        words = self.words()
        rows = []
        decisions = {}
        counts = {"unknown": 0, "unclassified": 0}
        for card in self.cards(uid, mode=mode):
            result = self.decide(uid, card, criteria, steps, words)
            decisions[card.id] = result
            if result in counts:
                counts[result] += 1
            if group == result:
                rows.append(card)
        self.record(uid, mode, decisions)

        def order(card):
            v = card.values
            sort = criteria.get("sort")
            newest = -int((card.posted - datetime(1970, 1, 1)).total_seconds() * 1000000)
            price = v.get("base_price")
            if criteria.get("budget") == "Всё включено":
                cost = v.get("utilities_cost")
                price = price + cost if price is not None and cost is not None else None
            value = price if sort == SORTS[1] else v.get("area") if sort == SORTS[2] else newest
            return [
                value is None,
                (-value if sort == SORTS[2] else value) if value is not None else 0,
                newest,
                -card.id,
            ]

        rows.sort(key=order)
        if cursor and isinstance(cursor[0], str):
            rows = [card for card in rows if card.cursor < cursor]
        else:
            rows = [card for card in rows if not cursor or order(card) > cursor]
        batch = rows[:PAGE_SIZE]
        self.mark_prices(batch)
        return batch, len(rows) > PAGE_SIZE, counts, order(batch[-1]) if batch else cursor

    def page(self, uid, criteria, steps, mode, cursor):
        rows, more, counts, _ = self.search(uid, criteria, steps, mode, cursor)
        return rows, more, counts["unknown"]

    def options(self, field):
        return sorted({c.values[field] for c in self.cards(None) if c.values.get(field)})

    def mark_prices(self, batch):
        if not batch:
            return
        cutoff = now() - timedelta(days=self.settings.market_days)
        words = self.words()
        market = [
            c
            for c in self.cards(None)
            if c.posted >= cutoff
            and c.values.get("base_price")
            and not c.values.get("price_from")
            and not blocked(c.text, words)
        ]
        for card in batch:
            v = card.values
            if not v.get("base_price") or not room_group(v) or v.get("price_from"):
                continue
            for key in ("metro", "district"):
                if not v.get(key):
                    continue
                sample = [
                    c.values["base_price"]
                    for c in market
                    if c.id != card.id
                    and v["segment"] == c.values["segment"]
                    and c.values.get(key) == v[key]
                    and (v.get("rooms") or v.get("format"))
                    == (c.values.get("rooms") or c.values.get("format"))
                ]
                if len(sample) >= self.settings.market_min:
                    card.cheap = v["base_price"] < median(sample) * self.settings.market_ratio
                    break

    def personal_card(self, uid, key, mode):
        if mode not in ("long", "daily"):
            return None
        with self.engine.connect() as conn:
            target = conn.execute(
                sa.select(raw.c.channel_id, raw.c.msg_id)
                .join(shown, shown.c.listing_id == raw.c.id)
                .where(
                    raw.c.id == key,
                    shown.c.user_id == uid,
                    shown.c.status.in_(["sent", "uncertain", "pending"]),
                )
            ).first()
        if target is None:
            return None
        return next(
            (
                c
                for c in self.cards(uid, target, mode, archive=True)
                if c.id == key and c.values["segment"] in (mode, "unknown")
            ),
            None,
        )

    def change(self, uid, card, **values):
        with self.engine.begin() as conn:
            upsert(conn, personal, dict(user_id=uid, mode=card.mode, listing_id=card.id), **values)

    def hide(self, uid, card, kind):
        with self.engine.begin() as conn:
            for k, digest in identities(card):
                if k == kind:
                    upsert(conn, hidden, dict(user_id=uid, kind=k, digest=digest))

    def favorites(self, uid, status=None):
        rows = [
            c
            for c in self.cards(uid, archive=True)
            if c.personal.get("favorite") and (status is None or c.personal["status"] == status)
        ]
        words = self.words()
        criteria = self.criteria(uid) or {}
        for c in rows:
            self.decide(uid, c, criteria, registry(c.mode), words)
        return rows

    def allow_export(self, uid):
        with self.engine.begin() as conn:
            t = user_criteria
            return bool(
                conn.execute(
                    t.update()
                    .where(
                        t.c.user_id == uid,
                        sa.or_(
                            t.c.exported_at.is_(None),
                            t.c.exported_at
                            < now() - timedelta(seconds=self.settings.export_seconds),
                        ),
                    )
                    .values(exported_at=now())
                ).rowcount
            )

    def statistics(self, uid):
        with self.engine.connect() as conn:
            stats = {
                name.lower(): [total, 0, total, last]
                for name, total, last in conn.execute(
                    sa.select(
                        channels.c.username,
                        sa.func.count(sa.distinct(raw.c.msg_id)),
                        sa.func.max(raw.c.posted_at),
                    )
                    .select_from(raw.join(channels))
                    .where(channels.c.username.is_not(None), raw.c.posted_at.is_not(None))
                    .group_by(channels.c.username)
                )
            }
        entries = self.catalog()
        criteria = {m: self.criteria(uid, m) or {} for m in ("long", "daily")}
        words = self.words()
        for card in self.cards(None, archive=True):
            if card.removed:
                continue
            m = card.values["segment"]
            if m == "unknown":
                continue
            card.mode = m
            result = self.decide(uid, card, criteria[m], registry(m), words)
            stat = stats[card.channel.lower()]
            info = entries.get(card.channel.lower())
            if result in ("matches", "unknown") and (not info or info[0].segment in ("mixed", m)):
                stat[1] += 1
            if card.values.get("base_price") is not None and (
                room_group(card.values) if m == "long" else card.values.get("guests")
            ):
                stat[2] -= 1
        return stats

    def quota(self, uid, card):
        with self.engine.begin() as conn:
            if conn.scalar(
                sa.select(pushes.c.listing_id).filter_by(user_id=uid, listing_id=card.id)
            ):
                return "skip"
            start = conn.scalar(
                sa.select(sa.func.max(pushes.c.window)).where(pushes.c.user_id == uid)
            )
            if not start or start <= now() - timedelta(seconds=self.settings.push_window):
                start = now()
            sent = conn.scalar(
                sa.select(sa.func.count())
                .select_from(pushes)
                .where(pushes.c.user_id == uid, pushes.c.window == start, pushes.c.state == "card")
            )
            state = "card" if sent < self.settings.push_limit else "extra"
            conn.execute(
                pushes.insert().values(
                    user_id=uid, listing_id=card.id, mode=card.mode, window=start, state=state
                )
            )
            return state

    def retry_push(self, uid, key):
        with self.engine.begin() as conn:
            conn.execute(pushes.delete().filter_by(user_id=uid, listing_id=key))
            conn.execute(shown.delete().filter_by(user_id=uid, listing_id=key))

    def summaries(self):
        with self.engine.connect() as conn:
            due = conn.execute(
                sa.select(pushes).where(
                    pushes.c.state == "extra",
                    pushes.c.window <= now() - timedelta(seconds=self.settings.push_window),
                )
            ).all()
        for uid, start in sorted({(x.user_id, x.window) for x in due}):
            batch = [x for x in due if (x.user_id, x.window) == (uid, start)]
            total = 0
            for mode in {x.mode for x in batch}:
                criteria, enabled = self.profile(uid, mode)
                if not enabled:
                    continue
                ids = {x.listing_id for x in batch if x.mode == mode}
                words = self.words()
                total += sum(
                    1
                    for c in self.cards(uid, mode=mode)
                    if c.id in ids
                    and not c.stale
                    and self.decide(uid, c, criteria, registry(mode), words) == "matches"
                )
            with self.engine.begin() as conn:
                changed = conn.execute(
                    pushes.update()
                    .filter_by(user_id=uid, window=start, state="extra")
                    .values(state="reported")
                ).rowcount
            if total and changed:
                yield uid, total


def identities(card):
    values = [("post", str(card.id)), ("channel", str(card.channel_id))]
    values.extend(("contact", card.values.get(x)) for x in ("phone", "handle"))
    return {(k, hashlib.sha256(v.casefold().encode()).hexdigest()) for k, v in values if v}
