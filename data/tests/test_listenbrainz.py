import io
import tarfile
from pathlib import Path

import pytest
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from resonance_data import landing
from resonance_data.landing import ChecksumError
from resonance_data.layers import SilverError
from resonance_data.listenbrainz import bronze, download
from resonance_data.listenbrainz.sample import (
    DUMPS,
    MIXED_CASE_RELEASE,
    UNKNOWN_RECORDING,
    msid,
    write_sample_dumps,
)
from resonance_data.listenbrainz.silver import DATABASE, register, run_silver, silver_path
from resonance_data.musicbrainz.sample import mbid

BATCHES = list(DUMPS)


class MemoryStore:
    """The LakeStore methods the download step uses, in memory."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def exists(self, key: str) -> bool:
        return key in self.objects

    def upload(self, path: Path, key: str) -> None:
        self.objects[key] = path.read_bytes()

    def list_keys(self, prefix: str) -> list[str]:
        return sorted(key for key in self.objects if key.startswith(prefix))


@pytest.fixture(scope="module")
def sample_root(spark: SparkSession, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("lb") / "incremental"
    assert write_sample_dumps(spark, root) == BATCHES
    return root


@pytest.fixture
def archives(sample_root: Path, tmp_path: Path) -> dict[str, Path]:
    fetched = tmp_path / "fetched"
    fetched.mkdir()
    return {batch: download.fetch_dump(str(sample_root), batch, fetched) for batch in BATCHES}


@pytest.fixture
def members(tmp_path: Path) -> Path:
    path = tmp_path / "members"
    path.mkdir()
    return path


def tar_with(members: dict[str, bytes], path: Path) -> Path:
    with tarfile.open(path, "w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


# Download


@pytest.mark.parametrize("name", ["", "2810", "x-20261126-000002", "1-2026112-000002", "1' OR 1=1"])
def test_batch_names_are_checked(name: str) -> None:
    with pytest.raises(ValueError, match="unexpected ListenBrainz dump"):
        download.check_batch(name)


def test_raw_key() -> None:
    assert download.raw_key("2810-20261126-000002") == (
        "bronze/listenbrainz/_raw/2810-20261126-000002/"
        "listenbrainz-spark-dump-2810-20261126-000002-incremental.tar"
    )


def test_list_dumps_reads_an_index_page(monkeypatch: pytest.MonkeyPatch) -> None:
    page = "".join(
        f'<a href="listenbrainz-dump-{b}-incremental/">listenbrainz-dump-{b}-incr..&gt;</a>\n'
        for b in ("1001-20261112-000003", "999-20261111-000002", "1000-20261112-000002")
    )
    monkeypatch.setattr(landing, "read_text", lambda source: page)
    assert download.list_dumps("https://example.org/incremental") == [
        "999-20261111-000002",
        "1000-20261112-000002",
        "1001-20261112-000003",
    ]


def test_list_dumps_reads_a_directory(sample_root: Path) -> None:
    assert download.list_dumps(str(sample_root)) == BATCHES


def test_recent_keeps_every_dump_of_the_last_dates() -> None:
    assert download.recent(BATCHES, 1) == ["3-20260103-000002"]
    assert download.recent(BATCHES, 2) == BATCHES
    assert download.recent(BATCHES, 30) == BATCHES
    with pytest.raises(ValueError, match="at least 1"):
        download.recent(BATCHES, 0)


@pytest.mark.parametrize("text", ["AB" * 32, "ab" * 32 + "  listenbrainz-spark-dump.tar\n"])
def test_expected_sha256_accepts_both_formats(text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(landing, "read_text", lambda source: text)
    assert download.expected_sha256("root", BATCHES[0]) == "ab" * 32


def test_expected_sha256_rejects_an_empty_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(landing, "read_text", lambda source: "\n")
    with pytest.raises(ChecksumError, match="no SHA-256"):
        download.expected_sha256("root", BATCHES[0])


def test_fetch_rejects_a_wrong_checksum(sample_root: Path, tmp_path: Path) -> None:
    batch = BATCHES[0]
    sums = sample_root / download.dump_dir(batch) / f"{download.archive_name(batch)}.sha256"
    good = sums.read_text()
    sums.write_text("0" * 64)
    try:
        with pytest.raises(ChecksumError):
            download.fetch_dump(str(sample_root), batch, tmp_path)
        assert not (tmp_path / download.archive_name(batch)).exists()
        assert download.fetch_dump(str(sample_root), batch, tmp_path, verify=False).exists()
    finally:
        sums.write_text(good)


def test_download_lands_once_and_resumes(sample_root: Path, tmp_path: Path) -> None:
    store = MemoryStore()
    first = download.download(str(sample_root), BATCHES[:1], tmp_path, store)  # type: ignore[arg-type]
    assert first == BATCHES[:1]
    again = download.download(str(sample_root), BATCHES, tmp_path, store)  # type: ignore[arg-type]
    assert again == BATCHES[1:]
    assert download.landed_batches(store) == BATCHES  # type: ignore[arg-type]
    assert list(tmp_path.iterdir()) == []  # each archive is removed once landed


# Bronze


def test_extract_rejects_another_schema_sequence(tmp_path: Path) -> None:
    archive = tar_with({"dump/SCHEMA_SEQUENCE": b"2", "dump/0.parquet": b"x"}, tmp_path / "x.tar")
    with pytest.raises(bronze.DumpError, match="schema sequence '2'"):
        bronze.extract(archive, tmp_path)


def test_read_listens_rejects_other_columns(spark: SparkSession, tmp_path: Path) -> None:
    path = tmp_path / "other"
    spark.range(2).write.parquet(str(path))
    with pytest.raises(bronze.DumpError, match=r"columns \[\('id', 'bigint'\)\]"):
        bronze.read_listens(spark, path, "x")


def test_bronze_loads_each_dump_and_reruns_cleanly(
    spark: SparkSession, archives: dict[str, Path], members: Path, local_lake: Path
) -> None:
    counts = {b: bronze.run_bronze(spark, a, b, members) for b, a in archives.items()}
    assert counts == {BATCHES[0]: 4, BATCHES[1]: 0, BATCHES[2]: 4}
    assert bronze.run_bronze(spark, archives[BATCHES[0]], BATCHES[0], members) == 4
    assert bronze.loaded_batches(spark) == {BATCHES[0], BATCHES[2]}
    assert list(members.iterdir()) == []

    listens = spark.read.format("delta").load(bronze.bronze_path())
    assert listens.count() == 8
    types = dict(listens.dtypes)
    assert (types["listened_at"], types["user_id"], types["artist_credit_mbids"]) == (
        "timestamp",
        "bigint",
        "array<string>",
    )
    source = listens.where(F.col("_batch_id") == BATCHES[0]).select("_source_file").first()
    assert source and source[0] == (
        "listenbrainz-spark-dump-1-20260102-000002-incremental.tar:"
        "listenbrainz-spark-dump-1-20260102-000002-incremental/0.parquet"
    )


def test_loaded_batches_without_a_table(spark: SparkSession, local_lake: Path) -> None:
    assert bronze.loaded_batches(spark) == set()


# Silver


@pytest.fixture
def loaded(spark: SparkSession, archives: dict[str, Path], members: Path, local_lake: Path) -> None:
    for batch, archive in archives.items():
        bronze.run_bronze(spark, archive, batch, members)


def silver_listens(spark: SparkSession) -> DataFrame:
    return spark.read.format("delta").load(silver_path("listens"))


def append_copy(spark: SparkSession, batch_id: str, **columns: str) -> None:
    """Appends the first sample dump's bronze rows again, as another batch."""
    frame = (
        spark.read.format("delta")
        .load(bronze.bronze_path())
        .where(F.col("_batch_id") == BATCHES[0])
        .withColumn("_batch_id", F.lit(batch_id))
    )
    for name, value in columns.items():
        frame = frame.withColumn(name, F.lit(value))
    frame.write.format("delta").mode("append").save(bronze.bronze_path())


