"""Publishing events to Kafka as Avro in the Confluent wire format (ADR-0008).

The producer serializes with the schema this service was built with (EVENT_SCHEMA_PATH) and only
looks up its id: schemas are registered by `schema-init`, never by a producer, so a schema the
registry does not know fails here instead of reaching consumers.

    KAFKA_BOOTSTRAP       broker list (default localhost:5021, the host port of `make stream-up`)
    SCHEMA_REGISTRY_URL   registry (default http://localhost:5022)
    EVENT_SCHEMA_PATH     the .avsc file (default: data/schemas/events/user_event.avsc of the repo)
"""

import logging
import os
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

from confluent_kafka import KafkaError, Message, Producer
from confluent_kafka.schema_registry import SchemaRegistryClient
from confluent_kafka.schema_registry.avro import AvroSerializer
from confluent_kafka.serialization import MessageField, SerializationContext

from ingest.events import EventIn, to_record

TOPIC = "events.user.v1"
SUBJECT = f"{TOPIC}-value"
# A request waits this long for the broker's acks before it answers 503.
FLUSH_TIMEOUT_S = 10.0
READY_TIMEOUT_S = 2.0

log = logging.getLogger("ingest")


def default_schema_path() -> Path:
    """The schema in the repository: apps/ingest/src/ingest/ is four levels below its root."""
    return Path(__file__).resolve().parents[4] / "data" / "schemas" / "events" / "user_event.avsc"


class PublishError(RuntimeError):
    """Some events were not acknowledged by the broker."""


class Publisher(Protocol):
    def publish(self, events: Sequence[EventIn], ingested_at: datetime) -> None: ...

    def ready(self) -> bool: ...

    def close(self) -> None: ...


class KafkaPublisher:
    def __init__(self, bootstrap: str, registry_url: str, schema_path: Path) -> None:
        self._registry = SchemaRegistryClient({"url": registry_url})
        self._serializer = AvroSerializer(
            self._registry,
            schema_path.read_text(),
            conf={"auto.register.schemas": False},
        )
        self._context = SerializationContext(TOPIC, MessageField.VALUE)
        self._producer = Producer(
            {
                "bootstrap.servers": bootstrap,
                "client.id": "ingest",
                # acks=all and no duplicates from the producer's own retries.
                "enable.idempotence": True,
                "acks": "all",
                "linger.ms": 5,
                "compression.type": "lz4",
            }
        )

    @classmethod
    def from_env(cls) -> "KafkaPublisher":
        path = os.environ.get("EVENT_SCHEMA_PATH")
        return cls(
            bootstrap=os.environ.get("KAFKA_BOOTSTRAP", "localhost:5021"),
            registry_url=os.environ.get("SCHEMA_REGISTRY_URL", "http://localhost:5022"),
            schema_path=Path(path) if path else default_schema_path(),
        )

    def publish(self, events: Sequence[EventIn], ingested_at: datetime) -> None:
        """Produces the events keyed by user_id and waits until the broker acknowledged them."""
        failures: list[KafkaError] = []

        def on_delivery(error: KafkaError | None, message: Message) -> None:
            if error is not None:
                failures.append(error)

        for event in events:
            value = self._serializer(to_record(event, ingested_at), self._context)
            self._producer.produce(
                TOPIC, key=event.user_id.encode(), value=value, on_delivery=on_delivery
            )
        # flush() also waits for other requests' messages; acks are milliseconds apart locally.
        pending = self._producer.flush(FLUSH_TIMEOUT_S)
        if pending or failures:
            raise PublishError(f"{pending} pending, {len(failures)} failed: {failures[:3]}")

    def ready(self) -> bool:
        """The schema is registered and the topic exists on a reachable broker."""
        try:
            self._registry.get_latest_version(SUBJECT)
            metadata = self._producer.list_topics(TOPIC, timeout=READY_TIMEOUT_S)
        except Exception as error:  # any failure means not ready; the probe must not raise
            log.warning("not ready", extra={"error": str(error)})
            return False
        topic = metadata.topics.get(TOPIC)
        return topic is not None and topic.error is None

    def close(self) -> None:
        self._producer.flush(FLUSH_TIMEOUT_S)
