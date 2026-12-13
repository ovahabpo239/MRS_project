"""The exit criterion of Phase 2 (spec 10): an event becomes an online feature in under 60 s.

`make stream-e2e` sends events through ingest at a steady rate, polls the feed service until each
one shows in its user's features, and prints the latency. It exits with 1 if an event took 60 s or
more, or never arrived. It uses the public APIs and the standard library only, so it runs on the
host against `make stream-up`. Its events stay in bronze/events, with client_app = 'e2e'.

    INGEST_URL     default http://localhost:5023
    FEED_URL       default http://localhost:5001
    INGEST_TOKEN   sent as a bearer token when set
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from typing import Any

LIMIT_S = 60.0
POLL_S = 0.2


def percentile(values: list[float], share: float) -> float:
    """Nearest-rank percentile: always one of the measured values."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def send(ingest: str, user: str) -> None:
    event = {
        "event_id": str(uuid.uuid4()),
        "event_type": "play",
        "user_id": user,
        "track_id": "fma:2",
        "occurred_at": datetime.now(UTC).isoformat(),
        "client": {"app": "e2e", "version": "1"},
    }
    headers = {"Content-Type": "application/json"}
    if token := os.environ.get("INGEST_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps({"events": [event]}).encode()
    request = urllib.request.Request(f"{ingest}/v1/events", body, headers)
    with urllib.request.urlopen(request, timeout=30):
        pass


def plays(feed: str, user: str) -> int:
    try:
        with urllib.request.urlopen(f"{feed}/v1/users/{user}/features", timeout=10) as response:
            features: dict[str, Any] = json.load(response)
            return int(features["session_plays"])
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return 0
        raise


def measure(ingest: str, feed: str, events: int, users: int, rate: float) -> list[float]:
    """Seconds from sending each event to seeing it; events that never showed up are missing.

    Each user's n-th event has arrived once their session counts n plays, so one request per user
    and round is enough. The latency includes up to one polling round.
    """
    run = uuid.uuid4().hex[:8]
    names = [f"e2e-{run}-{i}" for i in range(users)]
    waiting: dict[str, list[float]] = {name: [] for name in names}
    seen = dict.fromkeys(names, 0)
    latencies: list[float] = []
    sent = 0
    start = time.monotonic()
    last_sent = start
    while sent < events or any(waiting.values()):
        while sent < events and time.monotonic() >= start + sent / rate:
            name = names[sent % users]
            last_sent = time.monotonic()
            send(ingest, name)
            waiting[name].append(last_sent)
            sent += 1
        for name in (name for name, times in waiting.items() if times):
            count = plays(feed, name)
            arrived, seen[name] = count - seen[name], count
            now = time.monotonic()
            latencies += [now - waiting[name].pop(0) for _ in range(arrived)]
        if time.monotonic() - last_sent > 2 * LIMIT_S:
            break
        time.sleep(POLL_S)
    return latencies


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--events", type=int, default=200)
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--rate", type=float, default=5.0, help="events per second (default 5)")
    args = parser.parse_args()
    ingest = os.environ.get("INGEST_URL", "http://localhost:5023").rstrip("/")
    feed = os.environ.get("FEED_URL", "http://localhost:5001").rstrip("/")

    print(f"sending {args.events} events of {args.users} users at {args.rate:g}/s")
    latencies = measure(ingest, feed, args.events, args.users, args.rate)
    missing = args.events - len(latencies)
    if latencies:
        p50, p95, top = (percentile(latencies, share) for share in (0.5, 0.95, 1.0))
        print(f"event to online feature: p50 {p50:.1f} s, p95 {p95:.1f} s, max {top:.1f} s")
    passed = missing == 0 and max(latencies) < LIMIT_S
    print(f"{'PASS' if passed else 'FAIL'}: limit {LIMIT_S:g} s, {missing} events missing")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
