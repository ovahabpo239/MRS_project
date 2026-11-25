"""Reads the PostgreSQL COPY text files inside a MusicBrainz dump archive.

Format: one row per line, fields separated by a tab, `\\N` for NULL, and backslash escapes for
the characters that would break the format (`\\\\`, `\\t`, `\\n`, `\\r`, `\\b`, `\\f`, `\\v`).
Real tabs and newlines therefore only ever separate fields and rows, so Spark can split lines
on them; decoding the escapes is part of parsing, as unquoting is for CSV.
"""

import shutil
import tarfile
from collections.abc import Iterable
from pathlib import Path

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from resonance_data.musicbrainz.tables import SCHEMA_SEQUENCE

ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
# Stands in for an escaped backslash while the other escapes are decoded. PostgreSQL text
# cannot contain NUL, so it never collides with real data.
SENTINEL = "\u0000"


class DumpError(ValueError):
    """The archive is not the dump we expect (schema, missing table, malformed row)."""


def extract(archive: Path, members: Iterable[str], outdir: Path) -> dict[str, Path]:
    """Streams the archive once and writes the wanted members to outdir; returns member -> path.

    Raises DumpError if the archive's SCHEMA_SEQUENCE is not the one the column lists are for,
    or if a wanted member is missing.
    """
    wanted = set(members)
    found: dict[str, Path] = {}
    schema: str | None = None
    # "r|bz2" reads the archive as a stream: the 7 GB core dump is never fully on disk twice.
    with tarfile.open(archive, mode="r|bz2") as tar:
        for member in tar:
            if member.name == "SCHEMA_SEQUENCE":
                handle = tar.extractfile(member)
                schema = handle.read().decode().strip() if handle else None
            elif member.name in wanted and member.isfile():
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                target = outdir / member.name.replace("/", "__")
                with handle, target.open("wb") as out:
                    shutil.copyfileobj(handle, out, 1 << 20)
                found[member.name] = target
    if schema != str(SCHEMA_SEQUENCE):
        raise DumpError(
            f"{archive.name}: schema sequence {schema!r}, the column lists are for "
            f"{SCHEMA_SEQUENCE}; update musicbrainz/tables.py from CreateTables.sql"
        )
    missing = sorted(wanted - found.keys())
    if missing:
        raise DumpError(f"{archive.name}: missing members {missing}")
    return found


def copy_text(value: Column) -> Column:
    """Decodes one COPY text field: `\\N` is NULL, escapes become the characters they stand for."""
    decoded = F.regexp_replace(value, r"\\\\", SENTINEL)
    for code, char in ESCAPES.items():
        decoded = F.regexp_replace(decoded, r"\\" + code, char)
    decoded = F.regexp_replace(decoded, SENTINEL, r"\\")
    return (
        F.when(value == r"\N", F.lit(None))
        .when(F.instr(value, "\\") == 0, value)
        .otherwise(decoded)
    )


def read_table(
    spark: SparkSession, path: Path, columns: tuple[str, ...], label: str
) -> tuple[DataFrame, int]:
    """The rows of one COPY file as string columns, and how many there are.

    Raises DumpError if a row does not have exactly one field per column.
    """
    lines = spark.read.option("lineSep", "\n").text(f"file://{path}")
    fields = F.split(F.col("value"), "\t", -1)
    ragged = lines.select(F.size(fields).alias("n"), F.col("value")).where(
        F.col("n") != len(columns)
    )
    first = ragged.first()
    if first is not None:
        raise DumpError(
            f"{label}: {ragged.count()} rows without {len(columns)} fields, e.g. "
            f"{first['n']} fields in {first['value'][:200]!r}"
        )
    frame = lines.select(
        *(copy_text(fields.getItem(i)).alias(name) for i, name in enumerate(columns))
    )
    return frame, lines.count()
