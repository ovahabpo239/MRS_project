# Airflow for the lake pipelines (ADR-0007). A task runs a `make data-*` target, which starts the
# `data` container (Spark, Delta, dbt) through the host's Docker daemon, so this image needs only
# make and the Docker CLI with its compose plugin on top of Airflow.
#
# Compose must be the host's version (`make airflow-up` passes it): each version hashes a service's
# config differently, so a `make lake-up` from the host after one from Airflow (or the reverse)
# would recreate the lake container, under any Spark job running at the time.
ARG COMPOSE_VERSION=5.8.0
FROM docker:29.1-cli AS docker-cli
FROM docker/compose-bin:v${COMPOSE_VERSION} AS compose

FROM apache/airflow:slim-3.4.0-python3.12

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends make \
    && rm -rf /var/lib/apt/lists/*
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=compose /docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
# The SQLite database and the logs (the airflow-state volume, which copies this ownership).
RUN mkdir -p /opt/airflow/state && chown airflow:root /opt/airflow/state

USER airflow
# BashOperator lives in the standard provider; pinned by Airflow's constraints for this release.
# pytest runs the DAG import test (data/tests/test_dags.py, `make airflow-test`).
RUN pip install --no-cache-dir "apache-airflow==3.4.0" apache-airflow-providers-standard pytest \
    --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-3.4.0/constraints-3.12.txt"