def test_silver_dedupes_and_cleans(spark: SparkSession, loaded: None) -> None:
    assert run_silver(spark) == {"listens": 7}
    listens = silver_listens(spark)
    resubmitted = listens.where(F.col("recording_msid") == msid(3)).collect()
    assert [(r["recording_name"], r["_batch_id"]) for r in resubmitted] == [
        ("Long Night (resubmitted)", BATCHES[2])
    ]
    unmatched = listens.where(F.col("recording_msid") == msid(4)).first()
    assert unmatched and (unmatched["recording_mbid"], unmatched["release_mbid"]) == (None, None)
    assert "created" not in listens.columns
    assert dict(listens.dtypes)["submitted_at"] == "timestamp"
    mbids = {r[0] for r in listens.select("recording_mbid").collect()}
    assert mbids == {mbid(10), mbid(11), mbid(12), mbid(13), UNKNOWN_RECORDING, None}
    mixed = listens.where(F.col("recording_msid") == msid(5)).first()
    assert mixed and mixed["release_mbid"] == MIXED_CASE_RELEASE.lower()


def test_silver_rejects_malformed_mbids(spark: SparkSession, loaded: None) -> None:
    append_copy(spark, "9-20260104-000002", recording_mbid="NOT-AN-MBID")
    with pytest.raises(SilverError, match=r"recording_mbid: \d+ values, e.g. \['not-an-mbid'"):
        run_silver(spark)


def test_silver_leaves_out_the_sample_once_real_dumps_exist(
    spark: SparkSession, loaded: None
) -> None:
    append_copy(spark, "2810-20261126-000002")
    assert run_silver(spark) == {"listens": 4}
    batches = {r[0] for r in silver_listens(spark).select("_batch_id").collect()}
    assert batches == {"2810-20261126-000002"}


def test_silver_tables_are_registered(spark: SparkSession, loaded: None) -> None:
    counts = run_silver(spark)
    spark.sql(f"DROP DATABASE IF EXISTS {DATABASE} CASCADE")
    register(spark, list(counts))
    assert spark.table(f"{DATABASE}.listens").count() == 7
