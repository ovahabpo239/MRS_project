"""Fetches ListenBrainz incremental Spark dumps, verifies them and lands immutable raw copies.

ListenBrainz publishes one incremental dump per day under `incremental/`, as directories named
`listenbrainz-dump-<n>-<YYYYMMDD-HHMMSS>-incremental/`. Each holds the listens submitted in that
window twice: a JSON dump (with user names) and a Spark dump, a plain tar of parquet files whose
listens already carry the MusicBrainz IDs ListenBrainz matched. We use the Spark dump only.

`<n>-<YYYYMMDD-HHMMSS>` is the batch id. Every day also has a near-empty twin dump (a one-second
window, no parquet); it is landed like the others and simply has no listens. The index keeps
about two weeks of dumps and has no LATEST pointer, so batches are picked by date. A source is
the `incremental/` root, as a URL or a local directory.
"""

import os
import re
from pathlib import Path

from resonance_data import landing
from resonance_data.lake_s3 import LakeStore
from resonance_data.landing import ChecksumError

INCREMENTAL_URL = "https://data.metabrainz.org/pub/musicbrainz/listenbrainz/incremental"

RAW_PREFIX = "bronze/listenbrainz/_raw"

BATCH = re.compile(r"^\d+-\d{8}-\d{6}$")
DUMP_DIR = re.compile(r"listenbrainz-dump-(\d+-\d{8}-\d{6})-incremental")


def check_batch(batch: str) -> str:
    """The batch id becomes a key prefix and part of a SQL predicate."""
    if not BATCH.match(batch):
        raise ValueError(
            f"unexpected ListenBrainz dump {batch!r}, expected e.g. 2810-20261126-000002"
        )
    return batch


def dump_dir(batch: str) -> str:
    return f"listenbrainz-dump-{batch}-incremental"


def archive_name(batch: str) -> str:
    return f"listenbrainz-spark-dump-{batch}-incremental.tar"


def raw_key(batch: str) -> str:
    return f"{RAW_PREFIX}/{batch}/{archive_name(batch)}"


def dump_number(batch: str) -> int:
    return int(batch.split("-", 1)[0])


def list_dumps(source: str) -> list[str]:
    """Batch ids of every incremental dump at the source, oldest first."""
    if landing.is_url(source):
        names = DUMP_DIR.findall(landing.read_text(f"{source}/"))
    else:
        names = [m.group(1) for m in map(DUMP_DIR.fullmatch, os.listdir(source)) if m]
    return sorted(set(names), key=dump_number)


def recent(batches: list[str], days: int) -> list[str]:
    """The batches of the `days` most recent dates (a date can have more than one dump)."""
    if days < 1:
        raise ValueError(f"days must be at least 1, got {days}")
    dates = sorted({batch.split("-")[1] for batch in batches})[-days:]
    return [batch for batch in batches if batch.split("-")[1] in dates]


def expected_sha256(source: str, batch: str) -> str:
    """The digest in `<archive>.sha256`: either just the hex, or sha256sum's `<hex>  <file>`."""
    text = landing.read_text(f"{source}/{dump_dir(batch)}/{archive_name(batch)}.sha256")
    digest = text.split()[0].lower() if text.strip() else ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ChecksumError(f"{batch}: no SHA-256 in {archive_name(batch)}.sha256")
    return digest


def fetch_dump(source: str, batch: str, workdir: Path, verify: bool = True) -> Path:
    """Downloads (or copies) the Spark dump of one batch to workdir; returns its path.

    With verify, the archive must match its .sha256 file, otherwise ChecksumError.
    """
    expected = expected_sha256(source, batch) if verify else None
    url = f"{source}/{dump_dir(batch)}/{archive_name(batch)}"
    print(f"fetching {url}")
    path = workdir / archive_name(batch)
    landing.fetch(url, path, expected, "sha256")
    return path


def landed_batches(store: LakeStore) -> list[str]:
    """Batch ids whose raw archive is in the lake, oldest first."""
    batches = set()
    for key in store.list_keys(f"{RAW_PREFIX}/"):
        parts = key[len(RAW_PREFIX) + 1 :].split("/")
        if len(parts) == 2 and BATCH.match(parts[0]) and parts[1] == archive_name(parts[0]):
            batches.add(parts[0])
    return sorted(batches, key=dump_number)


def download(
    source: str, batches: list[str], workdir: Path, store: LakeStore, verify: bool = True
) -> list[str]:
    """Fetches and lands each batch not landed yet, one at a time; returns the batches landed.

    One archive is on local disk at a time, and an interrupted run resumes where it stopped.
    """
    landed = []
    for batch in map(check_batch, batches):
        if store.exists(raw_key(batch)):
            print(f"already landed: {batch}")
            continue
        path = fetch_dump(source, batch, workdir, verify)
        landing.land_once(store, path, raw_key(batch))
        path.unlink()
        landed.append(batch)
    return landed
