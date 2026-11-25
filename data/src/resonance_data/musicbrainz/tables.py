"""The MusicBrainz tables we load, with their column order.

The dump files are headerless PostgreSQL COPY output, so the column order has to come from the
schema: admin/sql/CreateTables.sql in metabrainz/musicbrainz-server, for SCHEMA_SEQUENCE 31.
Which archive holds which table is MusicBrainz::Server::Constants (@CORE_TABLE_LIST,
@DERIVED_TABLE_LIST). A dump with another schema sequence is rejected rather than misread.
"""

from dataclasses import dataclass

SCHEMA_SEQUENCE = 31

CORE = "mbdump.tar.bz2"  # CC0: the core entities
DERIVED = "mbdump-derived.tar.bz2"  # CC BY-NC-SA 3.0: tags, ratings, annotations
ARCHIVES = (CORE, DERIVED)

TYPE_COLUMNS = "id name parent child_order description gid"
TAG_COLUMNS = "tag count last_updated"


@dataclass(frozen=True)
class TableSpec:
    name: str  # bronze table name; the archive member is `mbdump/<name>`
    archive: str
    columns: tuple[str, ...]

    @property
    def member(self) -> str:
        return f"mbdump/{self.name}"


def _spec(name: str, archive: str, columns: str) -> TableSpec:
    return TableSpec(name, archive, tuple(columns.split()))


TABLES = (
    _spec(
        "artist",
        CORE,
        "id gid name sort_name begin_date_year begin_date_month begin_date_day end_date_year "
        "end_date_month end_date_day type area gender comment edits_pending last_updated ended "
        "begin_area end_area",
    ),
    _spec("artist_type", CORE, TYPE_COLUMNS),
    _spec("gender", CORE, TYPE_COLUMNS),
    _spec("artist_credit", CORE, "id name artist_count ref_count created edits_pending gid"),
    _spec("artist_credit_name", CORE, "artist_credit position artist name join_phrase"),
    _spec(
        "recording",
        CORE,
        "id gid name artist_credit length comment edits_pending last_updated video",
    ),
    _spec(
        "release_group",
        CORE,
        "id gid name artist_credit type comment edits_pending last_updated",
    ),
    _spec("release_group_primary_type", CORE, TYPE_COLUMNS),
    _spec("release_group_secondary_type", CORE, TYPE_COLUMNS),
    _spec("release_group_secondary_type_join", CORE, "release_group secondary_type created"),
    _spec("genre", CORE, "id gid name comment edits_pending last_updated"),
    _spec("tag", DERIVED, "id name ref_count"),
    _spec("artist_tag", DERIVED, f"artist {TAG_COLUMNS}"),
    _spec("recording_tag", DERIVED, f"recording {TAG_COLUMNS}"),
    _spec("release_group_tag", DERIVED, f"release_group {TAG_COLUMNS}"),
    _spec("artist_meta", DERIVED, "id rating rating_count"),
    _spec("recording_meta", DERIVED, "id rating rating_count"),
    _spec(
        "release_group_meta",
        DERIVED,
        "id release_count first_release_date_year first_release_date_month "
        "first_release_date_day rating rating_count",
    ),
)

SPECS = {spec.name: spec for spec in TABLES}
