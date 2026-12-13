"""The event stream without Kafka: decoding, dedup, late events and the idempotent append.

Kafka-shaped rows (key, value, topic, partition, offset, timestamp) are written as Parquet and read
back as a stream, so the same transformations and sink run as on the topic.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fakeredis import FakeRedis
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.avro.functions import to_avro
from pyspark.sql.types import (
    BinaryType,
    IntegerType,
    LongType,
    StringType,
    StructField,
    StructType,
    TimestampType,
)

from resonance_data.streaming import events as stream
from resonance_data.streaming.features import FeatureStore, update_from

SCHEMA = stream.schema_json()
SCHEMA_ID = 7
NOW = datetime.now(UTC).replace(microsecond=0)

USER_EVENT = StructType(
    [
        StructField("event_id", StringType(), False),
        StructField("event_type", StringType(), False),
        StructField("user_id", StringType(), False),
        StructField("track_id", StringType(), True),
        StructField("position_ms", IntegerType(), True),
        StructField("occurred_at", TimestampType(), False),
        StructField("ingested_at", TimestampType(), False),
        StructField(
            "client",
            StructType(
                [
                    StructField("app", StringType(), False),
                    StructField("version", StringType(), False),
                ]
            ),
            False,
        ),
    ]
)

KAFKA = StructType(
    [
        StructField("key", BinaryType()),
        StructField("value", BinaryType()),
        StructField("topic", StringType()),
        StructField("partition", IntegerType()),
        StructField("offset", LongType()),
        StructField("timestamp", TimestampType()),
    ]
)


def event(
    event_id: str, *, occurred_at: datetime = NOW, ingested_at: datetime = NOW, **kw: Any
) -> tuple[Any, ...]:
    return (
        event_id,
        kw.get("event_type", "play"),
        "u-1",
        kw.get("track_id", "fma:2"),
        kw.get("position_ms"),
        occurred_at,
        ingested_at,
        ("web", "0.1.0"),
    )


def framed(
    spark: SparkSession, rows: list[tuple[Any, ...]], schema_id: int = SCHEMA_ID
) -> list[bytes | None]:
    """Avro bodies with the registry's header: magic byte 0 and a 4-byte schema id."""
    frame = spark.createDataFrame(rows, USER_EVENT)
    bodies = frame.select(to_avro(F.struct(*frame.columns), SCHEMA).alias("body")).collect()
    header = b"\x00" + schema_id.to_bytes(4, "big")
    return [header + bytes(row.body) for row in bodies]


def kafka_rows(spark: SparkSession, values: list[bytes | None], first_offset: int = 0) -> DataFrame:
    rows = [
        (b"u-1", value, stream.TOPIC, 0, first_offset + i, NOW) for i, value in enumerate(values)
    ]
    return spark.createDataFrame(rows, KAFKA)


def test_decode_keeps_good_rows_and_rejects_the_rest(spark: SparkSession) -> None:
    good = framed(spark, [event("e-1", event_type="skip", position_ms=4200)])
    newer_schema = framed(spark, [event("e-2")], schema_id=8)
    unframed: list[bytes | None] = [b'{"event_id": "e-3"}']
    undecodable: list[bytes | None] = [b"\x00" + SCHEMA_ID.to_bytes(4, "big") + b"\xff\xff\xff"]
    values = good + newer_schema + unframed + undecodable + [None]

    events, rejected = stream.decode(kafka_rows(spark, values), SCHEMA, SCHEMA_ID)

    (row,) = events.collect()
    assert (row.event_id, row.event_type, row.position_ms) == ("e-1", "skip", 4200)
    assert (row.client_app, row.schema_id, row.kafka_offset) == ("web", SCHEMA_ID, 0)
    assert row.occurred_at.replace(tzinfo=UTC) == NOW
    assert row.event_date == NOW.date()
    reasons = sorted(r.reason for r in rejected.collect())
    assert reasons == sorted(
        ["schema id 8", "not in the registry's wire format", "does not decode", "null value"]
    )


def run_once(spark: SparkSession, source: Path) -> None:
    raw = spark.readStream.schema(KAFKA).parquet(str(source))
    events, _ = stream.decode(raw, SCHEMA, SCHEMA_ID)
    query = stream.start_events(
        events, stream.events_table(), stream.checkpoint("events"), once=True, trigger="1 second"
    )
    query.awaitTermination()
    assert query.exception() is None


def stored_ids(spark: SparkSession) -> list[str]:
    table = spark.read.format("delta").load(stream.events_table())
    return sorted(r.event_id for r in table.select("event_id").collect())


def test_stream_drops_duplicates_and_keeps_late_events(
    spark: SparkSession, local_lake: Path, tmp_path: Path
) -> None:
    source = tmp_path / "topic"
    three_days_ago = NOW - timedelta(days=3)
    first = framed(
        spark,
        [
            event("e-1"),
            event("e-1", ingested_at=NOW + timedelta(seconds=2)),  # ingest retried the batch
            event("e-2", occurred_at=three_days_ago),  # sent by a client that was offline
        ],
    )
    kafka_rows(spark, first).write.parquet(str(source / "part=1"))
    run_once(spark, source)
    assert stored_ids(spark) == ["e-1", "e-2"]
    dates = spark.read.format("delta").load(stream.events_table()).select("event_date").collect()
    assert three_days_ago.date() in {r.event_date for r in dates}

    # A redelivery after the restart is still caught: the dedup state is in the checkpoint.
    second = framed(spark, [event("e-1", ingested_at=NOW + timedelta(minutes=1)), event("e-3")])
    kafka_rows(spark, second, first_offset=3).write.parquet(str(source / "part=2"))
    run_once(spark, source)
    assert stored_ids(spark) == ["e-1", "e-2", "e-3"]


def test_a_replayed_batch_is_written_once(spark: SparkSession, local_lake: Path) -> None:
    events, _ = stream.decode(
        kafka_rows(spark, framed(spark, [event("e-1"), event("e-2")])), SCHEMA, SCHEMA_ID
    )
    write = stream.write_batch(stream.events_table())
    write(events, 0)
    write(events, 0)  # the checkpoint replays batch 0 after a crash
    assert len(stored_ids(spark)) == 2
    write(events, 1)  # a new batch id is a new write
    assert len(stored_ids(spark)) == 4


def test_features_survive_a_crash_after_the_delta_append(
    spark: SparkSession, local_lake: Path
) -> None:
    events, _ = stream.decode(
        kafka_rows(spark, framed(spark, [event("e-1"), event("e-2", event_type="like")])),
        SCHEMA,
        SCHEMA_ID,
    )
    redis: Any = FakeRedis(decode_responses=True)

    def crash(_: DataFrame) -> None:
        raise ConnectionError("redis is down")

    with pytest.raises(ConnectionError):
        stream.write_batch(stream.events_table(), crash)(events, 0)

    write = stream.write_batch(stream.events_table(), update_from(FeatureStore(redis)))
    write(events, 0)  # Delta skips the batch it has; the features are still missing
    write(events, 0)  # and another replay changes nothing
    assert stored_ids(spark) == ["e-1", "e-2"]
    features = redis.hgetall("feat:user:u-1")
    assert (features["session_plays"], features["session_likes"]) == ("1", "1")
    assert int(features["last_event_at"]) == int(NOW.timestamp() * 1000)
