"""Reads a user's online features from Redis.

The streaming job writes them (data/src/resonance_data/streaming/features.py, which documents the
keys); this service only reads. docs/phase-2.md holds the contract between the two.
"""

import os
from datetime import UTC, datetime
from time import time
from typing import Any, Protocol

from pydantic import BaseModel, Field
from redis import Redis
from redis.exceptions import RedisError

SESSION_GAP_MS = 30 * 60 * 1000
HOUR_MS = 60 * 60 * 1000


class FeatureStoreError(Exception):
    """The store did not answer."""


class UserFeatures(BaseModel):
    user_id: str
    session_id: str
    session_started_at: datetime
    session_active: bool = Field(
        description="False once 30 minutes have passed since the last event: the next event "
        "starts a new session, and the session_* values describe the one that ended."
    )
    session_plays: int
    session_skips: int
    session_likes: int
    last_event_at: datetime
    last_track_id: str | None
    recent_track_ids: list[str] = Field(description="The last 20 tracks played, newest first.")
    plays_1h: int = Field(description="Plays in the last 60 minutes.")
    updated_at: datetime
    last_latency_ms: int = Field(
        description="From ingest accepting the newest event to its features being written."
    )


class FeatureReader(Protocol):
    def get(self, user_id: str) -> UserFeatures | None: ...

    def ready(self) -> bool: ...

    def close(self) -> None: ...


def _time(millis: str) -> datetime:
    return datetime.fromtimestamp(int(millis) / 1000, UTC)


class RedisFeatures:
    def __init__(self, client: Redis) -> None:
        """The client must have decode_responses=True."""
        self._client: Any = client

    @classmethod
    def from_env(cls) -> "RedisFeatures | None":
        """None when REDIS_URL is not set: the service then runs without online features."""
        url = os.environ.get("REDIS_URL")
        if not url:
            return None
        # Short timeouts: the feed has a 300 ms budget, so a slow store must fail, not block.
        return cls(
            Redis.from_url(
                url, decode_responses=True, socket_timeout=1.0, socket_connect_timeout=1.0
            )
        )

    def get(self, user_id: str) -> UserFeatures | None:
        now = int(time() * 1000)
        # One transaction, so the parts belong to the same update.
        pipe = self._client.pipeline(transaction=True)
        pipe.hgetall(f"feat:user:{user_id}")
        pipe.lrange(f"feat:recent:{user_id}", 0, -1)
        # Counted at read time: the set is only trimmed when the user does something.
        pipe.zcount(f"feat:plays_1h:{user_id}", now - HOUR_MS, "+inf")
        try:
            stored, recent, plays_1h = pipe.execute()
        except RedisError as error:
            raise FeatureStoreError(str(error)) from error
        if not stored:
            return None
        return UserFeatures(
            user_id=user_id,
            session_id=stored["session_id"],
            session_started_at=_time(stored["session_started_at"]),
            session_active=now - int(stored["last_event_at"]) <= SESSION_GAP_MS,
            session_plays=int(stored["session_plays"]),
            session_skips=int(stored["session_skips"]),
            session_likes=int(stored["session_likes"]),
            last_event_at=_time(stored["last_event_at"]),
            last_track_id=stored["last_track_id"] or None,
            recent_track_ids=recent,
            plays_1h=plays_1h,
            updated_at=_time(stored["updated_at"]),
            last_latency_ms=int(stored["last_latency_ms"]),
        )

    def ready(self) -> bool:
        try:
            return bool(self._client.ping())
        except RedisError:
            return False

    def close(self) -> None:
        self._client.close()
