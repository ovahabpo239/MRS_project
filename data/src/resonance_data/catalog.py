"""Seeds the app's track catalog: `python -m resonance_data catalog seed` (docs/phase-2.md, step 5).

Copies a small, varied set of FMA tracks from the gold marts into Postgres `catalog.tracks`, which
the web app lists. It stands in until the catalog service owns this table. Running it again updates
the rows; it never deletes any. Track ids are `fma:<track_id>`, the ids that events carry.

    CATALOG_DATABASE_URL   Postgres with the catalog schema (default: the local `postgres` service)
"""

import os
from collections.abc import Sequence
from typing import Any

import psycopg
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

from resonance_data.spark import get_spark, lake_uri

DEFAULT_URL = "postgres://resonance:resonance-local-only@postgres:5432/resonance"
COLUMNS = (
    "track_id",
    "title",
    "artist",
    "genre",
    "duration_s",
    "track_url",
    "license",
    "license_url",
    "listens",
)

DDL = """
CREATE SCHEMA IF NOT EXISTS catalog;
CREATE TABLE IF NOT EXISTS catalog.tracks (
    track_id    text PRIMARY KEY,
    title       text NOT NULL,
    artist      text NOT NULL,
    genre       text NOT NULL,
    duration_s  integer,
    track_url   text NOT NULL,
    license     text NOT NULL,
    license_url text NOT NULL,
    listens     integer NOT NULL,
    seeded_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tracks_genre_listens_idx ON catalog.tracks (genre, listens DESC);
"""

UPSERT = f"""
INSERT INTO catalog.tracks ({", ".join(COLUMNS)})
VALUES ({", ".join(["%s"] * len(COLUMNS))})
ON CONFLICT (track_id) DO UPDATE SET
    {", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS[1:])}, seeded_at = now()
"""


def pick(tracks: DataFrame, artists: DataFrame, limit: int) -> DataFrame:
    """The most listened tracks of FMA's `small` subset (the one with balanced genres), taking turns
    between genres. Only tracks that can be shown with attribution (FR-7): a title, an artist, a
    license, and http(s) links, because the app renders both as links."""
    web_link = r"^https?://"
    candidates = (
        tracks.where(F.col("subset") == "small")
        .join(artists.select("artist_id", F.col("name").alias("artist")), "artist_id")
        .where(F.col("title").isNotNull() & F.col("artist").isNotNull())
        .where(F.col("genre_top").isNotNull() & F.col("license").isNotNull())
        .where(F.col("track_url").rlike(web_link) & F.col("license_url").rlike(web_link))
        .withColumn("listens", F.coalesce("listens", F.lit(0)))
    )
    by_genre = Window.partitionBy("genre_top").orderBy(F.desc("listens"), "track_id")
    return (
        candidates.withColumn("turn", F.row_number().over(by_genre))
        .orderBy("turn", F.desc("listens"), "track_id")
        .limit(limit)
        .select(
            F.concat(F.lit("fma:"), F.col("track_id").cast("string")).alias("track_id"),
            "title",
            "artist",
            F.col("genre_top").alias("genre"),
            *COLUMNS[4:],
        )
    )


def upsert(url: str, rows: Sequence[tuple[Any, ...]]) -> int:
    """Writes the rows in one transaction; returns the number of tracks in the table after it."""
    with psycopg.connect(url, connect_timeout=10) as connection, connection.cursor() as cursor:
        cursor.execute(DDL)
        cursor.executemany(UPSERT, rows)
        cursor.execute("SELECT count(*) FROM catalog.tracks")
        row = cursor.fetchone()
    return int(row[0]) if row else 0


def seed(limit: int) -> int:
    spark = get_spark("catalog-seed")
    tracks = spark.read.format("delta").load(lake_uri("gold", "dim_track"))
    artists = spark.read.format("delta").load(lake_uri("gold", "dim_artist"))
    rows = [tuple(row) for row in pick(tracks, artists, limit).collect()]
    if not rows:
        print("no tracks to seed: build the FMA gold marts first (make data-fma)")
        return 1
    total = upsert(os.environ.get("CATALOG_DATABASE_URL") or DEFAULT_URL, rows)
    print(f"seeded {len(rows)} tracks; catalog.tracks has {total}")
    return 0
