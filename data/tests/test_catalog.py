"""Which tracks the catalog seed picks from the gold marts."""

from typing import Any

from pyspark.sql import SparkSession

from resonance_data.catalog import COLUMNS, pick

TRACK = (
    "track_id int, title string, artist_id int, genre_top string, duration_s int, track_url string,"
    " license string, license_url string, listens int, subset string"
)


def track(track_id: int, genre: str | None, listens: int | None, **kw: Any) -> tuple[Any, ...]:
    return (
        track_id,
        kw.get("title", f"t{track_id}"),
        kw.get("artist_id", 1),
        genre,
        180,
        kw.get("track_url", f"http://example.org/{track_id}"),
        kw.get("license", "CC BY"),
        "http://creativecommons.org/licenses/by/3.0/",
        listens,
        kw.get("subset", "small"),
    )


def test_takes_turns_between_genres_by_listens(spark: SparkSession) -> None:
    tracks = spark.createDataFrame(
        [track(1, "Rock", 900), track(2, "Rock", 800), track(3, "Rock", 700), track(4, "Jazz", 5)],
        TRACK,
    )
    artists = spark.createDataFrame([(1, "Someone")], "artist_id int, name string")
    picked = pick(tracks, artists, 3)
    assert tuple(picked.columns) == COLUMNS
    assert [(r.track_id, r.artist) for r in picked.collect()] == [
        ("fma:1", "Someone"),
        ("fma:4", "Someone"),
        ("fma:2", "Someone"),
    ]


def test_skips_tracks_it_could_not_attribute(spark: SparkSession) -> None:
    tracks = spark.createDataFrame(
        [
            track(1, "Rock", None),
            track(2, "Rock", 9, license=None),
            track(3, "Rock", 9, track_url="javascript:alert(1)"),
            track(4, "Rock", 9, artist_id=99),
            track(5, "Rock", 9, subset="large"),
            track(6, None, 9),
            track(7, "Rock", 9, title=None),
        ],
        TRACK,
    )
    artists = spark.createDataFrame([(1, "Someone")], "artist_id int, name string")
    assert [(r.track_id, r.listens) for r in pick(tracks, artists, 10).collect()] == [("fma:1", 0)]
