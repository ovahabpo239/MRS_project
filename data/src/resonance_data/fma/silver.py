"""Silver layer: one FMA batch, typed, validated and split into one Delta table per entity.

Silver is rebuilt from a single bronze batch (by default the latest landed one), so every run
is a full, idempotent overwrite and `_batch_id` says which delivery the rows come from.

Validation is strict, because silent nulls are the classic way bad data reaches gold:
- blank strings become NULL, but a non-blank value that does not convert to its type fails the
  job and names the column and a few offending values;
- every table's key must be non-null and unique, otherwise the job fails.

Tables (under s3a://<bucket>/silver/fma/, registered as `silver_fma.<table>`):
    tracks                 one row per track (from tracks.csv)
    track_genres           (track_id, genre_id, is_direct): direct genres plus their ancestors
    albums, artists        the album_* / artist_* columns of tracks.csv, one row per id
    genres                 the genre tree (genres.csv)
    track_audio_features   Echo Nest audio features (echonest.csv), a subset of the tracks
    track_links            URLs and licence links (raw_tracks.csv); has tracks tracks.csv lacks
"""

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from resonance_data import layers
from resonance_data.fma.bronze import bronze_path
from resonance_data.layers import LINEAGE, Field, SilverError, require_keys, typed
from resonance_data.spark import lake_uri

__all__ = ["DATABASE", "SilverError", "register", "require_keys", "run_silver", "typed"]

DATABASE = "silver_fma"

TRACK_FIELDS: tuple[Field, ...] = (
    ("track_id", "track_id", "int"),
    ("album_id", "album_id", "int"),
    ("artist_id", "artist_id", "int"),
    ("title", "track_title", "string"),
    ("number", "track_number", "int"),
    ("duration_s", "track_duration", "int"),
    ("bit_rate", "track_bit_rate", "int"),
    ("genre_top", "track_genre_top", "string"),
    ("genre_ids", "track_genres", "array<int>"),
    ("genre_ids_all", "track_genres_all", "array<int>"),
    ("tags", "track_tags", "array<string>"),
    ("language_code", "track_language_code", "string"),
    ("license", "track_license", "string"),
    ("listens", "track_listens", "int"),
    ("favorites", "track_favorites", "int"),
    ("interest", "track_interest", "int"),
    ("date_created", "track_date_created", "timestamp"),
    ("date_recorded", "track_date_recorded", "timestamp"),
    ("subset", "set_subset", "string"),
    ("split", "set_split", "string"),
    LINEAGE,
)

ALBUM_FIELDS: tuple[Field, ...] = (
    ("album_id", "album_id", "int"),
    ("title", "album_title", "string"),
    ("type", "album_type", "string"),
    ("n_tracks", "album_tracks", "int"),
    ("listens", "album_listens", "int"),
    ("favorites", "album_favorites", "int"),
    ("date_created", "album_date_created", "timestamp"),
    ("date_released", "album_date_released", "timestamp"),
    ("engineer", "album_engineer", "string"),
    ("producer", "album_producer", "string"),
    ("information", "album_information", "string"),
    ("tags", "album_tags", "array<string>"),
    LINEAGE,
)

ARTIST_FIELDS: tuple[Field, ...] = (
    ("artist_id", "artist_id", "int"),
    ("name", "artist_name", "string"),
    ("location", "artist_location", "string"),
    ("latitude", "artist_latitude", "double"),
    ("longitude", "artist_longitude", "double"),
    ("active_year_begin", "artist_active_year_begin", "timestamp"),
    ("active_year_end", "artist_active_year_end", "timestamp"),
    ("members", "artist_members", "string"),
    ("associated_labels", "artist_associated_labels", "string"),
    ("website", "artist_website", "string"),
    ("wikipedia_page", "artist_wikipedia_page", "string"),
    ("bio", "artist_bio", "string"),
    ("favorites", "artist_favorites", "int"),
    ("date_created", "artist_date_created", "timestamp"),
    ("tags", "artist_tags", "array<string>"),
    LINEAGE,
)

GENRE_FIELDS: tuple[Field, ...] = (
    ("genre_id", "genre_id", "int"),
    ("parent_id", "parent", "int"),
    ("top_level_id", "top_level", "int"),
    ("title", "title", "string"),
    ("n_tracks", "n_tracks", "int"),
    LINEAGE,
)

