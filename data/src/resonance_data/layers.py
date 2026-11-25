"""Rules every source follows when it writes bronze and silver (FMA, MusicBrainz, ...).

Bronze: one batch's rows replace only that batch (`replaceWhere`), and the stored row count must
equal what was read. Silver: values are typed strictly (a non-blank value that does not convert
fails the job), keys must be non-null and unique, and the tables are registered in the metastore
so dbt can read them as sources.
"""

from collections.abc import Callable, Mapping
from functools import reduce
from operator import or_

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from resonance_data.spark import lake_uri

# (silver column, bronze column, Spark type). Array types are parsed from JSON-like strings such
# as "[21, 12]" or "['rock', 'noise']".
Field = tuple[str, str, str]

LINEAGE: Field = ("_batch_id", "_batch_id", "string")


class SilverError(ValueError):
    """The bronze data breaks a silver rule; the message says which table, column and values."""


def with_lineage(frame: DataFrame, batch_id: str, source_file: str) -> DataFrame:
    return (
        frame.withColumn("_batch_id", F.lit(batch_id))
        .withColumn("_source_file", F.lit(source_file))
        .withColumn("_ingested_at", F.current_timestamp())
    )


def write_bronze_batch(
    frame: DataFrame, path: str, batch_id: str, expected_rows: int, label: str
) -> int:
    """Replaces one batch's rows in a bronze table and checks the stored count; returns it."""
    (
        frame.write.format("delta")
        .mode("overwrite")
        .option("replaceWhere", f"_batch_id = '{batch_id}'")
        .option("mergeSchema", True)
        .save(path)
    )
    spark = frame.sparkSession
    stored = spark.read.format("delta").load(path).where(F.col("_batch_id") == batch_id).count()
    if stored != expected_rows:
        raise RuntimeError(
            f"{label}: wrote {stored} rows for batch {batch_id}, read {expected_rows}"
        )
    return stored


def read_bronze_batch(spark: SparkSession, path: str, label: str, batch_id: str) -> DataFrame:
    frame = spark.read.format("delta").load(path).where(F.col("_batch_id") == batch_id)
    if frame.isEmpty():
        raise SilverError(f"bronze {label} has no rows for batch {batch_id}")
    return frame


def blank_to_null(column: str) -> Column:
    return F.when(F.trim(F.col(column)) == "", None).otherwise(F.col(column))


def convert(value: Column, spark_type: str) -> Column:
    """Null when the value does not convert (checked afterwards by `typed`)."""
    if spark_type.startswith("array<"):
        # Spark's JSON parser accepts single quotes, so Python-style lists parse too.
        return F.from_json(value, spark_type)
    return value.try_cast(spark_type)


def typed(frame: DataFrame, table: str, fields: tuple[Field, ...]) -> DataFrame:
    """Selects and converts the fields; raises SilverError if a non-blank value does not convert."""
    raw = frame.select(*(blank_to_null(source).alias(f"_raw_{name}") for name, source, _ in fields))
    converted = raw.select(
        "*", *(convert(F.col(f"_raw_{name}"), kind).alias(name) for name, _, kind in fields)
    )

    def lost(name: str) -> Column:
        return F.col(f"_raw_{name}").isNotNull() & F.col(name).isNull()

    totals = converted.agg(
        *(F.sum(F.when(lost(name), 1).otherwise(0)).alias(name) for name, _, _ in fields)
    ).first()
    failures = {name: totals[name] for name, _, _ in fields if totals and totals[name]}
    if failures:
        details = []
        for name, count in failures.items():
            offending = converted.where(lost(name)).select(f"_raw_{name}").limit(3)
            examples = [row[0] for row in offending.collect()]
            details.append(f"{name}: {count} values, e.g. {examples}")
        raise SilverError(f"{table}: values that do not convert: {'; '.join(details)}")
    return converted.select(*(name for name, _, _ in fields))


def require_keys(frame: DataFrame, table: str, keys: tuple[str, ...]) -> None:
    """Raises SilverError if a key column is null or a key appears more than once."""
    missing = frame.where(reduce(or_, (F.col(key).isNull() for key in keys))).count()
    if missing:
        raise SilverError(f"{table}: {missing} rows with a null key {keys}")
    duplicates = frame.groupBy(*keys).count().where(F.col("count") > 1)
    if not duplicates.isEmpty():
        examples = [tuple(row)[:-1] for row in duplicates.limit(3).collect()]
        raise SilverError(f"{table}: {duplicates.count()} duplicated keys {keys}, e.g. {examples}")


def register(spark: SparkSession, database: str, paths: Mapping[str, str]) -> None:
    """Declares silver tables in the metastore, so dbt can read them as a source.

    The tables are external (their data stays at `paths`). The database gets an empty directory
    of its own because `DROP DATABASE ... CASCADE` deletes the database's directory.
    """
    location = lake_uri("silver", "_databases", database)
    spark.sql(f"CREATE DATABASE IF NOT EXISTS {database} LOCATION '{location}'")
    for table, path in paths.items():
        spark.sql(f"CREATE TABLE IF NOT EXISTS {database}.{table} USING delta LOCATION '{path}'")


def write_silver(
    tables: Mapping[str, DataFrame],
    keys: Mapping[str, tuple[str, ...]],
    path_of: Callable[[str], str],
    label: str,
    batch_id: str,
) -> dict[str, int]:
    """Validates the keys of every table, overwrites it and returns the rows written per table."""
    counts: dict[str, int] = {}
    for table, frame in tables.items():
        require_keys(frame, table, keys[table])
        path = path_of(table)
        frame.write.format("delta").mode("overwrite").option("overwriteSchema", True).save(path)
        counts[table] = frame.sparkSession.read.format("delta").load(path).count()
        print(f"silver {label}.{table}: {counts[table]} rows (batch {batch_id})")
    return counts
