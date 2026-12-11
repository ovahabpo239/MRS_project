import hashlib
import io
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from resonance_data import landing
from resonance_data.fma import download


def test_fetch_copies_a_local_file_and_returns_its_sha1(
    sample_archive: Path, tmp_path: Path
) -> None:
    expected = hashlib.sha1(sample_archive.read_bytes(), usedforsecurity=False).hexdigest()
    dest = tmp_path / "copy.zip"
    assert download.fetch(str(sample_archive), dest, expected) == expected
    assert dest.read_bytes() == sample_archive.read_bytes()


def test_fetch_rejects_a_wrong_checksum_and_removes_the_file(
    sample_archive: Path, tmp_path: Path
) -> None:
    dest = tmp_path / "copy.zip"
    with pytest.raises(download.ChecksumError):
        download.fetch(str(sample_archive), dest, "0" * 40)
    assert not dest.exists()


def test_fetch_without_expected_checksum_skips_verification(
    sample_archive: Path, tmp_path: Path
) -> None:
    assert download.fetch(str(sample_archive), tmp_path / "copy.zip", None)


def _flaky_urlopen(failures: list[Exception]) -> Any:
    def urlopen(request: urllib.request.Request, timeout: float) -> Any:
        if failures:
            raise failures.pop(0)
        return io.BytesIO(b"ok")

    return urlopen


def test_open_url_retries_a_failed_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    dns = urllib.error.URLError("Temporary failure in name resolution")
    monkeypatch.setattr(urllib.request, "urlopen", _flaky_urlopen([dns, dns]))
    monkeypatch.setattr(landing, "RETRY_DELAYS", (0, 0))
    with landing.open_url("https://example.org/x") as response:
        assert response.read() == b"ok"


def test_open_url_gives_up_after_the_last_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    dns = urllib.error.URLError("Temporary failure in name resolution")
    monkeypatch.setattr(urllib.request, "urlopen", _flaky_urlopen([dns, dns, dns]))
    monkeypatch.setattr(landing, "RETRY_DELAYS", (0, 0))
    with pytest.raises(urllib.error.URLError):
        landing.open_url("https://example.org/x")


def test_open_url_does_not_retry_an_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    missing = urllib.error.HTTPError("https://example.org/x", 404, "Not Found", Message(), None)
    monkeypatch.setattr(urllib.request, "urlopen", _flaky_urlopen([missing]))
    with pytest.raises(urllib.error.HTTPError):
        landing.open_url("https://example.org/x")


class _Response(io.BytesIO):
    def __init__(self, body: bytes, length: int) -> None:
        super().__init__(body)
        self.headers = {"Content-Length": str(length)}


def test_download_starts_again_after_a_truncated_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bodies = [_Response(b"half", 8), _Response(b"complete", 8)]
    monkeypatch.setattr(landing, "open_url", lambda url: bodies.pop(0))
    monkeypatch.setattr(landing, "RETRY_DELAYS", (0, 0))
    landing.download("https://example.org/x", tmp_path / "x")
    assert (tmp_path / "x").read_bytes() == b"complete"


def test_download_gives_up_when_every_body_is_truncated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(landing, "open_url", lambda url: _Response(b"half", 8))
    monkeypatch.setattr(landing, "RETRY_DELAYS", (0, 0))
    with pytest.raises(landing.IncompleteDownload, match="got 4 of 8 bytes"):
        landing.download("https://example.org/x", tmp_path / "x")


def test_batch_id_and_key() -> None:
    sha = download.FMA_METADATA_SHA1
    assert download.batch_id_for(sha) == "f0df49ffe5f2"
    assert download.raw_key("f0df49ffe5f2") == "bronze/fma/_raw/f0df49ffe5f2/fma_metadata.zip"
