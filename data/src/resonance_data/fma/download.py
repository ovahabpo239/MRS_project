"""Fetches fma_metadata.zip, verifies it and lands an immutable raw copy in the lake.

The landing key is derived from the file's SHA-1, so landing the same file twice is a no-op and
every bronze row can be traced to the exact bytes it came from.
"""

from pathlib import Path

from resonance_data import landing
from resonance_data.lake_s3 import LakeStore
from resonance_data.landing import ChecksumError

__all__ = ["ChecksumError", "batch_id_for", "fetch", "land", "raw_key", "sha1_of"]

# Source: https://github.com/mdeff/fma (README, "Data" and "Checksums")
FMA_METADATA_URL = "https://os.unil.cloud.switch.ch/fma/fma_metadata.zip"
FMA_METADATA_SHA1 = "f0df49ffe5f2a6008d7dc83c6915b31835dfe733"

RAW_PREFIX = "bronze/fma/_raw"
LATEST_KEY = f"{RAW_PREFIX}/LATEST"
ARCHIVE_NAME = "fma_metadata.zip"


def sha1_of(path: Path) -> str:
    return landing.digest_of(path, "sha1")


def fetch(source: str, dest: Path, expected_sha1: str | None) -> str:
    """Copies a local path or downloads an http(s) URL to dest; returns the SHA-1.

    Raises ChecksumError if expected_sha1 is given and does not match; dest is removed then.
    """
    return landing.fetch(source, dest, expected_sha1, "sha1")


def batch_id_for(sha1: str) -> str:
    return sha1[:12]


def raw_key(batch_id: str) -> str:
    return f"{RAW_PREFIX}/{batch_id}/{ARCHIVE_NAME}"


def land(archive: Path, sha1: str, store: LakeStore) -> str:
    """Uploads the archive under its batch id (once) and marks it as the latest batch."""
    batch_id = batch_id_for(sha1)
    landing.land_once(store, archive, raw_key(batch_id))
    store.put_text(LATEST_KEY, batch_id)
    return batch_id
