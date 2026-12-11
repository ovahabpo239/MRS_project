"""The HTTP models and the Avro schema on the topic describe the same event."""

import io
import json
import typing
from datetime import UTC, datetime
from uuid import uuid4

import fastavro

from ingest.events import EventIn, EventType, to_record
from ingest.publisher import default_schema_path

SCHEMA = json.loads(default_schema_path().read_text())


def field(name: str) -> dict[str, typing.Any]:
    (found,) = [f for f in SCHEMA["fields"] if f["name"] == name]
    return dict(found)


def test_every_http_event_type_is_in_the_schema() -> None:
    symbols = field("event_type")["type"]["symbols"]
    # "unknown" is the schema's default for readers on an older version; clients never send it.
    assert set(typing.get_args(EventType)) == set(symbols) - {"unknown"}


def test_a_record_round_trips_through_the_schema() -> None:
    event = EventIn(
        event_id=uuid4(),
        event_type="skip",
        user_id="u-1",
        track_id="fma:2",
        position_ms=12_000,
        occurred_at=datetime.now(UTC).replace(microsecond=0),
        client={"app": "web", "version": "0.1.0"},  # type: ignore[arg-type]
    )
    ingested_at = datetime.now(UTC).replace(microsecond=0)
    parsed = fastavro.parse_schema(SCHEMA)
    buffer = io.BytesIO()
    fastavro.schemaless_writer(buffer, parsed, to_record(event, ingested_at))
    buffer.seek(0)
    back = fastavro.schemaless_reader(buffer, parsed, parsed)
    # The uuid logical type is written as a string and read back as a UUID.
    assert back == to_record(event, ingested_at) | {"event_id": event.event_id}
