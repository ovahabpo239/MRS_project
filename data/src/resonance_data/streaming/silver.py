"""Silver layer of the user events: `bronze/events` with one row per event id.

`python -m resonance_data events silver` rebuilds the table from all of bronze. The streaming job
drops a duplicate only within its 10-minute watermark, so a client that retries later leaves the
event in bronze twice; here the first copy ingest accepted wins.

Table (under s3a://<bucket>/silver/events/, registered as `silver_events.<table>`):
    events   one row per event, of every type and every client. `event_at` is the time to use: the
             client's `occurred_at`, but never later than `ingested_at`. The online features use
             the same rule (Event.at_ms in features.py), so both order a user's events the same way.

A lake without events (nothing streamed yet, or just rebuilt) gives an empty table, so the gold
marts still build.
"""

from delta.tables import DeltaTable
from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from resonance_data import layers
from resonance_data.spark import lake_uri
from resonance_data.streaming.events import events_table

DATABASE = "silver_events"
KEYS: dict[str, tuple[str, ...]] = {"events": ("event_id",)}

# What the streaming job writes (events.decode); a test compares the two.
BRONZE_DDL = """
    event_id string, event_type string, user_id string, track_id string, position_ms int,
    occurred_at timestamp, ingested_at timestamp, client_app string, client_version string,
    event_date date, kafka_partition int, kafka_offset bigint, kafka_timestamp timestamp,
    schema_id int, _loaded_at timestamp
"""


def silver_path(table: str) -> str:
    return lake_uri("silver", "events", table)


def read_bronze(spark: SparkSession) -> tuple[DataFrame, str]:
    """Bronze as of its current version, and a label for it.

    The version is pinned because the streaming job may append while this runs: the key check, the
    write and the counts must all see the same rows.
    """
    path = events_table()
    if not DeltaTable.isDeltaTable(spark, path):
        return spark.createDataFrame([], BRONZE_DDL), "no bronze table yet"
    latest = DeltaTable.forPath(spark, path).history(1).select("version").first()
    assert latest is not None  # a Delta table has at least one version
    frame = spark.read.format("delta").option("versionAsOf", latest["version"]).load(path)
    return frame, f"bronze version {latest['version']}"


def events(bronze: DataFrame) -> DataFrame:
    """One row per event id: the copy ingest accepted first."""
    first = Window.partitionBy("event_id").orderBy("ingested_at", "kafka_partition", "kafka_offset")
    event_at = F.least("occurred_at", "ingested_at")
    return (
        bronze.withColumn("_n", F.row_number().over(first))
        .where(F.col("_n") == 1)
        .select(
            "event_id",
            "event_type",
            "user_id",
            "track_id",
            "position_ms",
            event_at.alias("event_at"),
            F.to_date(event_at).alias("event_date"),
            "occurred_at",
            "ingested_at",
            "client_app",
            "client_version",
            "kafka_partition",
            "kafka_offset",
            "_loaded_at",
        )
    )


def write(spark: SparkSession) -> dict[str, int]:
    """Rebuilds silver from bronze; returns the rows per table."""
    bronze, label = read_bronze(spark)
    counts = layers.write_silver({"events": events(bronze)}, KEYS, silver_path, "events", label)
    print(f"silver events.events: {bronze.count() - counts['events']} duplicate events dropped")
    return counts


def run_silver(spark: SparkSession) -> dict[str, int]:
    """Rebuilds silver and declares it in the metastore as `silver_events.<table>`."""
    counts = write(spark)
    layers.register(spark, DATABASE, {table: silver_path(table) for table in counts})
    return counts
