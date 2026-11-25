"""Fetches one MusicBrainz full export, verifies it and lands immutable raw copies in the lake.

A full export is a directory named after its creation time (e.g. 20261118-002316) with the
archives and a SHA256SUMS file; `LATEST` names the newest one. The directory name is the batch
id: exports are immutable and published with checksums, and the core and derived archives of one
export belong to the same batch. A source is the export root, as a URL or a local directory.
"""

import re
from pathlib import Path

from resonance_data import landing
from resonance_data.lake_s3 import LakeStore
from resonance_data.landing import ChecksumError
from resonance_data.musicbrainz.tables import ARCHIVES

DUMP_URL = "https://data.metabrainz.org/pub/musicbrainz/data/fullexport"

RAW_PREFIX = "bronze/musicbrainz/_raw"
LATEST_KEY = f"{RAW_PREFIX}/LATEST"

DUMP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def latest_dump(source: str) -> str:
    return check_dump_name(landing.read_text(f"{source}/LATEST").strip())


def check_dump_name(dump: str) -> str:
    """The dump name becomes a batch id, a key prefix and part of a SQL predicate."""
    if not DUMP_NAME.match(dump):
        raise ValueError(f"unexpected dump name {dump!r}")
    return dump


def parse_sums(text: str) -> dict[str, str]:
    """`<hex> *<file>` or `<hex>  <file>` lines (sha256sum output) as {file: hex}."""
    sums = {}
    for line in text.splitlines():
        if line.strip():
            digest, name = line.split(maxsplit=1)
            sums[name.lstrip("*")] = digest.lower()
    return sums


def raw_key(dump: str, archive: str) -> str:
    return f"{RAW_PREFIX}/{dump}/{archive}"


def fetch_dump(source: str, dump: str, workdir: Path, verify: bool = True) -> dict[str, Path]:
    """Downloads (or copies) the archives of one dump to workdir; returns archive -> path.

    With verify, every archive must match its SHA256SUMS entry, otherwise ChecksumError.
    """
    sums = parse_sums(landing.read_text(f"{source}/{dump}/SHA256SUMS")) if verify else {}
    paths = {}
    for archive in ARCHIVES:
        expected = sums.get(archive)
        if verify and not expected:
            raise ChecksumError(f"{source}/{dump}/SHA256SUMS has no entry for {archive}")
        print(f"fetching {source}/{dump}/{archive}")
        paths[archive] = workdir / archive
        landing.fetch(f"{source}/{dump}/{archive}", paths[archive], expected, "sha256")
    return paths


def land(paths: dict[str, Path], dump: str, store: LakeStore) -> str:
    """Uploads every archive of the dump (once) and marks the dump as the latest batch."""
    for archive, path in paths.items():
        landing.land_once(store, path, raw_key(dump, archive))
    store.put_text(LATEST_KEY, dump)
    return dump
