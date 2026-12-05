"""Silver layer: one MusicBrainz dump, typed, validated and shaped into conformed entities.

Rebuilt in full from one bronze batch (by default the latest landed dump); `_batch_id` says which.
The rules are the shared ones (resonance_data.layers): a non-blank value that does not convert
fails the job, and every key must be non-null and unique. Lookup ids (artist type, gender,
release group types) are resolved to their names, and ratings and credit names are attached.

Tables (under s3a://<bucket>/silver/musicbrainz/, registered as `silver_musicbrainz.<table>`):
    artists              one row per artist, with type, gender and rating
    artist_credits       (artist_credit_id, position): the artists behind a credit, in order
    recordings           one row per recording, with its credit name, length and rating
    release_groups       one row per release group, with primary and secondary types, first
                         release date and rating
    genres               the genre list (MusicBrainz genres are tags with an official name)
    tags                 every tag, `is_genre` when its name is a genre
    artist_tags, recording_tags, release_group_tags
                         (entity id, tag_id) with the vote `count`
"""

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from resonance_data import layers
from resonance_data.layers import LINEAGE, Field, typed
from resonance_data.musicbrainz.bronze import bronze_path
from resonance_data.spark import lake_uri

DATABASE = "silver_musicbrainz"

ARTIST_FIELDS: tuple[Field, ...] = (
    ("artist_id", "id", "int"),
    ("artist_mbid", "gid", "string"),
    ("name", "name", "string"),
    ("sort_name", "sort_name", "string"),
    ("type_id", "type", "int"),
    ("gender_id", "gender", "int"),
    ("begin_year", "begin_date_year", "int"),
    ("end_year", "end_date_year", "int"),
    ("ended", "ended", "boolean"),
    ("comment", "comment", "string"),
    ("last_updated", "last_updated", "timestamp"),
    LINEAGE,
)

CREDIT_NAME_FIELDS: tuple[Field, ...] = (
    ("artist_credit_id", "artist_credit", "int"),
    ("position", "position", "int"),
    ("artist_id", "artist", "int"),
    ("credited_name", "name", "string"),
    ("join_phrase", "join_phrase", "string"),
    LINEAGE,
)

RECORDING_FIELDS: tuple[Field, ...] = (
    ("recording_id", "id", "int"),
    ("recording_mbid", "gid", "string"),
    ("name", "name", "string"),
    ("artist_credit_id", "artist_credit", "int"),
    ("length_ms", "length", "int"),
    ("comment", "comment", "string"),
    ("video", "video", "boolean"),
    ("last_updated", "last_updated", "timestamp"),
    LINEAGE,
)

RELEASE_GROUP_FIELDS: tuple[Field, ...] = (
    ("release_group_id", "id", "int"),
    ("release_group_mbid", "gid", "string"),
    ("name", "name", "string"),
    ("artist_credit_id", "artist_credit", "int"),
    ("type_id", "type", "int"),
    ("comment", "comment", "string"),
    ("last_updated", "last_updated", "timestamp"),
    LINEAGE,
)

RELEASE_GROUP_META_FIELDS: tuple[Field, ...] = (
    ("release_group_id", "id", "int"),
    ("release_count", "release_count", "int"),
    ("first_release_year", "first_release_date_year", "int"),
    ("first_release_month", "first_release_date_month", "int"),
    ("first_release_day", "first_release_date_day", "int"),
    ("rating", "rating", "int"),
    ("rating_count", "rating_count", "int"),
)

GENRE_FIELDS: tuple[Field, ...] = (
    ("genre_id", "id", "int"),
    ("genre_mbid", "gid", "string"),
    ("name", "name", "string"),
    ("comment", "comment", "string"),
    LINEAGE,
)

TAG_FIELDS: tuple[Field, ...] = (
    ("tag_id", "id", "int"),
    ("name", "name", "string"),
    ("ref_count", "ref_count", "int"),
    LINEAGE,
)

ARTIST_COLUMNS = (
    "artist_id artist_mbid name sort_name type gender begin_year end_year ended comment "
    "rating rating_count last_updated _batch_id"
).split()
RECORDING_COLUMNS = (
    "recording_id recording_mbid name artist_credit_id artist_credit_name length_ms video "
    "comment rating rating_count last_updated _batch_id"
).split()
RELEASE_GROUP_COLUMNS = (
    "release_group_id release_group_mbid name artist_credit_id artist_credit_name primary_type "
    "secondary_types first_release_year first_release_month first_release_day release_count "
    "rating rating_count comment last_updated _batch_id"
).split()

TAGGED = ("artist", "recording", "release_group")

KEYS: dict[str, tuple[str, ...]] = {
    "artists": ("artist_id",),
    "artist_credits": ("artist_credit_id", "position"),
    "recordings": ("recording_id",),
    "release_groups": ("release_group_id",),
    "genres": ("genre_id",),
    "tags": ("tag_id",),
    **{f"{entity}_tags": (f"{entity}_id", "tag_id") for entity in TAGGED},
}


def silver_path(table: str) -> str:
    return lake_uri("silver", "musicbrainz", table)


