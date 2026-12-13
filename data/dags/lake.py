"""The lake pipelines (spec 7.1, ADR-0007).

Every task runs one `make data-*` target of the repository, which starts the `data` container
(Spark, Delta, dbt) through the host's Docker daemon. The DAGs therefore hold no pipeline logic:
a task does exactly what the same target does by hand, with the same memory cap.

A gold task is a `dbt build`, so a failing dbt test fails the task. The DAG stops there and its
asset is not updated, so `build_training_sets` does not run on bad data. A task that still fails
after its retry raises an alert (`alert` below).

    ingest_fma            manual (the FMA archive does not change): bronze, silver, gold
    ingest_musicbrainz    monthly: the latest full export, bronze, silver, gold
    ingest_listenbrainz   daily: the dumps of the last 3 dates not loaded yet, silver, gold
    build_training_sets   when any source's gold changes: FMA-MusicBrainz crosswalk, ML marts
    build_event_tables    daily: the app's streamed events, silver, gold
    quality_report        daily: source freshness and the row-count bounds
    lake_maintenance      daily: VACUUM silver and gold, keeping one day of old versions
"""

import json
import logging
import os
import time
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, Asset

REPO = os.environ.get("REPO_DIR", "/repo")

# Where a task that failed for good (after its retry) is reported: an OTLP log record through the
# collector to Loki, which the Grafana rule `lake-task-failed` alerts on
# (platform/observability/grafana/provisioning/alerting/lake.yaml), and ALERT_WEBHOOK_URL if set
# (any endpoint taking a JSON {"text": ...} POST, e.g. Slack or ntfy).
OTLP_LOGS_URL = os.environ.get("OTLP_LOGS_URL", "http://otel-collector:4318/v1/logs")
ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "")

log = logging.getLogger(__name__)


def _post(url: str, payload: dict[str, Any]) -> None:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    urllib.request.urlopen(request, timeout=10).close()


def alert(context: Any) -> None:
    """on_failure_callback: reports the failed task; never raises (the stack may be down)."""
    ti = context["ti"]
    text = f"lake task failed: {ti.dag_id}.{ti.task_id} (run {ti.run_id}, try {ti.try_number})"
    log.error(text)
    attributes = {"dag_id": ti.dag_id, "task_id": ti.task_id, "run_id": ti.run_id}
    record = {
        "timeUnixNano": str(time.time_ns()),
        "severityNumber": 17,
        "severityText": "ERROR",
        "body": {"stringValue": text},
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
    }
    service = {"key": "service.name", "value": {"stringValue": "resonance-lake"}}
    otlp = {
        "resourceLogs": [
            {"resource": {"attributes": [service]}, "scopeLogs": [{"logRecords": [record]}]}
        ]
    }
    targets: list[tuple[str, dict[str, Any]]] = [(OTLP_LOGS_URL, otlp)]
    if ALERT_WEBHOOK_URL:
        targets.append((ALERT_WEBHOOK_URL, {"text": text}))
    for url, payload in targets:
        try:
            _post(url, payload)
        except OSError as error:
            log.warning("alert to %s not delivered: %s", url, error)


FMA_GOLD = Asset("s3://lake/gold/fma")
MB_GOLD = Asset("s3://lake/gold/musicbrainz")
LB_GOLD = Asset("s3://lake/gold/listenbrainz")
TRAINING_SETS = Asset("s3://lake/gold/ml")

COMMON = {
    "start_date": datetime(2026, 12, 1),
    "catchup": False,
    "max_active_runs": 1,
    "default_args": {
        "retries": 1,
        "retry_delay": timedelta(minutes=10),
        "on_failure_callback": alert,
    },
}


def make(
    target: str,
    *,
    outlets: tuple[Asset, ...] = (),
    hours: float = 2,
    makefile: str = "Makefile",
    **variables: str,
) -> BashOperator:
    """A task running `make <target>` in the repository, with make variables (e.g. DAYS=3)."""
    assignments = " ".join(f"{name}={value}" for name, value in variables.items())
    return BashOperator(
        task_id=target.removeprefix("data-").replace("-", "_"),
        bash_command=f"make -C {REPO} -f {makefile} {target} {assignments}".rstrip(),
        outlets=list(outlets),
        execution_timeout=timedelta(hours=hours),
    )


with DAG("ingest_fma", schedule=None, tags=["lake", "fma"], **COMMON):
    make("data-fma-bronze") >> make("data-fma-silver") >> make("data-fma-gold", outlets=(FMA_GOLD,))

# A new full export comes out twice a week; monthly is enough for a catalog. About an hour,
# mostly the 8 GB download and bz2 decompression.
with DAG("ingest_musicbrainz", schedule="@monthly", tags=["lake", "musicbrainz"], **COMMON):
    (
        make("data-mb-bronze", hours=3)
        >> make("data-mb-silver")
        >> make("data-mb-gold", outlets=(MB_GOLD,))
    )

# The dump index keeps about two weeks and the download skips dumps already landed, so DAYS=3
# catches up after a missed day or two. Silver is rebuilt from every dump (about 25 min today).
with DAG("ingest_listenbrainz", schedule="@daily", tags=["lake", "listenbrainz"], **COMMON):
    (
        make("data-lb-bronze", DAYS="3")
        >> make("data-lb-silver")
        >> make("data-lb-gold", outlets=(LB_GOLD,))
    )

# The crosswalk needs FMA and MusicBrainz, the ML marts MusicBrainz and ListenBrainz. Both are
# rebuilt whenever one source's gold changes; the crosswalk costs about 3 minutes.
with DAG(
    "build_training_sets",
    schedule=(FMA_GOLD | MB_GOLD | LB_GOLD),
    tags=["lake", "ml"],
    **COMMON,
):
    make("data-crosswalk") >> make("data-ml", outlets=(TRAINING_SETS,))

# The app's plays, skips and likes, for training. Reads what the streaming job has written so far;
# the job keeps running.
with DAG("build_event_tables", schedule="@daily", tags=["lake", "events"], **COMMON):
    make("data-events-silver") >> make("data-events-gold")

# Separate from the builds, so a stale source is reported even on days nothing was loaded.
with DAG("quality_report", schedule="0 6 * * *", tags=["lake", "quality"], **COMMON):
    freshness = make("data-freshness")
    row_counts = BashOperator(
        task_id="row_counts",
        bash_command=f"make -C {REPO} data-dbt ARGS='test --select test_name:row_count_between'",
        execution_timeout=timedelta(hours=1),
    )
    freshness >> row_counts

# Every ListenBrainz run rewrites its 21 GB silver table, so Delta's default week of retention
# would keep about 150 GB of old files. One day is enough to recover from a bad build.
with DAG("lake_maintenance", schedule="0 5 * * *", tags=["lake"], **COMMON):
    make("data-vacuum", makefile="ops.mk", RETAIN_HOURS="24")
