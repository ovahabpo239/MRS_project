"""Bronze layer: the MusicBrainz tables we use, as delivered, as Delta tables with lineage.

Every column is a string (COPY escapes decoded, `\\N` as NULL). Each table carries `_batch_id`
(the dump name), `_source_file` (`<archive>:<member>`) and `_ingested_at`. Re-running a batch
replaces only that batch's rows, so bronze is idempotent and keeps earlier dumps.
"""

import tempfile
from collections.abc import Mapping
from pathlib import Path

from pyspark.sql import SparkSession

from resonance_data.layers import with_lineage, write_bronze_batch
from resonance_data.musicbrainz import pgdump
from resonance_data.musicbrainz.tables import TABLES
from resonance_data.spark import lake_uri


def bronze_path(table: str) -> str:
    return lake_uri("bronze", "musicbrainz", table)


def run_bronze(spark: SparkSession, archives: Mapping[str, Path], batch_id: str) -> dict[str, int]:
    """Loads every table we use from the dump's archives into bronze; returns rows per table."""
    counts: dict[str, int] = {}
    for archive, path in archives.items():
        specs = [spec for spec in TABLES if spec.archive == archive]
        with tempfile.TemporaryDirectory() as tmp:
            files = pgdump.extract(path, [spec.member for spec in specs], Path(tmp))
            for spec in specs:
                label = f"musicbrainz.{spec.name}"
                frame, rows = pgdump.read_table(spark, files[spec.member], spec.columns, label)
                lineage = with_lineage(frame, batch_id, f"{archive}:{spec.member}")
                counts[spec.name] = write_bronze_batch(
                    lineage, bronze_path(spec.name), batch_id, rows, label
                )
                files[spec.member].unlink()
                print(f"bronze {label}: {rows} rows (batch {batch_id})")
    return counts
