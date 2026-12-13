"""Online features: the session rules on plain values, and the store on an in-memory Redis."""

from typing import Any

import pytest
from fakeredis import FakeRedis

from resonance_data.streaming.features import (
    HOUR_MS,
    RECENT_TRACKS,
    SESSION_GAP_MS,
    Event,
    FeatureStore,
    advance,
)

T0 = 1_800_000_000_000
MINUTE = 60_000


def event(event_id: str, at: int = T0, event_type: str = "play", **kw: Any) -> Event:
    return Event(
        event_id=event_id,
        event_type=event_type,
        user_id=kw.get("user_id", "u-1"),
        track_id=kw.get("track_id", "fma:2"),
        occurred_ms=at,
        ingested_ms=kw.get("ingested_ms", at),
        kafka_offset=kw.get("kafka_offset", 0),
    )


@pytest.fixture
def redis() -> Any:
    return FakeRedis(decode_responses=True)


@pytest.fixture
def store(redis: Any) -> FeatureStore:
    return FeatureStore(redis)


def test_counts_a_session_whatever_the_order_of_the_batch() -> None:
    state = advance(
        None,
        [
            event("e-3", T0 + 2 * MINUTE, "like", track_id="fma:3"),
            event("e-1", T0, track_id="fma:2"),
            event("e-2", T0 + MINUTE, "skip", track_id="fma:2"),
        ],
    )
    assert state is not None
    assert (state.session_plays, state.session_skips, state.session_likes) == (1, 1, 1)
    assert (state.session_started_ms, state.last_event_ms) == (T0, T0 + 2 * MINUTE)
    assert (state.last_track_id, state.recent) == ("fma:3", ("fma:2",))


def test_events_in_the_same_millisecond_keep_the_kafka_order() -> None:
    state = advance(
        None,
        [
            event("a", track_id="fma:3", kafka_offset=12),
            event("b", track_id="fma:1", kafka_offset=10),
            event("c", track_id="fma:2", kafka_offset=11),
        ],
    )
    assert state is not None
    assert state.recent == ("fma:3", "fma:2", "fma:1")


def test_a_new_session_starts_only_after_more_than_the_gap() -> None:
    state = advance(None, [event("e-1"), event("e-2", T0 + SESSION_GAP_MS)])
    assert state is not None
    assert (state.session_plays, state.session_started_ms) == (2, T0)

    later = T0 + 2 * SESSION_GAP_MS + 1
    state = advance(state, [event("e-3", later, track_id="fma:9")])
    assert state is not None
    assert (state.session_plays, state.session_started_ms) == (1, later)
    assert state.recent == ("fma:9", "fma:2", "fma:2")  # recent tracks outlive the session


def test_a_late_event_counts_in_the_current_session_only() -> None:
    state = advance(None, [event("e-1"), event("e-2", T0 + 10 * MINUTE, track_id="fma:5")])
    late = advance(state, [event("e-3", T0 + MINUTE, track_id="fma:7")])
    assert late is not None
    assert late.session_plays == 3
    assert (late.last_event_ms, late.last_track_id) == (T0 + 10 * MINUTE, "fma:5")
    assert late.recent == ("fma:5", "fma:2")

    assert advance(late, [event("e-4", T0 - 3 * HOUR_MS)]) == late


def test_a_client_clock_that_runs_ahead_does_not_make_later_events_late() -> None:
    state = advance(
        None,
        [
            event("e-1", T0 + 5 * MINUTE, ingested_ms=T0),
            event("e-2", T0 + MINUTE, track_id="fma:8"),
        ],
    )
    assert state is not None
    assert (state.last_event_ms, state.last_track_id) == (T0 + MINUTE, "fma:8")


def test_a_search_extends_the_session_without_touching_the_tracks() -> None:
    state = advance(None, [event("e-1"), event("e-2", T0 + MINUTE, "search", track_id=None)])
    assert state is not None
    assert (state.last_event_ms, state.last_track_id) == (T0 + MINUTE, "fma:2")


def test_store_writes_the_documented_keys(store: FeatureStore, redis: Any) -> None:
    assert store.update([event("e-1", ingested_ms=T0 + 100)], now_ms=T0 + 1100) == 1
    assert redis.hgetall("feat:user:u-1") == {
        "session_id": f"u-1-{T0}",
        "session_started_at": str(T0),
        "session_plays": "1",
        "session_skips": "0",
        "session_likes": "0",
        "last_event_at": str(T0),
        "last_track_id": "fma:2",
        "updated_at": str(T0 + 1100),
        "last_latency_ms": "1000",
    }
    assert redis.lrange("feat:recent:u-1", 0, -1) == ["fma:2"]
    assert redis.zscore("feat:plays_1h:u-1", "e-1") == float(T0)
    assert 0 < redis.ttl("seen:e-1") <= 24 * 60 * 60


def test_a_replayed_batch_changes_nothing(store: FeatureStore, redis: Any) -> None:
    batch = [event("e-1"), event("e-2", T0 + MINUTE, "like")]
    assert store.update(batch, now_ms=T0 + MINUTE) == 2
    before = redis.hgetall("feat:user:u-1")
    assert store.update(batch, now_ms=T0 + 5 * MINUTE) == 0
    assert redis.hgetall("feat:user:u-1") == before
    # A batch that overlaps applies only what is new.
    assert store.update([*batch, event("e-3", T0 + 2 * MINUTE)], now_ms=T0 + 5 * MINUTE) == 1
    assert redis.hget("feat:user:u-1", "session_plays") == "2"


def test_state_carries_over_batches_per_user(store: FeatureStore, redis: Any) -> None:
    store.update([event("e-1"), event("e-2", user_id="u-2")], now_ms=T0)
    store.update([event("e-3", T0 + MINUTE)], now_ms=T0 + MINUTE)
    assert redis.hget("feat:user:u-1", "session_plays") == "2"
    assert redis.hget("feat:user:u-2", "session_plays") == "1"


def test_keeps_the_last_20_tracks_and_the_last_hour(store: FeatureStore, redis: Any) -> None:
    plays = [event(f"e-{i}", T0 + i * MINUTE, track_id=f"fma:{i}") for i in range(25)]
    store.update(plays, now_ms=T0 + 24 * MINUTE)
    recent = redis.lrange("feat:recent:u-1", 0, -1)
    assert len(recent) == RECENT_TRACKS
    assert (recent[0], recent[-1]) == ("fma:24", "fma:5")
    assert redis.zcard("feat:plays_1h:u-1") == 25

    now = T0 + HOUR_MS + 10 * MINUTE  # plays 0 to 10 are an hour old or more
    store.update([event("e-x", now, "like")], now_ms=now)
    assert redis.zcard("feat:plays_1h:u-1") == 14


def test_user_ids_cannot_collide_with_other_keys(store: FeatureStore, redis: Any) -> None:
    ids = ["u", "u:recent", "recent:u", "plays_1h:u"]
    store.update([event(f"e-{i}", user_id=u) for i, u in enumerate(ids)], now_ms=T0)
    assert [redis.hget(f"feat:user:{u}", "session_plays") for u in ids] == ["1"] * 4
