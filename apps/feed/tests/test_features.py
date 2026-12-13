"""GET /v1/users/{id}/features against an in-memory Redis holding what the streaming job writes."""

from time import time
from typing import Any

import pytest
from fakeredis import FakeRedis, FakeServer
from fastapi.testclient import TestClient

from feed.features import HOUR_MS, SESSION_GAP_MS, RedisFeatures
from feed.main import create_app


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def redis(server: FakeServer) -> Any:
    return FakeRedis(server=server, decode_responses=True)


@pytest.fixture
def client(redis: Any) -> TestClient:
    return TestClient(create_app(RedisFeatures(redis)))


def store_user(redis: Any, user_id: str, last_event_ms: int) -> None:
    """The keys of data/src/resonance_data/streaming/features.py."""
    redis.hset(
        f"feat:user:{user_id}",
        mapping={
            "session_id": f"{user_id}-{last_event_ms - 60_000}",
            "session_started_at": last_event_ms - 60_000,
            "session_plays": 2,
            "session_skips": 1,
            "session_likes": 0,
            "last_event_at": last_event_ms,
            "last_track_id": "fma:3",
            "updated_at": last_event_ms + 1500,
            "last_latency_ms": 1400,
        },
    )
    redis.rpush(f"feat:recent:{user_id}", "fma:3", "fma:2")
    redis.zadd(
        f"feat:plays_1h:{user_id}",
        {"e-1": last_event_ms - 60_000, "e-2": last_event_ms, "e-0": last_event_ms - 2 * HOUR_MS},
    )


def test_returns_the_features_of_a_user(client: TestClient, redis: Any) -> None:
    store_user(redis, "u-1", int(time() * 1000))
    response = client.get("/v1/users/u-1/features")
    assert response.status_code == 200
    body = response.json()
    assert (body["user_id"], body["session_active"]) == ("u-1", True)
    assert (body["session_plays"], body["session_skips"], body["session_likes"]) == (2, 1, 0)
    assert (body["last_track_id"], body["recent_track_ids"]) == ("fma:3", ["fma:3", "fma:2"])
    assert body["plays_1h"] == 2  # e-0 is older than an hour but not trimmed yet
    assert body["last_latency_ms"] == 1400
    assert body["last_event_at"].endswith("Z")


def test_a_session_ends_without_a_new_event(client: TestClient, redis: Any) -> None:
    store_user(redis, "u-1", int(time() * 1000) - SESSION_GAP_MS - 1000)
    assert client.get("/v1/users/u-1/features").json()["session_active"] is False


def test_no_track_yet_is_null(client: TestClient, redis: Any) -> None:
    store_user(redis, "u-1", int(time() * 1000))
    redis.hset("feat:user:u-1", "last_track_id", "")
    assert client.get("/v1/users/u-1/features").json()["last_track_id"] is None


def test_unknown_user_is_404(client: TestClient) -> None:
    assert client.get("/v1/users/nobody/features").status_code == 404


def test_store_down_is_503_and_not_ready(client: TestClient, server: FakeServer) -> None:
    assert client.get("/readyz").status_code == 200
    server.connected = False
    assert client.get("/v1/users/u-1/features").status_code == 503
    assert client.get("/readyz").status_code == 503
    assert client.get("/healthz").status_code == 200


def test_without_a_store_the_service_is_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cluster has no Redis yet: feed must stay ready there."""
    monkeypatch.delenv("REDIS_URL", raising=False)
    client = TestClient(create_app())
    assert client.get("/readyz").status_code == 200
    assert client.get("/v1/users/u-1/features").status_code == 503