class Batch:
    """Reads the bronze tables of one batch."""

    def __init__(self, spark: SparkSession, batch_id: str) -> None:
        self.spark = spark
        self.batch_id = batch_id

    def table(self, name: str) -> DataFrame:
        return layers.read_bronze_batch(
            self.spark, bronze_path(name), f"musicbrainz.{name}", self.batch_id
        )

    def names(self, table: str, key: str, name: str) -> DataFrame:
        """A lookup table (id, name) with the id and name columns renamed."""
        return typed(self.table(table), table, ((key, "id", "int"), (name, "name", "string")))

    def ratings(self, table: str, key: str) -> DataFrame:
        fields = (
            (key, "id", "int"),
            ("rating", "rating", "int"),
            ("rating_count", "rating_count", "int"),
        )
        return typed(self.table(table), table, fields)


def artists(batch: Batch) -> DataFrame:
    return (
        typed(batch.table("artist"), "artists", ARTIST_FIELDS)
        .join(batch.names("artist_type", "type_id", "type"), "type_id", "left")
        .join(batch.names("gender", "gender_id", "gender"), "gender_id", "left")
        .join(batch.ratings("artist_meta", "artist_id"), "artist_id", "left")
        .select(*ARTIST_COLUMNS)
    )


def recordings(batch: Batch, credits: DataFrame) -> DataFrame:
    return (
        typed(batch.table("recording"), "recordings", RECORDING_FIELDS)
        .join(credits, "artist_credit_id", "left")
        .join(batch.ratings("recording_meta", "recording_id"), "recording_id", "left")
        .select(*RECORDING_COLUMNS)
    )


def release_groups(batch: Batch, credits: DataFrame) -> DataFrame:
    joins = typed(
        batch.table("release_group_secondary_type_join"),
        "release_group_secondary_type_join",
        (("release_group_id", "release_group", "int"), ("secondary_id", "secondary_type", "int")),
    )
    secondary = (
        joins.join(
            batch.names("release_group_secondary_type", "secondary_id", "secondary_type"),
            "secondary_id",
            "left",
        )
        .groupBy("release_group_id")
        .agg(F.array_sort(F.collect_list("secondary_type")).alias("secondary_types"))
    )
    meta = typed(batch.table("release_group_meta"), "release_group_meta", RELEASE_GROUP_META_FIELDS)
    none = F.array().cast("array<string>")
    return (
        typed(batch.table("release_group"), "release_groups", RELEASE_GROUP_FIELDS)
        .join(
            batch.names("release_group_primary_type", "type_id", "primary_type"), "type_id", "left"
        )
        .join(credits, "artist_credit_id", "left")
        .join(secondary, "release_group_id", "left")
        .withColumn("secondary_types", F.coalesce(F.col("secondary_types"), none))
        .join(meta, "release_group_id", "left")
        .select(*RELEASE_GROUP_COLUMNS)
    )


def tags(batch: Batch, genres: DataFrame) -> DataFrame:
    genre_names = genres.select("name", F.lit(True).alias("is_genre"))
    return (
        typed(batch.table("tag"), "tags", TAG_FIELDS)
        .join(genre_names, "name", "left")
        .select(
            "tag_id",
            "name",
            F.coalesce(F.col("is_genre"), F.lit(False)).alias("is_genre"),
            "ref_count",
            "_batch_id",
        )
    )


def entity_tags(batch: Batch, entity: str) -> DataFrame:
    fields: tuple[Field, ...] = (
        (f"{entity}_id", entity, "int"),
        ("tag_id", "tag", "int"),
        ("count", "count", "int"),
        LINEAGE,
    )
    return typed(batch.table(f"{entity}_tag"), f"{entity}_tags", fields)


def build_tables(spark: SparkSession, batch_id: str) -> dict[str, DataFrame]:
    """The silver tables of one bronze batch, as (lazy) DataFrames."""
    batch = Batch(spark, batch_id)
    credits = batch.names("artist_credit", "artist_credit_id", "artist_credit_name")
    genres = typed(batch.table("genre"), "genres", GENRE_FIELDS)
    return {
        "artists": artists(batch),
        "artist_credits": typed(
            batch.table("artist_credit_name"), "artist_credits", CREDIT_NAME_FIELDS
        ),
        "recordings": recordings(batch, credits),
        "release_groups": release_groups(batch, credits),
        "genres": genres,
        "tags": tags(batch, genres),
        **{f"{entity}_tags": entity_tags(batch, entity) for entity in TAGGED},
    }


def register(spark: SparkSession, tables: list[str]) -> None:
    """Declares the silver tables in the metastore as `silver_musicbrainz.<table>`."""
    layers.register(spark, DATABASE, {table: silver_path(table) for table in tables})


def run_silver(spark: SparkSession, batch_id: str) -> dict[str, int]:
    """Validates and writes every silver table of one batch, then registers them; returns rows."""
    tables = build_tables(spark, batch_id)
    counts = layers.write_silver(tables, KEYS, silver_path, "musicbrainz", batch_id)
    register(spark, list(counts))
    return counts
