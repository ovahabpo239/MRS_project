"""The Airflow DAGs of data/dags load and keep their shape (ADR-0007).

Runs in the Airflow image: `make airflow-test`. The data image has no Airflow, so `make data-test`
skips this module.
"""

from pathlib import Path
from typing import Any

import pytest

dagbag = pytest.importorskip("airflow.dag_processing.dagbag")

DAGS = Path(__file__).resolve().parents[1] / "dags"
EXPECTED = {
    "ingest_fma",
    "ingest_musicbrainz",
    "ingest_listenbrainz",
    "build_training_sets",
    "build_event_tables",
    "quality_report",
    "lake_maintenance",
}


@pytest.fixture(scope="module")
def bag() -> Any:
    # The examples stay out through AIRFLOW__CORE__LOAD_EXAMPLES=false (docker-compose.yml).
    return dagbag.DagBag(dag_folder=str(DAGS))


def test_dags_load_without_import_errors(bag: Any) -> None:
    assert bag.import_errors == {}
    assert set(bag.dag_ids) == EXPECTED


def test_every_task_runs_a_make_target(bag: Any) -> None:
    """The pipeline logic stays in the repository; a task only calls make."""
    for dag_id in EXPECTED:
        for task in bag.dags[dag_id].tasks:
            assert task.bash_command.startswith("make -C "), (dag_id, task.task_id)


def test_every_task_alerts_when_it_fails(bag: Any) -> None:
    for dag_id in EXPECTED:
        for task in bag.dags[dag_id].tasks:
            callbacks = task.on_failure_callback
            if not isinstance(callbacks, list):
                callbacks = [callbacks]
            names = [callback.__name__ for callback in callbacks]
            assert "alert" in names, (dag_id, task.task_id)


def test_each_source_gold_triggers_the_training_sets(bag: Any) -> None:
    """The last task of each ingest DAG emits the asset build_training_sets is scheduled on."""
    condition = bag.dags["build_training_sets"].timetable.asset_condition
    watched = {asset.uri for asset in condition.objects}
    emitted = set()
    for dag_id in ("ingest_fma", "ingest_musicbrainz", "ingest_listenbrainz"):
        (last,) = bag.dags[dag_id].leaves
        emitted |= {asset.uri for asset in last.outlets}
    assert emitted == watched
