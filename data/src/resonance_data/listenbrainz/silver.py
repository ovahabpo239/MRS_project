"""Silver layer: every ListenBrainz listen loaded so far, cleaned and deduplicated.

Each daily dump adds the listens submitted that day, so silver is rebuilt from all bronze batches
rather than one (leaving out the synthetic sample's once real dumps are loaded). A listen is
identified by (user_id, listened_at, recording_msid), ListenBrainz's own key; when the same
listen is in more than one dump, the latest submission wins. Blank strings become NULL, MBIDs
are lowercased and must then be UUIDs, and the key must be non-null and unique (the shared rules in
resonance_data.layers).

Table (under s3a://<bucket>/silver/listenbrainz/, registered as `silver_listenbrainz.<table>`):
    listens   one row per listen; `recording_mbid` is NULL when ListenBrainz matched no
              MusicBrainz recording, `submitted_at` is when it reached ListenBrainz
"""

from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from resonance_data import layers
from resonance_data.layers import SilverError, blank_to_null
from resonance_data.listenbrainz.bronze import LISTEN_COLUMNS, bronze_path
from resonance_data.listenbrainz.sample import DUMPS as SAMPLE_DUMPS
from resonance_data.spark import lake_uri

DATABASE = "silver_listenbrainz"

MBID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

KEY = ("user_id", "listened_at", "recording_msid")
KEYS: dict[str, tuple[str, ...]] = {"listens": KEY}

LISTEN_ORDER = [
    "user_id",
    "listened_at",
    "recording_msid",
    "recording_mbid",
    "recording_name",
    "artist_name",
    "artist_credit_id",
    "artist_credit_mbids",
    "release_name",
    "release_mbid",
    "submitted_at",
    "_batch_id",
]


def silver_path(table: str) -> str:
    return lake_uri("silver", "listenbrainz", table)


MBID_COLUMNS = [(name, kind) for name, kind in LISTEN_COLUMNS if name.endswith(("_mbid", "_mbids"))]


def clean(name: str, kind: str) -> Column:
    """Blank strings become NULL; MBIDs are lowercased (a few clients send mixed case, and
    MusicBrainz stores them lowercase, so they would not join otherwise)."""
    if (name, kind) in MBID_COLUMNS:
        if kind.startswith("array<"):
            return F.transform(F.col(name), F.lower)
        return F.lower(blank_to_null(name))
    return blank_to_null(name) if kind == "string" else F.col(name)


def bad_mbid(column: str, kind: str) -> Column:
    if kind.startswith("array<"):
        return F.exists(F.col(column), lambda value: ~value.rlike(MBID))
    return F.col(column).isNotNull() & ~F.col(column).rlike(MBID)


def check_mbids(frame: DataFrame) -> None:
    """Raises SilverError if an MBID column holds something that is not a lowercase UUID."""
    columns = MBID_COLUMNS
    totals = frame.agg(
        *(F.sum(F.when(bad_mbid(name, kind), 1).otherwise(0)).alias(name) for name, kind in columns)
    ).first()
    failures = []
    for name, kind in columns:
        if totals and totals[name]:
            offending = frame.where(bad_mbid(name, kind)).select(name).limit(3)
            examples = [row[0] for row in offending.collect()]
            failures.append(f"{name}: {totals[name]} values, e.g. {examples}")
    if failures:
        raise SilverError(f"listens: malformed MBIDs: {'; '.join(failures)}")


def batches_to_use(bronze: DataFrame) -> list[str]:
    """Every bronze batch, except the synthetic sample's once real dumps are loaded."""
    loaded = sorted(row[0] for row in bronze.select("_batch_id").distinct().collect())
    real = [batch for batch in loaded if batch not in SAMPLE_DUMPS]
    return real or loaded


def listens(spark: SparkSession) -> DataFrame:
    """Every bronze listen, cleaned, with one row per key (the latest submission)."""
    path = bronze_path()
    bronze = spark.read.format("delta").load(path)
    batches = batches_to_use(bronze)
    if not batches:
        raise SilverError(f"bronze listenbrainz.listens at {path} has no rows")
    bronze = bronze.where(F.col("_batch_id").isin(batches))
    cleaned = bronze.select(
        *(clean(name, kind).alias(name) for name, kind in LISTEN_COLUMNS if name != "created"),
        F.col("created").alias("submitted_at"),
        "_batch_id",
    )
    check_mbids(cleaned)
    latest = Window.partitionBy(*KEY).orderBy(
        F.col("submitted_at").desc_nulls_last(), F.col("_batch_id").desc()
    )
    return (
        cleaned.withColumn("_n", F.row_number().over(latest))
        .where(F.col("_n") == 1)
        .select(*LISTEN_ORDER)
    )


def register(spark: SparkSession, tables: list[str]) -> None:
    """Declares the silver tables in the metastore as `silver_listenbrainz.<table>`."""
    layers.register(spark, DATABASE, {table: silver_path(table) for table in tables})


def run_silver(spark: SparkSession) -> dict[str, int]:
    """Rebuilds silver from every bronze batch and registers it; returns rows per table."""
    bronze = spark.read.format("delta").load(bronze_path())
    batches = batches_to_use(bronze)
    bronze_rows = bronze.where(F.col("_batch_id").isin(batches)).count()
    label = f"{len(batches)} batches, {batches[0]} to {batches[-1]}" if batches else "none"
    tables = {"listens": listens(spark)}
    counts = layers.write_silver(tables, KEYS, silver_path, "listenbrainz", label)
    dropped = bronze_rows - counts["listens"]
    print(f"silver listenbrainz.listens: {dropped} duplicate listens dropped")
    register(spark, list(counts))
    return counts
