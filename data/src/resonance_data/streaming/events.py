"""User events from Kafka into the lake: `python -m resonance_data stream events` (ADR-0008).

Two streaming queries read the topic events.user.v1:

- **events**: rows that decode with the schema this job was built with. Duplicates (an event id
  seen again within the watermark) are dropped, and each micro-batch is appended to
  `bronze/events`, partitioned by `event_date`, every 5 seconds. The same batch then updates the
  online features in Redis (features.py).
- **rejected**: rows written with another schema id, without the registry's framing, or that do
  not decode. They are kept raw in `bronze/events_rejected`, so nothing is lost and one bad record
  does not stop the main query.

The watermark is on `ingested_at` (server time), not `occurred_at` (client time): retries and
redeliveries of an event arrive close together in server time, while a client that was offline
sends events with old `occurred_at` that must still reach the lake rather than be dropped as late.

Exactly once into Delta: the checkpoint replays an unfinished micro-batch after a crash, and the
Delta write carries `txnAppId`/`txnVersion` (the batch id), so a replayed batch is skipped.

    KAFKA_BOOTSTRAP       broker list (default kafka:9092)
    SCHEMA_REGISTRY_URL   registry, to look up the id of the job's schema (default http://karapace:8081)
    STREAM_TRIGGER        micro-batch interval (default "5 seconds")
    REDIS_URL             online feature store; without it only the lake is written
"""

import json
import logging
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.avro.functions import from_avro
from pyspark.sql.streaming.query import StreamingQuery

from resonance_data.spark import get_spark, lake_uri
from resonance_data.streaming.features import FeatureStore, update_from

log = logging.getLogger("stream.events")

TOPIC = "events.user.v1"
SUBJECT = f"{TOPIC}-value"
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "schemas" / "events" / "user_event.avsc"
WATERMARK = "10 minutes"
# Bump it to start over from a new, empty checkpoint: the Delta txnAppId changes with it. Reusing
# the app id with a fresh checkpoint would make Delta skip every batch id it has seen already.
CHECKPOINT_VERSION = "v1"
APP_ID = f"stream-events-{CHECKPOINT_VERSION}"


# Confluent wire format: magic byte 0, a 4-byte big-endian schema id, then the Avro body. Columns
# are built in functions: building one needs an active Spark session.
def _magic() -> Column:
    return F.hex(F.substring("value", 1, 1))


def _schema_id() -> Column:
    return F.conv(F.hex(F.substring("value", 2, 4)), 16, 10).cast("int")


def _body() -> Column:
    return F.expr("substring(value, 6)")


def events_table() -> str:
    return lake_uri("bronze", "events")


def rejected_table() -> str:
    return lake_uri("bronze", "events_rejected")


def checkpoint(query: str) -> str:
    return lake_uri("bronze", "_checkpoints", query, CHECKPOINT_VERSION)


def schema_json() -> str:
    return SCHEMA_PATH.read_text()


