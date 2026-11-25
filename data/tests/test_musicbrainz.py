import io
import tarfile
from pathlib import Path

import pytest
from pyspark.sql import DataFrame, SparkSession

from resonance_data.landing import ChecksumError
from resonance_data.musicbrainz import download, pgdump
from resonance_data.musicbrainz.bronze import bronze_path, run_bronze
from resonance_data.musicbrainz.sample import write_sample_dump
from resonance_data.musicbrainz.silver import DATABASE, register, run_silver, silver_path
from resonance_data.musicbrainz.tables import ARCHIVES, CORE, SPECS

BRONZE_COUNTS = {
    "artist": 3,
    "artist_type": 2,
    "gender": 2,
    "artist_credit": 3,
    "artist_credit_name": 4,
    "recording": 4,
    "release_group": 4,
    "release_group_primary_type": 2,
    "release_group_secondary_type": 2,
    "release_group_secondary_type_join": 2,
    "genre": 2,
    "tag": 3,
    "artist_tag": 3,
    "recording_tag": 2,
    "release_group_tag": 1,
    "artist_meta": 2,
    "recording_meta": 1,
    "release_group_meta": 4,
}


@pytest.fixture
def export_root(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "export"
    return root, write_sample_dump(root)


@pytest.fixture
def archives(export_root: tuple[Path, str], tmp_path: Path) -> dict[str, Path]:
    root, dump = export_root
    workdir = tmp_path / "fetched"
    workdir.mkdir()
    return download.fetch_dump(str(root), dump, workdir)


def silver(spark: SparkSession, name: str) -> DataFrame:
    return spark.read.format("delta").load(silver_path(name))


def one(frame: DataFrame, where: str) -> dict[str, object]:
    rows = frame.where(where).collect()
    assert len(rows) == 1, f"{where}: {len(rows)} rows"
    return rows[0].asDict()


def tar_with(members: dict[str, bytes], path: Path) -> Path:
    with tarfile.open(path, "w:bz2") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


# Download and checksums


def test_parse_sums_accepts_binary_and_text_markers() -> None:
    sums = download.parse_sums("AB12 *mbdump.tar.bz2\ncd34  mbdump-derived.tar.bz2\n\n")
    assert sums == {"mbdump.tar.bz2": "ab12", "mbdump-derived.tar.bz2": "cd34"}


def test_latest_dump_and_fetch_verify_the_sample(
    export_root: tuple[Path, str], archives: dict[str, Path]
) -> None:
    root, dump = export_root
    assert download.latest_dump(str(root)) == dump
    assert dump.startswith("sample-")
    assert set(archives) == set(ARCHIVES)
    assert all(path.stat().st_size > 0 for path in archives.values())


def test_sample_is_deterministic(tmp_path: Path) -> None:
    assert write_sample_dump(tmp_path / "a") == write_sample_dump(tmp_path / "b")


def test_fetch_rejects_a_wrong_checksum(export_root: tuple[Path, str], tmp_path: Path) -> None:
    root, dump = export_root
    sums = root / dump / "SHA256SUMS"
    text = sums.read_text()
    sums.write_text("0" * 64 + text[64:])
    with pytest.raises(ChecksumError):
        download.fetch_dump(str(root), dump, tmp_path)


def test_fetch_requires_a_checksum_entry(export_root: tuple[Path, str], tmp_path: Path) -> None:
    root, dump = export_root
    (root / dump / "SHA256SUMS").write_text("")
    with pytest.raises(ChecksumError, match="no entry for mbdump.tar.bz2"):
        download.fetch_dump(str(root), dump, tmp_path)
    assert download.fetch_dump(str(root), dump, tmp_path, verify=False)


@pytest.mark.parametrize("name", ["", "../x", "2026' OR 1=1", "a b"])
def test_dump_names_are_checked(name: str) -> None:
    with pytest.raises(ValueError, match="unexpected dump name"):
        download.check_dump_name(name)


def test_raw_key() -> None:
    assert download.raw_key("20261118-002316", CORE) == (
        "bronze/musicbrainz/_raw/20261118-002316/mbdump.tar.bz2"
    )


# Dump format


def test_extract_rejects_another_schema_sequence(tmp_path: Path) -> None:
    archive = tar_with({"SCHEMA_SEQUENCE": b"30\n", "mbdump/tag": b"1\tjazz\t3\n"}, tmp_path / "x")
    with pytest.raises(pgdump.DumpError, match="schema sequence '30'"):
        pgdump.extract(archive, ["mbdump/tag"], tmp_path)


def test_extract_rejects_a_missing_member(tmp_path: Path) -> None:
    archive = tar_with({"SCHEMA_SEQUENCE": b"31\n"}, tmp_path / "x")
    with pytest.raises(pgdump.DumpError, match=r"missing members \['mbdump/tag'\]"):
        pgdump.extract(archive, ["mbdump/tag"], tmp_path)


def test_read_table_decodes_escapes_and_nulls(spark: SparkSession, tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_bytes(b"1\ta\\tb\\nc\n2\t\\N\n3\tback\\\\slash \\\\t\n4\t\n")
    frame, rows = pgdump.read_table(spark, path, ("id", "text"), "t")
    assert rows == 4
    assert {r["id"]: r["text"] for r in frame.collect()} == {
        "1": "a\tb\nc",
        "2": None,
        "3": "back\\slash \\t",
        "4": "",
    }


def test_read_table_rejects_ragged_rows(spark: SparkSession, tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_bytes(b"1\ta\n2\ta\tb\n")
    with pytest.raises(pgdump.DumpError, match="1 rows without 2 fields, e.g. 3 fields"):
        pgdump.read_table(spark, path, ("id", "text"), "t")


def test_table_specs_cover_both_archives() -> None:
    assert {spec.archive for spec in SPECS.values()} == set(ARCHIVES)
    assert set(BRONZE_COUNTS) == set(SPECS)


# Bronze


def test_bronze_loads_every_table_and_reruns_cleanly(
    spark: SparkSession, archives: dict[str, Path], local_lake: Path
) -> None:
    assert run_bronze(spark, archives, "b1") == BRONZE_COUNTS
    assert run_bronze(spark, archives, "b1") == BRONZE_COUNTS  # replaces, never duplicates
    run_bronze(spark, archives, "b2")

    artist = spark.read.format("delta").load(bronze_path("artist"))
    assert artist.count() == 6
    assert {f.dataType.simpleString() for f in artist.schema.fields} == {"string", "timestamp"}
    row = one(artist, "_batch_id = 'b1' AND id = '2'")
    assert row["name"] == "Ana\tSinger"
    assert row["end_date_year"] is None
    assert row["_source_file"] == "mbdump.tar.bz2:mbdump/artist"


# Silver


@pytest.fixture
def silver_counts(
    spark: SparkSession, archives: dict[str, Path], local_lake: Path
) -> dict[str, int]:
    run_bronze(spark, archives, "b1")
    return run_silver(spark, "b1")


def test_silver_writes_every_table(silver_counts: dict[str, int]) -> None:
    assert silver_counts == {
        "artists": 3,
        "artist_credits": 4,
        "recordings": 4,
        "release_groups": 4,
        "genres": 2,
        "tags": 3,
        "artist_tags": 3,
        "recording_tags": 2,
        "release_group_tags": 1,
    }


def test_silver_entities_are_typed_and_resolved(
    spark: SparkSession, silver_counts: dict[str, int]
) -> None:
    artists = silver(spark, "artists")
    assert dict(artists.dtypes)["last_updated"] == "timestamp"
    ana = one(artists, "artist_id = 2")
    assert (ana["name"], ana["type"], ana["gender"], ana["begin_year"]) == (
        "Ana\tSinger",
        "Person",
        "Female",
        1980,
    )
    assert ana["comment"] == "Line one\nLine two with a \\ backslash"
    assert ana["rating"] is None
    trio = one(artists, "artist_id = 1")
    assert (trio["type"], trio["gender"], trio["rating"], trio["ended"]) == (
        "Group",
        None,
        80,
        False,
    )
    assert one(artists, "artist_id = 3")["ended"] is True

    credits = silver(spark, "artist_credits").where("artist_credit_id = 2").orderBy("position")
    assert [(r["artist_id"], r["join_phrase"]) for r in credits.collect()] == [
        (2, " feat. "),
        (3, None),
    ]

    recordings = silver(spark, "recordings")
    after = one(recordings, "recording_id = 10")
    assert (after["artist_credit_name"], after["length_ms"], after["rating"]) == (
        "Night Owl Trio",
        215000,
        100,
    )
    assert one(recordings, "recording_id = 11")["length_ms"] is None
    assert one(recordings, "recording_id = 13")["video"] is True

    groups = silver(spark, "release_groups")
    live = one(groups, "release_group_id = 101")
    assert (live["primary_type"], live["secondary_types"], live["first_release_year"]) == (
        "Album",
        ["Compilation", "Live"],
        2012,
    )
    untitled = one(groups, "release_group_id = 103")
    assert (untitled["primary_type"], untitled["secondary_types"]) == (None, [])


def test_silver_tags_flag_genres(spark: SparkSession, silver_counts: dict[str, int]) -> None:
    tags = {r["name"]: r["is_genre"] for r in silver(spark, "tags").collect()}
    assert tags == {"jazz": True, "rock": True, "seen live": False}
    assert one(silver(spark, "artist_tags"), "artist_id = 1 AND tag_id = 1")["count"] == 3


def test_silver_fails_for_an_unknown_batch(
    spark: SparkSession, silver_counts: dict[str, int]
) -> None:
    with pytest.raises(ValueError, match="no rows for batch nope"):
        run_silver(spark, "nope")


def test_silver_tables_are_registered(spark: SparkSession, silver_counts: dict[str, int]) -> None:
    spark.sql(f"DROP DATABASE IF EXISTS {DATABASE} CASCADE")
    register(spark, list(silver_counts))
    assert spark.table(f"{DATABASE}.recordings").count() == 4
