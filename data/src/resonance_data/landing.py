"""Fetches a source file, verifies its checksum and lands an immutable raw copy in the lake.

Shared by every source: FMA publishes a SHA-1, MusicBrainz and ListenBrainz publish SHA-256 sums.
"""

import hashlib
import shutil
import urllib.request
from pathlib import Path

from resonance_data.lake_s3 import LakeStore

USER_AGENT = "resonance-data/0.1"


class ChecksumError(RuntimeError):
    pass


def digest_of(path: Path, algorithm: str = "sha1") -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def read_text(source: str) -> str:
    """The text at a URL or local path (small files: LATEST pointers, checksum lists)."""
    if is_url(source):
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request) as response:
            return str(response.read().decode())
    return Path(source).read_text()


def fetch(source: str, dest: Path, expected: str | None, algorithm: str = "sha1") -> str:
    """Copies a local path or downloads an http(s) URL to dest; returns its digest.

    Raises ChecksumError if `expected` is given and does not match; dest is removed then.
    """
    if is_url(source):
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request) as response, dest.open("wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
    else:
        shutil.copyfile(source, dest)
    actual = digest_of(dest, algorithm)
    if expected and actual != expected:
        dest.unlink()
        raise ChecksumError(f"{source}: {algorithm} {actual} != expected {expected}")
    return actual


def land_once(store: LakeStore, path: Path, key: str) -> bool:
    """Uploads path to key unless the key exists (raw copies never change); True if uploaded."""
    if store.exists(key):
        print(f"already landed at {key}")
        return False
    store.upload(path, key)
    print(f"landed {path.name} at {key}")
    return True
