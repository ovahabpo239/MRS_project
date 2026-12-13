"""A handful of synthetic rows for `bronze/events`, shaped as the streaming job writes them.

For CI and demos, where no Kafka runs: `make data-events SOURCE=sample`. The track ids are those of
the FMA sample, so the gold join is exercised. The rows cover what silver and gold must handle: an
event stored twice, a client clock that runs ahead, an unknown track, an event without a track and
a test client. Users and times are invented.

Unlike the other samples this one has no batch of its own to leave out later, so it is written only
when the table does not exist: it never mixes into streamed events.
"""

from datetime import UTC, datetime, timedelta

from delta.tables import DeltaTable
from pyspark.sql import SparkSession

from resonance_data.streaming.events import events_table
from resonance_data.streaming.silver import BRONZE_DDL

START = datetime(2026, 1, 5, 20, 0, tzinfo=UTC)


def at(seconds: int) -> datetime:
    return START + timedelta(seconds=seconds)


def row(
    event_id: str,
    event_type: str,
    user_id: str,
    track_id: str | None,
    offset: int,
    *,
    occurred_s: int,
    ingested_s: int | None = None,
    position_ms: int | None = None,
    app: str = "web",
) -> tuple[object, ...]:
    """A row in BRONZE_DDL order; ingest accepts an event one second after it happened."""
    occurred = at(occurred_s)
    ingested = at(occurred_s + 1 if ingested_s is None else ingested_s)
    return (
        event_id,
        event_type,
        user_id,
        track_id,
        position_ms,
        occurred,
        ingested,
        app,
        "0.1.0",
        occurred.date(),
        0,
        offset,
        ingested,
        1,
        ingested + timedelta(seconds=5),
    )


ROWS = [
    row("s-1", "play", "u-1", "fma:2", 0, occurred_s=0),
    row("s-2", "skip", "u-1", "fma:2", 1, occurred_s=30, position_ms=30_000),
    row("s-3", "play", "u-1", "fma:10", 2, occurred_s=31),
    row("s-4", "like", "u-1", "fma:10", 3, occurred_s=60, position_ms=29_000),
    # The same like, sent again 20 minutes later: past the watermark, so it reached bronze twice.
    row("s-4", "like", "u-1", "fma:10", 4, occurred_s=60, ingested_s=1260, position_ms=29_000),
    # The client's clock is 90 seconds ahead of the server.
    row("s-5", "play", "u-2", "fma:20", 5, occurred_s=190, ingested_s=100),
    row("s-6", "play", "u-2", "fma:999999", 6, occurred_s=200),  # not in the catalog
    row("s-7", "search", "u-2", None, 7, occurred_s=210),
    row("s-8", "play", "e2e-1", "fma:2", 8, occurred_s=220, app="e2e"),
]


def write_sample(spark: SparkSession) -> bool:
    """Creates bronze/events with the sample rows; False when the table is already there."""
    path = events_table()
    if DeltaTable.isDeltaTable(spark, path):
        return False
    frame = spark.createDataFrame(ROWS, BRONZE_DDL)
    frame.write.format("delta").partitionBy("event_date").save(path)
    return True
