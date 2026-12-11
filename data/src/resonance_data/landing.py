"""Fetches a source file, verifies its checksum and lands an immutable raw copy in the lake.

Shared by every source: FMA publishes a SHA-1, MusicBrainz and ListenBrainz publish SHA-256 sums.
"""

import hashlib
import http.client
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

from resonance_data.lake_s3 import LakeStore

USER_AGENT = "resonance-data/0.1"
# Seconds before each retry of a connection that failed. Covers DNS and Wi-Fi blips, which
# otherwise fail the whole Airflow task (retried only 10 minutes later). HTTP errors are final.
RETRY_DELAYS = (5, 30)
TIMEOUT = 120


class ChecksumError(RuntimeError):
    pass


class IncompleteDownload(RuntimeError):
    """The transfer broke off on every try."""


def digest_of(path: Path, algorithm: str = "sha1") -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def open_url(url: str) -> http.client.HTTPResponse:
    """Opens url, retrying after RETRY_DELAYS when the connection fails (not on HTTP errors)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for delay in (*RETRY_DELAYS, None):
        try:
            response: http.client.HTTPResponse = urllib.request.urlopen(request, timeout=TIMEOUT)
            return response
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError) as error:
            if delay is None:
                raise
            print(f"{url}: {error}; retrying in {delay} s")
            time.sleep(delay)
    raise AssertionError("unreachable")


def download(url: str, dest: Path) -> None:
    """Downloads url to dest, starting again after RETRY_DELAYS when the transfer breaks off.

    A connection that drops can end the body early without an error; the size is then checked
    against Content-Length, so a truncated file is retried rather than failing its checksum.
    """
    for delay in (*RETRY_DELAYS, None):
        try:
            with open_url(url) as response, dest.open("wb") as out:
                length = response.headers.get("Content-Length")
                shutil.copyfileobj(response, out, 1 << 20)
            size = dest.stat().st_size
            if length is None or size == int(length):
                return
            problem = f"got {size} of {length} bytes"
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, urllib.error.URLError):
                raise  # failed to connect: open_url has retried already

            problem = str(error) or type(error).__name__
        if delay is None:
            raise IncompleteDownload(f"{url}: {problem}")
        print(f"{url}: {problem}; downloading again in {delay} s")
        time.sleep(delay)


def read_text(source: str) -> str:
    """The text at a URL or local path (small files: LATEST pointers, checksum lists)."""
    if is_url(source):
        with open_url(source) as response:
            return str(response.read().decode())
    return Path(source).read_text()


def fetch(source: str, dest: Path, expected: str | None, algorithm: str = "sha1") -> str:
    """Copies a local path or downloads an http(s) URL to dest; returns its digest.

    Raises ChecksumError if `expected` is given and does not match; dest is removed then.
    """
    if is_url(source):
        download(source, dest)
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
