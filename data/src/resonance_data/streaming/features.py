"""Online features in Redis, updated from each micro-batch of user events (ADR-0008).

`advance` is the pure part: a user's current state and new events give the new state. `FeatureStore`
reads and writes that state. The keys are read by the feed service (apps/feed/src/feed/features.py)
and documented in docs/phase-2.md:

    feat:user:{id}      hash: the current session and the last event, times in epoch milliseconds
    feat:recent:{id}    list: the last 20 tracks played, newest first
    feat:plays_1h:{id}  sorted set: event ids of plays, scored by time, trimmed to the last hour
    seen:{event_id}     marker with a 24 h TTL: an event that was applied already changes nothing

A replayed micro-batch is a no-op: the markers are written in the same MULTI/EXEC as the state, so a
crash leaves both or neither. The writes set absolute values and never increment, so the client can
also safely retry a transaction whose reply was lost. Only one streaming job may write these keys.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from time import time
from typing import Any

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from redis import Redis
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from redis.retry import Retry

# The same gap as the gold `sessions` mart (dbt var session_gap_minutes).
SESSION_GAP_MS = 30 * 60 * 1000
HOUR_MS = 60 * 60 * 1000
RECENT_TRACKS = 20
SEEN_TTL_S = 24 * 60 * 60
USERS_PER_ROUND_TRIP = 500


@dataclass(frozen=True)
class Event:
    event_id: str
    event_type: str
    user_id: str
    track_id: str | None
    occurred_ms: int
    ingested_ms: int
    # One user's events share a partition, so this is the order in which ingest accepted them.
    kafka_offset: int

    @property
    def at_ms(self) -> int:
        """Client time, but never later than ingest saw the event: a client clock that runs ahead
        would otherwise make every following event look late."""
        return min(self.occurred_ms, self.ingested_ms)


@dataclass(frozen=True)
class State:
    session_started_ms: int
    last_event_ms: int
    session_plays: int = 0
    session_skips: int = 0
    session_likes: int = 0
    last_track_id: str | None = None
    recent: tuple[str, ...] = ()


def advance(state: State | None, events: Iterable[Event]) -> State | None:
    """The state after these events, which may come in any order.

    An event more than 30 minutes after the last one starts a new session. A late event (older than
    the last one) still counts if it belongs to the current session, but it does not change the last
    event or the recent tracks, and one from before the current session is ignored here: the lake
    has it, and a closed session is not reopened online.
    """
    for event in sorted(events, key=lambda e: (e.at_ms, e.kafka_offset)):
        at = event.at_ms
        if state is None or at - state.last_event_ms > SESSION_GAP_MS:
            recent = state.recent if state else ()
            last_track = state.last_track_id if state else None
            state = State(at, at, last_track_id=last_track, recent=recent)
        elif at < state.session_started_ms:
            continue
        if event.event_type == "play":
            state = replace(state, session_plays=state.session_plays + 1)
        elif event.event_type == "skip":
            state = replace(state, session_skips=state.session_skips + 1)
        elif event.event_type == "like":
            state = replace(state, session_likes=state.session_likes + 1)
        if at < state.last_event_ms:
            continue
        state = replace(state, last_event_ms=at)
        if event.track_id is not None:
            state = replace(state, last_track_id=event.track_id)
            if event.event_type == "play":
                state = replace(state, recent=(event.track_id, *state.recent)[:RECENT_TRACKS])
    return state


def user_key(user_id: str) -> str:
    return f"feat:user:{user_id}"


# The kind comes before the id: with feat:user:{id}:recent, a user id ending in ":recent" would name
# another user's list, and writing a hash to it would fail the stream on every retry.
def recent_key(user_id: str) -> str:
    return f"feat:recent:{user_id}"


def plays_key(user_id: str) -> str:
    return f"feat:plays_1h:{user_id}"


def seen_key(event_id: str) -> str:
    return f"seen:{event_id}"


def _load(stored: dict[str, str], recent: list[str]) -> State | None:
    if not stored:
        return None
    return State(
        session_started_ms=int(stored["session_started_at"]),
        last_event_ms=int(stored["last_event_at"]),
        session_plays=int(stored["session_plays"]),
        session_skips=int(stored["session_skips"]),
        session_likes=int(stored["session_likes"]),
        last_track_id=stored["last_track_id"] or None,
        recent=tuple(recent),
    )


def _dump(user_id: str, state: State, latency_ms: int, now_ms: int) -> dict[str, str | int]:
    return {
        "session_id": f"{user_id}-{state.session_started_ms}",
        "session_started_at": state.session_started_ms,
        "session_plays": state.session_plays,
        "session_skips": state.session_skips,
        "session_likes": state.session_likes,
        "last_event_at": state.last_event_ms,
        "last_track_id": state.last_track_id or "",
        "updated_at": now_ms,
        "last_latency_ms": latency_ms,
    }


class FeatureStore:
    def __init__(self, client: Redis) -> None:
        """The client must have decode_responses=True."""
        self._client: Any = client

    @classmethod
    def from_url(cls, url: str) -> "FeatureStore":
        # Rides out a Redis restart. After that the batch fails, and the checkpoint replays it.
        retry = Retry(ExponentialBackoff(cap=5, base=0.5), retries=5)
        return cls(
            Redis.from_url(
                url,
                decode_responses=True,
                socket_timeout=10,
                socket_connect_timeout=5,
                retry=retry,
                retry_on_error=[RedisConnectionError, RedisTimeoutError],
            )
        )

    def update(self, events: Iterable[Event], now_ms: int | None = None) -> int:
        """Applies the events that were not applied before; returns how many."""
        by_user: dict[str, dict[str, Event]] = {}
        for event in events:
            by_user.setdefault(event.user_id, {})[event.event_id] = event
        return sum(
            self._update_users(dict(users), now_ms)
            for users in batched(by_user.items(), USERS_PER_ROUND_TRIP)
        )

    def _update_users(self, users: dict[str, dict[str, Event]], now_ms: int | None) -> int:
        reads = self._client.pipeline(transaction=False)
        for user_id, events in users.items():
            reads.hgetall(user_key(user_id))
            reads.lrange(recent_key(user_id), 0, RECENT_TRACKS - 1)
            reads.mget([seen_key(event_id) for event_id in events])
        replies = reads.execute()

        now = int(time() * 1000) if now_ms is None else now_ms
        applied = 0
        writes = self._client.pipeline(transaction=True)
        for i, (user_id, events) in enumerate(users.items()):
            stored, recent, seen = replies[3 * i : 3 * i + 3]
            new = [e for e, marker in zip(events.values(), seen, strict=True) if marker is None]
            state = advance(_load(stored, recent), new)
            if not new or state is None:
                continue
            self._write(writes, user_id, state, new, now)
            applied += len(new)
        if applied:
            writes.execute()
        return applied

    @staticmethod
    def _write(writes: Any, user_id: str, state: State, new: Sequence[Event], now: int) -> None:
        latency = now - max(e.ingested_ms for e in new)
        writes.hset(user_key(user_id), mapping=_dump(user_id, state, latency, now))
        if state.recent:
            writes.delete(recent_key(user_id))
            writes.rpush(recent_key(user_id), *state.recent)
        plays = {e.event_id: e.at_ms for e in new if e.event_type == "play"}
        if plays:
            writes.zadd(plays_key(user_id), plays)
            writes.expire(plays_key(user_id), HOUR_MS // 1000)
        writes.zremrangebyscore(plays_key(user_id), "-inf", now - HOUR_MS)
        for event in new:
            writes.set(seen_key(event.event_id), 1, ex=SEEN_TTL_S)


def update_from(store: FeatureStore) -> Callable[[DataFrame], None]:
    """Applies a micro-batch of `bronze/events` rows. It is collected to the driver: a batch is at
    most maxOffsetsPerTrigger small rows, normally a handful."""

    def update(batch: DataFrame) -> None:
        rows = batch.select(
            "event_id",
            "event_type",
            "user_id",
            "track_id",
            # As numbers: collect() would turn timestamps into naive datetimes in the local zone.
            F.unix_millis("occurred_at").alias("occurred_ms"),
            F.unix_millis("ingested_at").alias("ingested_ms"),
            "kafka_offset",
        ).collect()
        store.update(Event(**row.asDict()) for row in rows)

    return update
