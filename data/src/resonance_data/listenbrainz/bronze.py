"""Bronze layer: ListenBrainz listens as delivered, one batch per incremental Spark dump.

The Spark dump's parquet files are already typed, so bronze keeps their columns and types as
they are (unlike the text sources, where bronze is all strings) and adds `_batch_id` (the dump),
`_source_file` (`<archive>:<member>`) and `_ingested_at`. Re-running a batch replaces only that
batch's rows. A dump whose SCHEMA_SEQUENCE or parquet schema is not the expected one is rejected.
"""

import shutil
import tarfile
from pathlib import Path

from delta.tables import DeltaTable
from pyspark.sql import DataFrame, SparkSession

from resonance_data.layers import with_lineage, write_bronze_batch
from resonance_data.spark import lake_uri

SCHEMA_SEQUENCE = 1

# Column name and Spark type of the Spark dump's listens, in file order.
LISTEN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("listened_at", "timestamp"),
    ("created", "timestamp"),
    ("user_id", "bigint"),
    ("recording_msid", "string"),
    ("artist_name", "string"),
    ("artist_credit_id", "bigint"),
    ("release_name", "string"),
    ("release_mbid", "string"),
    ("recording_name", "string"),
    ("recording_mbid", "string"),
    ("artist_credit_mbids", "array<string>"),
)
LISTEN_DDL = ", ".join(f"{name} {kind}" for name, kind in LISTEN_COLUMNS)


class DumpError(ValueError):
    """The archive is not the Spark dump we expect (schema sequence, parquet columns)."""


def bronze_path() -> str:
    return lake_uri("bronze", "listenbrainz", "listens")


def extract(archive: Path, outdir: Path) -> dict[str, Path]:
    """Writes the parquet members of the archive to outdir; returns member -> path.

    Raises DumpError if the dump's SCHEMA_SEQUENCE is not the one LISTEN_COLUMNS describe.
    """
    found: dict[str, Path] = {}
    schema: str | None = None
    with tarfile.open(archive, mode="r|*") as tar:
        for member in tar:
            name = member.name.split("/", 1)[-1]
            if not member.isfile():
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            if name == "SCHEMA_SEQUENCE":
                schema = handle.read().decode().strip()
            elif name.endswith(".parquet") and "/" not in name:
                target = outdir / name
                with handle, target.open("wb") as out:
                    shutil.copyfileobj(handle, out, 1 << 20)
                found[member.name] = target
    if schema != str(SCHEMA_SEQUENCE):
        raise DumpError(
            f"{archive.name}: schema sequence {schema!r}, listenbrainz/bronze.py expects "
            f"{SCHEMA_SEQUENCE}; check the new layout before updating LISTEN_COLUMNS"
        )
    return found


def read_listens(spark: SparkSession, path: Path, label: str) -> DataFrame:
    """One parquet file, checked against LISTEN_COLUMNS."""
    frame = spark.read.parquet(f"file://{path}")
    actual = [(field.name, field.dataType.simpleString()) for field in frame.schema.fields]
    if actual != list(LISTEN_COLUMNS):
        raise DumpError(f"{label}: columns {actual}, expected {list(LISTEN_COLUMNS)}")
    return frame


def run_bronze(spark: SparkSession, archive: Path, batch_id: str, workdir: Path) -> int:
    """Loads the listens of one dump into bronze; returns the rows stored for the batch."""
    label = f"listenbrainz.listens {archive.name}"
    files = extract(archive, workdir)
    frame = spark.createDataFrame([], LISTEN_DDL)
    frame = with_lineage(frame, batch_id, archive.name)
    for member, path in sorted(files.items()):
        listens = read_listens(spark, path, f"{label}:{member}")
        frame = frame.unionByName(with_lineage(listens, batch_id, f"{archive.name}:{member}"))
    rows = frame.count()
    stored = write_bronze_batch(frame, bronze_path(), batch_id, rows, "listenbrainz.listens")
    print(f"bronze listenbrainz.listens: {stored} rows (batch {batch_id}, {len(files)} files)")
    for path in files.values():
        path.unlink()
    return stored


def loaded_batches(spark: SparkSession) -> set[str]:
    """Batch ids with rows in bronze (a dump without listens never appears)."""
    if not DeltaTable.isDeltaTable(spark, bronze_path()):
        return set()
    frame = spark.read.format("delta").load(bronze_path())
    return {row[0] for row in frame.select("_batch_id").distinct().collect()}
