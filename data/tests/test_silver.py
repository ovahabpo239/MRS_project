from datetime import datetime
from pathlib import Path

import pytest
from pyspark.sql import DataFrame, SparkSession

from resonance_data.fma.bronze import run_bronze
from resonance_data.fma.silver import (
    DATABASE,
    SilverError,
    register,
    require_keys,
    run_silver,
    silver_path,
    typed,
)


def table(spark: SparkSession, name: str) -> DataFrame:
    return spark.read.format("delta").load(silver_path(name))


@pytest.fixture
def silver(spark: SparkSession, sample_archive: Path, local_lake: Path) -> dict[str, int]:
    run_bronze(spark, sample_archive, "batch1")
    return run_silver(spark, "batch1")


def test_silver_writes_every_table(silver: dict[str, int]) -> None:
    assert silver == {
        "tracks": 6,
        "track_genres": 7,
        "albums": 3,
        "artists": 3,
        "genres": 5,
        "track_audio_features": 3,
        "track_links": 7,
    }


def test_tracks_are_typed(spark: SparkSession, silver: dict[str, int]) -> None:
    types = dict(table(spark, "tracks").dtypes)
    assert types["track_id"] == "int"
    assert types["duration_s"] == "int"
    assert types["date_created"] == "timestamp"
    assert types["tags"] == "array<string>"

    row = table(spark, "tracks").where("track_id = 3").first()
    assert row is not None
    assert (row["title"], row["genre_top"], row["subset"], row["split"]) == (
        "Electric Ave",
        "Hip-Hop",
        "small",
        "training",
    )
    assert row["duration_s"] == 168
    assert row["listens"] == 1003
    assert row["tags"] == ["hip-hop", "rock 'n' roll"]


def test_blank_values_become_null(spark: SparkSession, silver: dict[str, int]) -> None:
    row = table(spark, "tracks").where("track_id = 30").first()
    assert row is not None
    assert row["license"] is None
    assert row["genre_top"] is None


def test_track_genres_include_ancestors(spark: SparkSession, silver: dict[str, int]) -> None:
    rows = table(spark, "track_genres").collect()
    by_track: dict[int, set[tuple[int, bool]]] = {}
    for row in rows:
        by_track.setdefault(row["track_id"], set()).add((row["genre_id"], row["is_direct"]))

    assert by_track[2] == {(100, True), (21, False)}
    assert by_track[3] == {(21, True), (12, True)}
    assert 30 not in by_track  # "[]": no genres


def test_albums_and_artists_come_from_tracks(spark: SparkSession, silver: dict[str, int]) -> None:
    album = table(spark, "albums").where("album_id = 1").first()
    assert album is not None
    assert album["title"] == "A Way Of Life"
    assert album["date_released"] == datetime(2009, 1, 5)

    artist = table(spark, "artists").where("artist_id = 3").first()
    assert artist is not None
    assert artist["name"] == "Quiet Machines"
    assert artist["bio"] == 'Line one.\nLine two, with a comma and "quotes".'


def test_links_keep_tracks_missing_from_tracks_csv(
    spark: SparkSession, silver: dict[str, int]
) -> None:
    row = table(spark, "track_links").where("track_id = 99").first()
    assert row is not None
    assert row["track_url"] == "http://freemusicarchive.org/music/sample/99/"
    assert dict(table(spark, "track_audio_features").dtypes)["tempo"] == "double"


def test_silver_uses_one_batch_and_reruns_cleanly(
    spark: SparkSession, sample_archive: Path, local_lake: Path
) -> None:
    run_bronze(spark, sample_archive, "batch1")
    run_bronze(spark, sample_archive, "batch2")
    run_silver(spark, "batch2")
    run_silver(spark, "batch2")

    tracks = table(spark, "tracks")
    assert tracks.count() == 6
    assert {r["_batch_id"] for r in tracks.select("_batch_id").distinct().collect()} == {"batch2"}


def test_unknown_batch_fails(spark: SparkSession, silver: dict[str, int]) -> None:
    with pytest.raises(SilverError, match="no rows for batch nope"):
        run_silver(spark, "nope")


def test_silver_tables_are_registered_in_the_catalog(
    spark: SparkSession, silver: dict[str, int]
) -> None:
    # The session (and its catalog) outlives each test's lake directory, so start clean.
    spark.sql(f"DROP DATABASE IF EXISTS {DATABASE} CASCADE")
    register(spark, list(silver))

    assert spark.table(f"{DATABASE}.tracks").count() == 6
    assert table(spark, "tracks").count() == 6  # dropping the database kept the data


def test_typed_fails_on_values_that_do_not_convert(spark: SparkSession) -> None:
    frame = spark.createDataFrame([("1",), (" ",), ("x7",)], ["n"])
    with pytest.raises(SilverError, match=r"n: 1 values, e\.g\. \['x7'\]"):
        typed(frame, "t", (("n", "n", "int"),))


def test_typed_fails_on_lists_that_do_not_parse(spark: SparkSession) -> None:
    frame = spark.createDataFrame([("[1, 2]",), ("[1, x]",)], ["ids"])
    with pytest.raises(SilverError, match="ids: 1 values"):
        typed(frame, "t", (("ids", "ids", "array<int>"),))


def test_typed_turns_blanks_into_nulls(spark: SparkSession) -> None:
    frame = spark.createDataFrame([("1",), (" ",), (None,)], "n string")
    rows = typed(frame, "t", (("count", "n", "int"),)).collect()
    assert [r["count"] for r in rows] == [1, None, None]


def test_require_keys_rejects_duplicates_and_nulls(spark: SparkSession) -> None:
    duplicated = spark.createDataFrame([(1,), (1,), (2,)], "id int")
    with pytest.raises(SilverError, match=r"1 duplicated keys \('id',\), e\.g\. \[\(1,\)\]"):
        require_keys(duplicated, "t", ("id",))

    missing = spark.createDataFrame([(1,), (None,)], "id int")
    with pytest.raises(SilverError, match="1 rows with a null key"):
        require_keys(missing, "t", ("id",))
