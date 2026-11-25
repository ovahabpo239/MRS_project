"""A tiny synthetic MusicBrainz full export with the layout of the real one.

Writes `<out>/LATEST` and `<out>/<dump>/{mbdump.tar.bz2, mbdump-derived.tar.bz2, SHA256SUMS}`,
so the download step reads and verifies it exactly like data.metabrainz.org. Names and numbers
are invented; the format copies the real files: headerless COPY text, `\\N` for NULL, escaped
tabs, newlines and backslashes, `t`/`f` booleans, timestamps with a `+00` offset.

    python -m resonance_data musicbrainz sample --out /tmp/mb_sample
"""

import hashlib
import io
import tarfile
from collections.abc import Iterable, Mapping
from pathlib import Path

from resonance_data.musicbrainz.tables import CORE, DERIVED, SCHEMA_SEQUENCE, SPECS

TS = "2024-01-02 03:04:05.123456+00"
Row = tuple[object, ...]


def mbid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def encode(value: object) -> str:
    """One field in PostgreSQL COPY text format."""
    if value is None:
        return r"\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    text = str(value)
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def copy_file(rows: Iterable[Row]) -> bytes:
    return "".join("\t".join(map(encode, row)) + "\n" for row in rows).encode()


def types(*names: str) -> list[Row]:
    return [(i, name, None, 0, None, mbid(900 + i)) for i, name in enumerate(names, start=1)]


ARTIST_NOTE = "Line one\nLine two with a \\ backslash"

# id gid name sort_name begin(y m d) end(y m d) type area gender comment edits_pending
# last_updated ended begin_area end_area
# fmt: off
ARTISTS: list[Row] = [
    (1, mbid(1), "Night Owl Trio", "Night Owl Trio", 1999, None, None, None, None, None,
     2, None, None, "", 0, TS, False, None, None),
    (2, mbid(2), "Ana\tSinger", "Singer, Ana", 1980, 5, 1, None, None, None,
     1, None, 2, ARTIST_NOTE, 0, TS, False, None, None),
    (3, mbid(3), "Quiet Machines", "Quiet Machines", 2001, None, None, 2015, None, None,
     2, None, None, "", 0, TS, True, None, None),
]
# fmt: on

CORE_ROWS: dict[str, list[Row]] = {
    "artist": ARTISTS,
    "artist_type": types("Person", "Group"),
    "gender": types("Male", "Female"),
    # id name artist_count ref_count created edits_pending gid
    "artist_credit": [
        (1, "Night Owl Trio", 1, 2, TS, 0, mbid(101)),
        (2, "Ana Singer feat. Quiet Machines", 2, 2, TS, 0, mbid(102)),
        (3, "Quiet Machines", 1, 3, TS, 0, mbid(103)),
    ],
    # artist_credit position artist name join_phrase
    "artist_credit_name": [
        (1, 0, 1, "Night Owl Trio", ""),
        (2, 0, 2, "Ana Singer", " feat. "),
        (2, 1, 3, "Quiet Machines", ""),
        (3, 0, 3, "Quiet Machines", ""),
    ],
    # id gid name artist_credit length comment edits_pending last_updated video
    "recording": [
        (10, mbid(10), "After Hours", 1, 215000, "", 0, TS, False),
        (11, mbid(11), "Tab\tTitle", 2, None, "demo", 0, TS, False),
        (12, mbid(12), "Long Night", 3, 300000, "", 0, TS, False),
        (13, mbid(13), "Live at Night", 1, 240000, "", 0, TS, True),
    ],
    # id gid name artist_credit type comment edits_pending last_updated
    "release_group": [
        (100, mbid(100), "After Hours", 1, 1, "", 0, TS),
        (101, mbid(101), "Ana Live", 2, 1, "", 0, TS),
        (102, mbid(102), "Long Night", 3, 2, "", 0, TS),
        (103, mbid(103), "Untitled", 3, None, "", 0, TS),
    ],
    "release_group_primary_type": types("Album", "Single"),
    "release_group_secondary_type": types("Compilation", "Live"),
    "release_group_secondary_type_join": [(101, 2, TS), (101, 1, TS)],
    # id gid name comment edits_pending last_updated
    "genre": [(1, mbid(201), "jazz", "", 0, TS), (2, mbid(202), "rock", "", 0, TS)],
}

DERIVED_ROWS: dict[str, list[Row]] = {
    "tag": [(1, "jazz", 3), (2, "rock", 1), (3, "seen live", 2)],
    "artist_tag": [(1, 1, 3, TS), (1, 3, 1, TS), (3, 2, 1, TS)],
    "recording_tag": [(10, 1, 2, TS), (12, 3, 1, TS)],
    "release_group_tag": [(100, 1, 1, TS)],
    "artist_meta": [(1, 80, 2), (2, None, None)],  # artist 3 has no row
    "recording_meta": [(10, 100, 1)],
    # id release_count first_release_date(y m d) rating rating_count
    "release_group_meta": [
        (100, 2, 2009, 1, 5, None, None),
        (101, 1, 2012, None, None, 60, 1),
        (102, 1, None, None, None, None, None),
        (103, 0, None, None, None, None, None),
    ],
}


def archive_bytes(tables: Mapping[str, list[Row]]) -> bytes:
    """A deterministic .tar.bz2 (fixed mtimes), so the sample's checksum never changes."""
    members = {
        "TIMESTAMP": f"{TS[:19]}+00\n".encode(),
        "SCHEMA_SEQUENCE": b"%d\n" % SCHEMA_SEQUENCE,
    }
    for name, rows in tables.items():
        if len(rows[0]) != len(SPECS[name].columns):
            raise ValueError(f"sample {name}: rows do not match the {name} columns")
        members[f"mbdump/{name}"] = copy_file(rows)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), 0
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def write_sample_dump(out: Path) -> str:
    """Writes the export root at `out`; returns the dump name (derived from the content)."""
    archives = {CORE: archive_bytes(CORE_ROWS), DERIVED: archive_bytes(DERIVED_ROWS)}
    sums = {name: hashlib.sha256(data).hexdigest() for name, data in archives.items()}
    dump = f"sample-{sums[CORE][:8]}"
    folder = out / dump
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in archives.items():
        (folder / name).write_bytes(data)
    (folder / "SHA256SUMS").write_text("".join(f"{sums[n]} *{n}\n" for n in archives))
    (out / "LATEST").write_text(f"{dump}\n")
    return dump
