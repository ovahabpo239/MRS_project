"""Silver of the user events, from the synthetic bronze rows."""

from datetime import UTC, datetime
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession

from resonance_data.streaming import events as stream
from resonance_data.streaming import sample, silver
from resonance_data.streaming.features import Event


def build(spark: SparkSession) -> DataFrame:
    silver.write(spark)
    return spark.read.format("delta").load(silver.silver_path("events"))


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC)


def millis(value: datetime) -> int:
    return round(utc(value).timestamp() * 1000)


def test_the_bronze_schema_is_the_one_the_streaming_job_writes(spark: SparkSession) -> None:
    raw = spark.sql(
        "select cast('' as binary) as value, 0 as partition, 0L as offset, "
        "current_timestamp() as timestamp"
    )
    written, _ = stream.decode(raw, stream.schema_json(), 1)
    assert written.dtypes == spark.createDataFrame([], silver.BRONZE_DDL).dtypes


def test_an_event_stored_twice_keeps_the_first_copy(spark: SparkSession, local_lake: Path) -> None:
    assert sample.write_sample(spark)
    rows = {r.event_id: r for r in build(spark).collect()}

    assert sorted(rows) == [f"s-{n}" for n in range(1, 9)]  # every type and client is kept
    assert rows["s-4"].kafka_offset == 3
    assert utc(rows["s-4"].ingested_at) == sample.at(61)


def test_event_time_matches_the_online_features(spark: SparkSession, local_lake: Path) -> None:
    sample.write_sample(spark)
    rows = {r.event_id: r for r in build(spark).collect()}

    assert utc(rows["s-5"].event_at) == sample.at(100)  # the client clock was ahead
    assert utc(rows["s-5"].occurred_at) == sample.at(190)
    for r in rows.values():
        online = Event(
            event_id=r.event_id,
            event_type=r.event_type,
            user_id=r.user_id,
            track_id=r.track_id,
            occurred_ms=millis(r.occurred_at),
            ingested_ms=millis(r.ingested_at),
            kafka_offset=r.kafka_offset,
        )
        assert millis(r.event_at) == online.at_ms
        assert r.event_date == r.event_at.date()


def test_a_lake_without_events_gives_an_empty_table(spark: SparkSession, local_lake: Path) -> None:
    assert build(spark).count() == 0


def test_the_sample_never_mixes_into_existing_events(spark: SparkSession, local_lake: Path) -> None:
    assert sample.write_sample(spark)
    assert not sample.write_sample(spark)
    assert spark.read.format("delta").load(stream.events_table()).count() == len(sample.ROWS)


def test_rows_appended_during_the_build_are_left_for_the_next(
    spark: SparkSession, local_lake: Path
) -> None:
    sample.write_sample(spark)
    bronze, _ = silver.read_bronze(spark)
    late = sample.row("s-9", "play", "u-3", "fma:2", 9, occurred_s=300)
    appended = spark.createDataFrame([late], silver.BRONZE_DDL)
    appended.write.format("delta").mode("append").save(stream.events_table())

    assert silver.events(bronze).where("event_id = 's-9'").count() == 0
    assert build(spark).where("event_id = 's-9'").count() == 1
