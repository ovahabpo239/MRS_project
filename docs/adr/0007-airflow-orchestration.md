# ADR-0007: Airflow orchestrates the lake, and its tasks call the existing make targets

- **Status:** accepted
- **Date:** 2026-12-06

## Context

Phase 1 needs scheduled, dependency-aware pipelines (spec 7.1, section 10): MusicBrainz
monthly, ListenBrainz daily, FMA once, then the cross-source marts and quality checks, with
"quality failures block downstream DAGs". The spec names Airflow and asks (11.1 #2) why Airflow
and when Dagster would win.

The pipeline already exists as `make data-*` targets that run the `data` container (Spark, Delta
and dbt in one session against a Derby metastore). Two constraints shape the orchestrator:

- **One job at a time.** Derby takes a single connection, and the workstation (14.6 GB of RAM)
  has room for one 5 GB Spark container next to everything else.
- **Little memory to spare.** A long-running orchestrator must stay around 1 GB and must not be
  part of `make up`.

## Decision

- **Airflow 3.4 in standalone mode**: scheduler, API server, DAG processor and triggerer in one
  container, SQLite metadata, LocalExecutor, `parallelism = 1`. It runs under its own compose
  profile (`make airflow-up`, UI on :5007), capped at 1.5 GB; it uses about 850 MB at rest.
- **Tasks run `make` targets, not Python.** Each task is a BashOperator running one target
  (`make data-lb-silver`, ...). The target starts the `data` container through the host's Docker
  socket, so a task does exactly what the same command does by hand, with the same memory cap.
  The DAG file (`data/dags/lake.py`) holds the schedule and the dependencies and nothing else.
- **dbt tests are the quality gate.** Each gold task is a `dbt build`, so a failing test fails the
  task, and the asset it would update (`s3://lake/gold/<source>`) is not emitted.
  `build_training_sets` is scheduled on those assets, so it never runs on gold that failed its tests.
- **DAGs:** `ingest_fma` (manual), `ingest_musicbrainz` (monthly), `ingest_listenbrainz` (daily),
  `build_training_sets` (on any source's gold asset), `quality_report` (daily freshness and row
  counts) and `lake_maintenance` (daily VACUUM). They are created paused.

## Alternatives considered

| Option | Why not (or when we would choose it instead) |
|---|---|
| Dagster | Its asset model fits a lakehouse better than tasks do: lineage, per-asset materialization history and partitions are built in, and dbt models become assets one to one. It would win in a team that thinks in tables rather than jobs, or that wants per-model lineage in the UI. Airflow is the spec's choice, is what most data-engineering job postings ask for, and with Airflow 3's assets covers the scheduling we need. |
| Airflow with Postgres and the Celery or Kubernetes executor | The production layout, and what MWAA or Astronomer would run in the cloud. Locally it adds a database, a broker and workers for parallelism we cannot use (one Spark job at a time). The DAG file does not change between the two. |
| DockerOperator, or Python tasks importing `resonance_data` | DockerOperator would repeat the compose settings (env, volumes, memory cap) in Python, and importing the package would put Spark into the Airflow image. Calling `make` keeps one definition of each step. |
| cron calling `make` | Enough for a schedule, but no dependencies between sources, no retries, no run history and no asset-triggered runs. |

## Consequences

- The Docker socket is mounted into the Airflow container, which gives it root on the host. That
  is acceptable for a local workstation only; in the cloud, tasks become EMR Serverless or
  Kubernetes jobs and the socket goes away.
- The repository is mounted at its host path (`REPO_DIR`, set by the Makefile), because the `data`
  container's bind mounts are resolved by the host's Docker daemon.
- Airflow's one-task limit does not cover `make data-*` run by hand: a manual job and an
  Airflow task can still collide on the Derby metastore, and the second one fails. Pause the
  DAGs before working by hand. A Postgres-backed Hive metastore would remove this limit; the
  cloud pass (Glue Data Catalog) removes it anyway.
- `parallelism = 1` serializes everything: a 1-hour MusicBrainz load delays the daily
  ListenBrainz run. That matches the hardware, not a design goal.
- ListenBrainz silver is rebuilt from every dump on each daily run (about 25 min, 21 GB rewritten,
  growing every day). Before the daily DAG runs unattended for long, silver should become
  incremental (append the new dumps' partition, MERGE resubmissions). Until then,
  `lake_maintenance` vacuums with a 24-hour retention, so the old versions do not fill the disk.
- The spec's `materialize_features` (Feast) DAG belongs to Phase 2.