AUDIO_FEATURES = (
    "acousticness",
    "danceability",
    "energy",
    "instrumentalness",
    "liveness",
    "speechiness",
    "tempo",
    "valence",
)
AUDIO_FIELDS: tuple[Field, ...] = (
    ("track_id", "track_id", "int"),
    *((name, f"audio_features_{name}", "double") for name in AUDIO_FEATURES),
    LINEAGE,
)

LINK_FIELDS: tuple[Field, ...] = (
    ("track_id", "track_id", "int"),
    ("title", "track_title", "string"),
    ("album_id", "album_id", "int"),
    ("artist_id", "artist_id", "int"),
    ("track_url", "track_url", "string"),
    ("file_path", "track_file", "string"),
    ("image_url", "track_image_file", "string"),
    ("license_title", "license_title", "string"),
    ("license_url", "license_url", "string"),
    LINEAGE,
)

KEYS: dict[str, tuple[str, ...]] = {
    "tracks": ("track_id",),
    "track_genres": ("track_id", "genre_id"),
    "albums": ("album_id",),
    "artists": ("artist_id",),
    "genres": ("genre_id",),
    "track_audio_features": ("track_id",),
    "track_links": ("track_id",),
}


def silver_path(table: str) -> str:
    return lake_uri("silver", "fma", table)


def bronze_batch(spark: SparkSession, table: str, batch_id: str) -> DataFrame:
    return layers.read_bronze_batch(spark, bronze_path(table), f"fma.{table}", batch_id)


def entity(tracks: DataFrame, table: str, fields: tuple[Field, ...], key: str) -> DataFrame:
    """One row per album or artist id, taken from tracks.csv (the first track wins)."""
    frame = typed(tracks, table, (*fields, ("_track_id", "track_id", "int")))
    first = Window.partitionBy(key).orderBy("_track_id")
    return (
        frame.where(F.col(key).isNotNull())
        .withColumn("_n", F.row_number().over(first))
        .where(F.col("_n") == 1)
        .drop("_n", "_track_id")
    )


def track_genres(tracks: DataFrame) -> DataFrame:
    """Explodes direct and inherited genres; `is_direct` marks the ones tagged on the track."""
    none = F.array().cast("array<int>")
    direct = F.coalesce(F.col("genre_ids"), none)
    every = F.array_distinct(F.concat(direct, F.coalesce(F.col("genre_ids_all"), none)))
    return (
        tracks.select(
            "track_id", direct.alias("_direct"), F.explode(every).alias("genre_id"), "_batch_id"
        )
        .withColumn("is_direct", F.array_contains(F.col("_direct"), F.col("genre_id")))
        .select("track_id", "genre_id", "is_direct", "_batch_id")
    )


def build_tables(spark: SparkSession, batch_id: str) -> dict[str, DataFrame]:
    """The silver tables of one bronze batch, as (lazy) DataFrames."""
    raw_tracks = bronze_batch(spark, "tracks", batch_id)
    tracks = typed(raw_tracks, "tracks", TRACK_FIELDS)
    return {
        "tracks": tracks.drop("genre_ids", "genre_ids_all"),
        "track_genres": track_genres(tracks),
        "albums": entity(raw_tracks, "albums", ALBUM_FIELDS, "album_id"),
        "artists": entity(raw_tracks, "artists", ARTIST_FIELDS, "artist_id"),
        "genres": typed(bronze_batch(spark, "genres", batch_id), "genres", GENRE_FIELDS),
        "track_audio_features": typed(
            bronze_batch(spark, "echonest", batch_id), "track_audio_features", AUDIO_FIELDS
        ),
        "track_links": typed(
            bronze_batch(spark, "raw_tracks", batch_id), "track_links", LINK_FIELDS
        ),
    }


def register(spark: SparkSession, tables: list[str]) -> None:
    """Declares the silver tables in the metastore as `silver_fma.<table>` (see layers.register)."""
    layers.register(spark, DATABASE, {table: silver_path(table) for table in tables})


def run_silver(spark: SparkSession, batch_id: str) -> dict[str, int]:
    """Validates and writes every silver table of one batch, then registers them; returns rows."""
    counts = layers.write_silver(build_tables(spark, batch_id), KEYS, silver_path, "fma", batch_id)
    register(spark, list(counts))
    return counts
