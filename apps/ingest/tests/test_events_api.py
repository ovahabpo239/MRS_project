import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ingest.events import EventIn
from ingest.main import create_app
from ingest.publisher import PublishError


class FakePublisher:
    def __init__(self, *, fail: bool = False, is_ready: bool = True) -> None:
        self.published: list[EventIn] = []
        self.fail = fail
        self.is_ready = is_ready

    def publish(self, events: Sequence[EventIn], ingested_at: datetime) -> None:
        if self.fail:
            raise PublishError("broker down")
        self.published.extend(events)

    def ready(self) -> bool:
        return self.is_ready

    def close(self) -> None:
        pass


def event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "event_id": str(uuid4()),
        "event_type": "play",
        "user_id": "u-1",
        "track_id": "fma:2",
        "occurred_at": datetime.now(UTC).isoformat(),
        "client": {"app": "web", "version": "0.1.0"},
    }
    return base | overrides


@pytest.fixture
def publisher() -> FakePublisher:
    return FakePublisher()


@pytest.fixture
def client(publisher: FakePublisher) -> TestClient:
    return TestClient(create_app(publisher))


def test_accepts_a_batch_and_publishes_every_event(
    client: TestClient, publisher: FakePublisher
) -> None:
    batch = [event(), event(event_type="skip", position_ms=12_000), event(event_type="like")]
    response = client.post("/v1/events", json={"events": batch})
    assert response.status_code == 202
    assert response.json() == {"accepted": 3}
    assert [e.event_type for e in publisher.published] == ["play", "skip", "like"]


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"track_id": None}, "a play event needs a track_id"),
        ({"event_type": "pause"}, "event_type"),
        ({"occurred_at": "2026-12-11T10:00:00"}, "timezone"),
        ({"occurred_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}, "future"),
        ({"occurred_at": (datetime.now(UTC) - timedelta(days=8)).isoformat()}, "older than 7"),
        ({"position_ms": -1}, "greater than or equal to 0"),
        ({"event_id": "not-a-uuid"}, "UUID"),
        ({"user_id": ""}, "at least 1 character"),
        ({"admin": True}, "Extra inputs"),
    ],
)
def test_rejects_invalid_events(
    client: TestClient, publisher: FakePublisher, overrides: dict[str, Any], reason: str
) -> None:
    response = client.post("/v1/events", json={"events": [event(), event(**overrides)]})
    assert response.status_code == 422
    assert reason in json.dumps(response.json())
    assert publisher.published == []  # the whole batch is refused


def test_search_needs_no_track(client: TestClient) -> None:
    body = {"events": [event(event_type="search", track_id=None)]}
    assert client.post("/v1/events", json=body).status_code == 202


@pytest.mark.parametrize("size", [0, 101])
def test_batch_size_is_1_to_100(client: TestClient, size: int) -> None:
    response = client.post("/v1/events", json={"events": [event() for _ in range(size)]})
    assert response.status_code == 422


def test_answers_503_when_the_broker_does_not_acknowledge() -> None:
    client = TestClient(create_app(FakePublisher(fail=True)))
    response = client.post("/v1/events", json={"events": [event()]})
    assert response.status_code == 503


def test_requires_the_bearer_token_when_one_is_set(
    monkeypatch: pytest.MonkeyPatch, publisher: FakePublisher
) -> None:
    monkeypatch.setenv("INGEST_TOKEN", "s3cret")
    client = TestClient(create_app(publisher))
    body = {"events": [event()]}
    assert client.post("/v1/events", json=body).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert client.post("/v1/events", json=body, headers=wrong).status_code == 401
    right = {"Authorization": "Bearer s3cret"}
    assert client.post("/v1/events", json=body, headers=right).status_code == 202


def test_an_empty_token_means_no_token(
    monkeypatch: pytest.MonkeyPatch, publisher: FakePublisher
) -> None:
    monkeypatch.setenv("INGEST_TOKEN", "")
    client = TestClient(create_app(publisher))
    assert client.post("/v1/events", json={"events": [event()]}).status_code == 202


@pytest.mark.parametrize(("is_ready", "code"), [(True, 200), (False, 503)])
def test_readyz_follows_the_publisher(is_ready: bool, code: int) -> None:
    client = TestClient(create_app(FakePublisher(is_ready=is_ready)))
    assert client.get("/readyz").status_code == code
    assert client.get("/healthz").status_code == 200


def test_openapi_snapshot_is_current(client: TestClient) -> None:
    """Fails when the API changed without re-running `make -f ops.mk openapi`."""
    snapshot = Path(__file__).parents[1] / "openapi.json"
    assert json.loads(snapshot.read_text()) == client.get("/openapi.json").json()
