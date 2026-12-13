# ADR-0008: Events go through Kafka with Avro schemas, and Spark Structured Streaming turns them into features

- **Status:** accepted
- **Date:** 2026-12-11

## Context

Phase 2's exit criterion (spec §10) is "a click in the UI becomes an online feature in under
60 s". The spec (§5, §7.1) names Kafka (MSK in the cloud) with a schema registry, and a
streaming job writing session and recency features to Redis and the events to the lake. It also
asks for watermarks and idempotent upserts to handle late and duplicate events.

Two local constraints carry over from ADR-0007:

- **Memory.** The workstation has 14.6 GB. A batch Spark job takes 5 GB and Airflow 1.5 GB, so
  the streaming stack has to fit in about 5 GB.
- **One Derby connection.** The Hive metastore of the batch jobs accepts a single client, so a
  long-running streaming job cannot use it.

The slice is planned in [docs/phase-2.md](../phase-2.md).

## Decision

- **Apache Kafka 4, one KRaft node** (`apache/kafka`, 512 MB heap, capped at 1 GB), under its own
  compose profile (`make stream-up`). It speaks the same protocol as MSK, so clients and Spark
  code do not change in the cloud, and it needs no ZooKeeper. Topics are created by `kafka-init`
  with explicit settings; auto-creation is off.
- **Karapace as the schema registry.** It implements the Confluent Schema Registry API under
  Apache 2.0 and uses about 110 MB. Producers use the Confluent serializers, and the streaming job
  reads the Confluent wire format (a magic byte and a 4-byte schema id before the Avro body).
- **Avro, one topic per event family.** `events.user.v1` carries every user interaction, with an
  `event_type` enum, keyed by `user_id` so that one user's events stay in order. Schemas live in
  `data/schemas/` and are registered by `schema-init`, never auto-registered by producers.
- **`FULL_TRANSITIVE` compatibility.** Producers and the streaming job each keep the schema they
  started with, so a new version must be readable by old consumers (forward) as well as read old
  data (backward). New fields are therefore optional with a default, and the event-type enum has
  a default symbol (`unknown`) for types an old reader does not know.
- **Spark Structured Streaming** runs in its own `stream` container (the `data` image, about
  2.5 GB). It writes to the lake by path, not through the metastore, so it never takes the Derby
  connection. Each micro-batch (`foreachBatch`, every 5 s) does two things:
  - appends to Delta `bronze/events` with `txnAppId`/`txnVersion`, so a retried batch is not
    written twice;
  - updates the features in Redis, together with a marker per event id in one transaction, so a
    replayed batch changes nothing.
  `withWatermark` plus `dropDuplicatesWithinWatermark(event_id)` drops duplicates within
  10 minutes. The watermark is on `ingested_at` (server time), not `occurred_at`: a retried or
  redelivered event arrives close to the original in server time, while a client that was
  offline sends old `occurred_at` values, and a watermark on those would drop its events as late.
- **Rows the job cannot read are kept, not dropped.** Spark's `from_avro` takes the schema it is
  given as the writer's schema, so the job decodes only rows with its own schema id. Rows with
  another id, without the registry's framing, or that do not decode go raw to
  `bronze/events_rejected` with a reason. A schema change then shows up there until the job is
  redeployed with the new schema, instead of stopping the stream.

## Alternatives considered

| Option | Why not (or when we would choose it instead) |
|---|---|
| Redpanda | One binary with a built-in registry, and lighter than Kafka plus a registry. We would choose it for a laptop-only demo. Apache Kafka is what MSK runs and what job postings name, and its memory fits the budget (about 470 MB measured). |
| Confluent Schema Registry | The reference implementation, but it is a second JVM (about 500 MB or more) under the Confluent Community License. Karapace serves the same API, so switching later changes only an image. |
| Glue Schema Registry (AWS) | The native choice next to MSK, but it has its own serializers and wire format, and no local emulator. We would revisit this together with MSK in the cloud phase. |
| JSON Schema or Protobuf | JSON is easier to read in a console, but larger and slower to decode in Spark. Protobuf has no first-class Spark reader in the version we use. Avro has `from_avro` in Spark and the registry's compatibility checks. |
| Flink | The stronger stream processor: true per-event processing, rich state and timers. It would win in a team that runs streaming as a core product. Here it would add a second engine next to Spark, and a JobManager plus TaskManager do not fit the memory budget. A 5-second micro-batch is far inside the 60 s target. |
| A plain Python consumer | The lightest option, and it would meet the latency target. But the watermark, dedup, checkpointing and exactly-once lake writes would all be hand-written, and the job would share no code with the batch layers. |
| Kafka Streams | A JVM library inside a service. It would mean a JVM codebase in a Python repository, and it writes to Kafka rather than to Delta. |

## Consequences

- `make stream-up` adds about 0.6 GB at rest (Kafka 470 MB, Karapace 110 MB, measured), and the
  Spark streaming container about 2.5 GB more. During a full MusicBrainz load, stop `stream` if
  `docker stats` shows pressure.
- Schema changes are reviewed as code (`data/schemas/`). An incompatible change fails
  `schema-init` with HTTP 409 instead of breaking consumers at runtime.
- Event-time correctness rests on client clocks (`occurred_at`). `ingested_at` is kept alongside
  to measure latency and to spot clock skew.
- Kafka warns that topic names mixing `.` and `_` can collide in metric names. Event topics use
  dots only; `_schemas` is Karapace's.
- In the cloud this becomes MSK (spec §11.1 #3, MSK Serverless versus Strimzi, still open) and EMR
  Serverless or Spark on Kubernetes for the streaming job. The registry choice is revisited then.
