"""A tiny synthetic ListenBrainz `incremental/` root with the layout of the real one.

Three dumps over two dates: two with listens and an empty twin (no parquet), as the real index
has every day. Each is `<root>/listenbrainz-dump-<batch>-incremental/` holding the Spark dump tar
and its `.sha256`, so the download step reads and verifies it like data.metabrainz.org. The
recording MBIDs are those of the MusicBrainz sample, so the gold join is exercised end to end.
Users, names and times are invented. Writing parquet needs Spark (the image has no pyarrow).

    python -m resonance_data listenbrainz sample --out /tmp/lb_sample
"""

import hashlib
import io
import shutil
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

from pyspark.sql import SparkSession

from resonance_data.listenbrainz.bronze import LISTEN_DDL, SCHEMA_SEQUENCE
from resonance_data.listenbrainz.download import archive_name, dump_dir
from resonance_data.musicbrainz.sample import mbid


def msid(n: int) -> str:
    return f"10000000-0000-4000-8000-{n:012d}"


UNKNOWN_RECORDING = "00000000-0000-4000-8000-999999999999"
MIXED_CASE_RELEASE = "Abcdef00-0000-4000-B000-00000000000F"


def listen(
    user: int,
    at: str,
    n: int,
    recording: str | None,
    created: str,
    name: str = "After Hours",
    release_mbid: str | None = None,
) -> tuple[object, ...]:
    """A row in LISTEN_COLUMNS order."""
    return (
        datetime.fromisoformat(at),
        datetime.fromisoformat(created),
        user,
        msid(n),
        "Night Owl Trio",
        1,
        "After Hours",
        release_mbid,
        name,
        recording,
        [mbid(1)],
    )


DAY1 = "2026-01-02 00:00:01"
DAY2 = "2026-01-03 00:00:01"

# batch -> listens; None means a dump without parquet (the one-second twin).
DUMPS: dict[str, list[tuple[object, ...]] | None] = {
    "1-20260102-000002": [
        listen(1, "2026-01-01 10:00:00", 1, mbid(10), DAY1),
        listen(1, "2026-01-01 11:00:00", 2, mbid(10), DAY1),
        listen(2, "2026-01-01 12:00:00", 3, mbid(12), DAY1, name="Long Night"),
        listen(2, "2026-01-01 13:00:00", 4, None, DAY1, name="Unmatched", release_mbid=""),
    ],
    "2-20260102-000003": None,
    "3-20260103-000002": [
        # Some clients send MBIDs in mixed case; silver lowercases them.
        listen(1, "2026-01-02 09:00:00", 5, mbid(13), DAY2, "Live at Night", MIXED_CASE_RELEASE),
        # The same listen as user 2's at 12:00, submitted again a day later: the latest wins.
        listen(2, "2026-01-01 12:00:00", 3, mbid(12), DAY2, name="Long Night (resubmitted)"),
        # An old listen imported now, and one whose recording is not in MusicBrainz.
        listen(3, "2025-12-31 23:30:00", 6, mbid(11), DAY2, name="Tab\tTitle"),
        listen(1, "2026-01-02 10:00:00", 7, UNKNOWN_RECORDING, DAY2, name="Merged away"),
    ],
}


def write_parquet(spark: SparkSession, rows: list[tuple[object, ...]], path: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        spark.createDataFrame(rows, LISTEN_DDL).coalesce(1).write.parquet(str(out))
        shutil.copyfile(next(out.glob("part-*.parquet")), path)


def write_tar(members: dict[str, bytes | Path], path: Path) -> None:
    with tarfile.open(path, "w") as tar:
        for name, data in members.items():
            if isinstance(data, Path):
                tar.add(data, arcname=name)
                continue
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def write_sample_dumps(spark: SparkSession, root: Path) -> list[str]:
    """Writes the sample `incremental/` root; returns its batch ids, oldest first."""
    for batch, rows in DUMPS.items():
        directory = root / dump_dir(batch)
        directory.mkdir(parents=True, exist_ok=True)
        top = archive_name(batch).removesuffix(".tar")
        members: dict[str, bytes | Path] = {
            f"{top}/SCHEMA_SEQUENCE": str(SCHEMA_SEQUENCE).encode(),
            f"{top}/START_TIMESTAMP": b"2026-01-01 00:00:00.000000+00:00",
            f"{top}/END_TIMESTAMP": b"2026-01-02 00:00:00.000000+00:00",
        }
        with tempfile.TemporaryDirectory() as tmp:
            if rows is not None:
                members[f"{top}/0.parquet"] = Path(tmp) / "0.parquet"
                write_parquet(spark, rows, Path(tmp) / "0.parquet")
            archive = directory / archive_name(batch)
            write_tar(members, archive)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        (directory / f"{archive.name}.sha256").write_text(digest)
    return list(DUMPS)