def registered_id(registry_url: str, schema: str) -> int:
    """The registry's id for this exact schema (POST /subjects/<subject>, Confluent API)."""
    request = urllib.request.Request(
        f"{registry_url.rstrip('/')}/subjects/{SUBJECT}",
        data=json.dumps({"schema": json.dumps(json.loads(schema))}).encode(),
        method="POST",
        headers={"Content-Type": "application/vnd.schemaregistry.v1+json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return int(json.load(response)["id"])


def decode(raw: DataFrame, schema: str, schema_id: int) -> tuple[DataFrame, DataFrame]:
    """Splits Kafka rows (key, value, topic, partition, offset, timestamp) into events and rejects.

    Spark's from_avro reads with the schema it is given as the writer's schema too, so only rows
    written with exactly that schema (its registry id) are decoded; others go to the rejects.
    """
    framed = raw.select(
        "value",
        F.col("partition").alias("kafka_partition"),
        F.col("offset").alias("kafka_offset"),
        F.col("timestamp").alias("kafka_timestamp"),
        _magic().alias("magic"),
        _schema_id().alias("schema_id"),
        from_avro(_body(), schema, {"mode": "PERMISSIVE"}).alias("e"),
    )
    framed_ok = F.coalesce(F.col("magic") == "00", F.lit(False))
    known = F.coalesce(F.col("schema_id") == schema_id, F.lit(False))
    # A malformed body decodes to a null struct, or a struct of nulls in permissive mode.
    decoded = F.col("e").isNotNull() & F.col("e.event_id").isNotNull()
    good: Column = framed_ok & known & decoded

    e = F.col("e")
    events = framed.where(good).select(
        e["event_id"].alias("event_id"),
        e["event_type"].alias("event_type"),
        e["user_id"].alias("user_id"),
        e["track_id"].alias("track_id"),
        e["position_ms"].alias("position_ms"),
        e["occurred_at"].alias("occurred_at"),
        e["ingested_at"].alias("ingested_at"),
        e["client"]["app"].alias("client_app"),
        e["client"]["version"].alias("client_version"),
        F.to_date(e["occurred_at"]).alias("event_date"),
        "kafka_partition",
        "kafka_offset",
        "kafka_timestamp",
        "schema_id",
        # When the row reached the lake; `ingested_at` is when ingest accepted the event.
        F.current_timestamp().alias("_loaded_at"),
    )
    reason = (
        F.when(F.col("value").isNull(), "null value")
        .when(~framed_ok, "not in the registry's wire format")
        .when(~known, F.concat(F.lit("schema id "), F.col("schema_id").cast("string")))
        .otherwise("does not decode")
    )
    rejected = framed.where(~good).select(
        "value",
        "kafka_partition",
        "kafka_offset",
        "kafka_timestamp",
        "schema_id",
        reason.alias("reason"),
        F.current_timestamp().alias("_loaded_at"),
    )
    return events, rejected


def dedupe(events: DataFrame) -> DataFrame:
    return events.withWatermark("ingested_at", WATERMARK).dropDuplicatesWithinWatermark(
        ["event_id"]
    )


def write_batch(
    table: str, update_features: Callable[[DataFrame], None] | None = None
) -> Callable[[DataFrame, int], None]:
    """The foreachBatch function: an idempotent Delta append of one micro-batch, then the online
    features. On a replayed batch Delta skips the append, but the features are still updated: the
    crash may have come between the two. The feature store skips the events it has seen."""

    def write(batch: DataFrame, batch_id: int) -> None:
        # Two actions read the batch; without this each would run the query again from Kafka.
        batch.persist()
        try:
            (
                batch.write.format("delta")
                .mode("append")
                .partitionBy("event_date")
                .option("txnAppId", APP_ID)
                .option("txnVersion", batch_id)
                .save(table)
            )
            if update_features:
                update_features(batch)
        finally:
            batch.unpersist()

    return write


def start_events(
    events: DataFrame,
    table: str,
    checkpoint_dir: str,
    *,
    once: bool,
    trigger: str,
    update_features: Callable[[DataFrame], None] | None = None,
) -> StreamingQuery:
    writer = (
        dedupe(events)
        .writeStream.queryName("events")
        .foreachBatch(write_batch(table, update_features))
        .option("checkpointLocation", checkpoint_dir)
    )
    writer = writer.trigger(availableNow=True) if once else writer.trigger(processingTime=trigger)
    return writer.start()


def start_rejected(
    rejected: DataFrame, table: str, checkpoint_dir: str, *, once: bool, trigger: str
) -> StreamingQuery:
    writer = (
        rejected.writeStream.queryName("events_rejected")
        .format("delta")
        .outputMode("append")
        .option("checkpointLocation", checkpoint_dir)
    )
    writer = writer.trigger(availableNow=True) if once else writer.trigger(processingTime=trigger)
    return writer.start(table)


def read_kafka(spark: SparkSession, bootstrap: str) -> DataFrame:
    return (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", bootstrap)
        .option("subscribe", TOPIC)
        .option("startingOffsets", "earliest")
        .option("maxOffsetsPerTrigger", 50_000)
        # After more than the topic's retention (7 days) down, the oldest offsets are gone;
        # carry on from the earliest that exist instead of failing.
        .option("failOnDataLoss", "false")
        .load()
    )


def configure(spark: SparkSession) -> None:
    # RocksDB keeps the dedup state off the JVM heap. It must be set before the first start
    # from a checkpoint and then stays with it.
    spark.conf.set(
        "spark.sql.streaming.stateStore.providerClass",
        "org.apache.spark.sql.execution.streaming.state.RocksDBStateStoreProvider",
    )


def summary(query: StreamingQuery) -> dict[str, object]:
    progress: dict[str, Any] = query.lastProgress or {}
    return {
        "query": query.name,
        "batch": progress.get("batchId"),
        "rows": progress.get("numInputRows"),
        "rows_per_s": progress.get("processedRowsPerSecond"),
        "duration_ms": (progress.get("durationMs") or {}).get("triggerExecution"),
        "watermark": (progress.get("eventTime") or {}).get("watermark"),
    }


def run(*, once: bool) -> int:
    """Starts both queries; with once=True processes what is in the topic and stops."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    bootstrap = os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")
    registry = os.environ.get("SCHEMA_REGISTRY_URL", "http://karapace:8081")
    trigger = os.environ.get("STREAM_TRIGGER", "5 seconds")

    schema = schema_json()
    schema_id = registered_id(registry, schema)
    spark = get_spark("stream-events")
    configure(spark)
    events, rejected = decode(read_kafka(spark, bootstrap), schema, schema_id)
    redis_url = os.environ.get("REDIS_URL")
    queries = [
        start_events(
            events,
            events_table(),
            checkpoint("events"),
            once=once,
            trigger=trigger,
            update_features=update_from(FeatureStore.from_url(redis_url)) if redis_url else None,
        ),
        start_rejected(
            rejected, rejected_table(), checkpoint("events_rejected"), once=once, trigger=trigger
        ),
    ]
    log.info(
        "started: topic %s, schema id %s, trigger %s, online features %s",
        TOPIC,
        schema_id,
        trigger,
        "on" if redis_url else "off (REDIS_URL is not set)",
    )

    if once:
        for query in queries:
            query.awaitTermination()
            log.info("finished %s", json.dumps(summary(query)))
        return 0
    # Runs until a query fails; the container's restart policy then starts it again from the
    # checkpoint. A progress line per query every minute shows it is alive.
    while not spark.streams.awaitAnyTermination(60):
        for query in queries:
            log.info("progress %s", json.dumps(summary(query)))
    for query in queries:
        if error := query.exception():
            log.error("query %s failed: %s", query.name, error)
    return 1
