# Daily targets. Rarely used ones (bootstrap, nuke, resets, image builds) are in ops.mk:
# `make -f ops.mk <target>`.
.PHONY: up down logs test lint fmt web-dev web-deps web-migrate web-lint web-test web-test-int \
	lake-up lake-down data-dbt data-lint data-test data-fma-bronze data-fma-silver data-fma \
	data-mb-bronze data-mb-silver data-mb data-lb-bronze data-lb-silver data-lb data-crosswalk \
	data-ml data-events-silver data-events-gold data-events data-freshness data-fma-gold \
	data-mb-gold data-lb-gold airflow-up airflow-down airflow-test \
	stream-up stream-down stream-logs stream-once stream-e2e catalog-seed kafka \
	cloud-init cloud-plan cloud-up cloud-creds cloud-down \
	kind-up kind-down gitops-up k8s-ports platform-lint

COMPOSE ?= docker compose
CLOUD_ENV ?= dev
TF_ENV = terraform -chdir=infra/terraform/aws/envs/$(CLOUD_ENV)

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=100

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy apps

fmt:
	uv run ruff check --fix .
	uv run ruff format .

# Web app (apps/web). Requires Node 24 and `npm ci` in apps/web.
web-dev: web-deps
	npm --prefix apps/web run dev

# Only the web app's dependencies (database + mail catcher), for `npm run dev` on the host.
web-deps:
	$(COMPOSE) --profile web up -d --wait web-db mailpit

web-migrate: web-deps
	npm --prefix apps/web run db:migrate

# Runs against a separate `web_test` database: the tests truncate tables, so never `web`.
web-test-int: web-deps
	$(COMPOSE) exec -T web-db sh -c 'psql -U web -d postgres -tc "SELECT 1 FROM pg_database WHERE datname = '"'"'web_test'"'"'" | grep -q 1 || psql -U web -d postgres -c "CREATE DATABASE web_test"'
	DATABASE_URL=postgres://web:web-local-only@localhost:5018/web_test npm --prefix apps/web run test:int

web-lint:
	npm --prefix apps/web run lint
	npm --prefix apps/web run typecheck
	npm --prefix apps/web run format:check

web-test:
	npm --prefix apps/web test

# Data platform (data/). The lake is a local S3 (RustFS, console on :5020); Spark, Delta and dbt
# run in the `data` image, because the host has no Java. See data/README.md.
LAKE = $(COMPOSE) --profile lake
DATA_RUN = $(LAKE) run --rm

lake-up:
	$(LAKE) up -d --wait lake
	$(LAKE) run --rm lake-init

lake-down:
	$(LAKE) stop lake

# Any dbt command in the Spark session, e.g. `make data-dbt ARGS="build"`.
data-dbt: lake-up
	$(DATA_RUN) data dbt $(ARGS)

data-lint:
	$(DATA_RUN) --no-deps --entrypoint ruff data check .
	$(DATA_RUN) --no-deps --entrypoint ruff data format --check .
	$(DATA_RUN) --no-deps --entrypoint mypy data src tests

# Includes the landing test, which needs the lake (it is skipped when the lake is not running).
data-test: lake-up
	$(DATA_RUN) --entrypoint python data -m pytest

# Shuffle partitions of the big sources, the settings their real dumps load with (data/README.md);
# SPARK_SHUFFLE_PARTITIONS overrides them. FMA keeps the compose default (8).
MB_SPARK = SPARK_SHUFFLE_PARTITIONS=$(or $(SPARK_SHUFFLE_PARTITIONS),128)
LB_SPARK = SPARK_SHUFFLE_PARTITIONS=$(or $(SPARK_SHUFFLE_PARTITIONS),256)

# dbt --vars: VARS as given, otherwise `{sample: true}` with SOURCE=sample, which skips the
# row-count bounds that only the real data meets.
DBT_VARS = $(if $(VARS),--vars '$(VARS)',$(if $(filter sample,$(SOURCE)),--vars '{sample: true}'))

# The download half of the data-*-bronze targets. Archives already landed are never downloaded
# again; OFFLINE=1 skips the step altogether, so bronze loads what is landed (the latest FMA and
# MusicBrainz batch, every ListenBrainz dump), e.g. to rebuild on a slow connection.
DOWNLOAD = $(if $(OFFLINE),@echo "OFFLINE=1 skips:",$(DATA_RUN))

# Download the real FMA metadata (342 MiB, SHA-1 verified), land it, then load bronze.
# SOURCE=sample uses the synthetic archive (seconds); SOURCE=<zip or url> SHA1=none another one.
data-fma-bronze: lake-up
	$(DOWNLOAD) data fma download $(if $(SOURCE),--source $(SOURCE)) $(if $(SHA1),--sha1 $(SHA1))
	$(DATA_RUN) data fma bronze

# Type, validate and split the latest bronze batch into silver (silver_fma.* in the metastore).
data-fma-silver: lake-up
	$(DATA_RUN) data fma silver

# The FMA gold marts and their dbt tests.
data-fma-gold: lake-up
	$(DATA_RUN) data dbt build --select source:silver_fma+ $(CROSS_SOURCE) $(DBT_VARS)

# FMA end to end: bronze, silver, gold.
data-fma: data-fma-bronze data-fma-silver data-fma-gold

# Fetch a MusicBrainz full export (default: LATEST; several GB, SHA-256 verified), land it, then
# load bronze. SOURCE=sample uses the synthetic export; DUMP=<name> picks an older export.
data-mb-bronze: lake-up
	$(DOWNLOAD) data musicbrainz download $(if $(SOURCE),--source $(SOURCE)) $(if $(DUMP),--dump $(DUMP))
	$(DATA_RUN) data musicbrainz bronze

# Type, validate and conform the latest bronze dump into silver (silver_musicbrainz.*).
data-mb-silver: lake-up
	$(MB_SPARK) $(DATA_RUN) data musicbrainz silver

# The MusicBrainz gold marts and their dbt tests. The ListenBrainz marts also depend on
# dim_mb_recording; data-lb-gold builds those.
data-mb-gold: lake-up
	$(MB_SPARK) $(DATA_RUN) data dbt build --select source:silver_musicbrainz+ \
		--exclude source:silver_listenbrainz+ $(CROSS_PATHS) $(DBT_VARS)

# MusicBrainz end to end: bronze, silver, gold.
data-mb: data-mb-bronze data-mb-silver data-mb-gold

# Fetch the ListenBrainz incremental Spark dumps of the last DAYS dates (default 7; 0.5-1 GB a
# day, SHA-256 verified), land the ones not landed yet, then load the new ones into bronze.
# SOURCE=sample uses the synthetic dumps; DUMP=<n-YYYYMMDD-HHMMSS> fetches one dump.
data-lb-bronze: lake-up
	$(DOWNLOAD) data listenbrainz download $(if $(SOURCE),--source $(SOURCE)) $(if $(DAYS),--days $(DAYS)) $(if $(DUMP),--dump $(DUMP))
	$(DATA_RUN) data listenbrainz bronze

# Rebuild silver from every bronze dump (silver_listenbrainz.listens).
data-lb-silver: lake-up
	$(LB_SPARK) $(DATA_RUN) data listenbrainz silver

# The ListenBrainz gold marts and their dbt tests. Needs the MusicBrainz gold marts (make data-mb)
# for the recording join.
data-lb-gold: lake-up
	$(LB_SPARK) $(DATA_RUN) data dbt build --select source:silver_listenbrainz+ $(CROSS_SOURCE) $(DBT_VARS)

# ListenBrainz end to end: bronze, silver, gold.
data-lb: data-lb-bronze data-lb-silver data-lb-gold

# Marts that join several sources, built after the per-source ones (data-fma, data-mb, data-lb).
# The per-source targets leave them out, so each source still builds on its own.
CROSS_PATHS = path:models/marts/crosswalk path:models/marts/ml path:models/marts/events
CROSS_SOURCE = --exclude $(CROSS_PATHS)

# FMA track -> MusicBrainz recording (needs data-fma and data-mb).
data-crosswalk: lake-up
	$(DATA_RUN) data dbt build --select path:models/marts/crosswalk $(DBT_VARS)

# Time-split training set, user features and sessions (needs data-mb and data-lb). Pin the split
# with VARS='{train_end: "2026-11-24 00:00:00", valid_end: "2026-11-26 00:00:00"}'.
# Two tasks, not four: with four, sorting one heavy user's listens (983k) per task ran the 3g heap
# out of memory; with two it peaks just under the 5g container cap (about 10 min).
data-ml: lake-up
	SPARK_MASTER='$(or $(SPARK_MASTER),local[2])' SPARK_SHUFFLE_PARTITIONS=$(or $(SPARK_SHUFFLE_PARTITIONS),256) \
		$(DATA_RUN) data dbt build --select path:models/marts/ml $(DBT_VARS)

# The app's events from bronze/events (the streaming job) into silver_events.events, one row per
# event. Safe while the job runs. SOURCE=sample writes synthetic events if the lake has none.
data-events-silver: lake-up
	$(if $(filter sample,$(SOURCE)),$(DATA_RUN) data events sample)
	$(DATA_RUN) data events silver

# events_play, events_skip and events_like with their dbt tests (needs data-fma).
data-events-gold: lake-up
	$(DATA_RUN) data dbt build --select source:silver_events+ $(DBT_VARS)

data-events: data-events-silver data-events-gold

# How old the loaded MusicBrainz export and the newest ListenBrainz listen are (thresholds in
# dbt/resonance/models/sources.yml). Fails when a source is past its error threshold.
data-freshness: lake-up
	$(DATA_RUN) data dbt source freshness

# Airflow (ADR-0007), UI on http://localhost:5007; DAGs in data/dags/, created paused. Its tasks
# run the data-* targets above through the host's Docker, one at a time. Not part of `make up`:
# it holds about 1 GB (capped at AIRFLOW_MEM_LIMIT, default 1500m) on top of the Spark jobs.
# The repo is mounted at its host path and the container joins the Docker socket's group; its
# compose plugin is built at the host's version (data/airflow/Dockerfile says why).
export REPO_DIR := $(CURDIR)
export DOCKER_GID := $(shell stat -c %g /var/run/docker.sock 2>/dev/null)
export AIRFLOW_COMPOSE_VERSION := $(shell docker compose version --short 2>/dev/null)
AIRFLOW = $(COMPOSE) --profile airflow

airflow-up: lake-up
	$(AIRFLOW) up -d --build --wait airflow

airflow-down:
	$(AIRFLOW) stop airflow

# The DAG import test (data/tests/test_dags.py) in the Airflow image; needs neither the lake nor a
# running Airflow. --noconftest: data/tests/conftest.py imports Spark, which this image lacks.
airflow-test:
	$(AIRFLOW) run --rm --no-deps --build --entrypoint python airflow \
		-m pytest --noconftest -p no:cacheprovider $(REPO_DIR)/data/tests/test_dags.py

# Event streaming (docs/phase-2.md, ADR-0008): Kafka on localhost:5021, the schema registry on
# http://localhost:5022, ingest on http://localhost:5023/docs. stream-up creates the topics and
# registers data/schemas (both idempotent), then starts the Spark streaming job, which writes to the
# lake and Redis, and feed, which serves the online features on http://localhost:5001/docs.
# Not part of `make up`: about 4.4 GB of caps (KAFKA_MEM_LIMIT 1g, KARAPACE_MEM_LIMIT 400m,
# INGEST_MEM_LIMIT 256m, REDIS_MEM_LIMIT 256m, STREAM_MEM_LIMIT 2500m).
STREAM = $(COMPOSE) --profile stream

stream-up: lake-up
	$(STREAM) up -d --wait kafka karapace redis
	$(STREAM) run --rm kafka-init
	$(STREAM) run --rm schema-init
	$(STREAM) up -d --build --wait ingest
	$(STREAM) up -d --build stream
	$(STREAM) up -d --build --no-deps --wait feed

# Leaves feed running: it also belongs to `make up`.
stream-down:
	$(STREAM) stop stream ingest karapace kafka redis

# Logs of the streaming job: a progress line per query every minute.
stream-logs:
	$(STREAM) logs -f stream

# The streaming job once over what is in the topic, then stops (backfill; also CI-sized check).
stream-once: lake-up
	$(STREAM) run --rm --no-deps stream stream events --once

# The exit criterion of Phase 2: 200 events through ingest, each visible in feed in under 60 s.
# Needs `make stream-up`. Takes about a minute and prints p50, p95 and max.
stream-e2e:
	python3 data/src/resonance_data/streaming/e2e.py

# Copies about 500 popular FMA tracks from the gold marts (`make data-fma`) into Postgres
# catalog.tracks, for the web app's /resonance page. Safe to repeat. LIMIT=<n> changes the number.
catalog-seed: lake-up
	$(COMPOSE) --profile data up -d --wait postgres
	$(DATA_RUN) data catalog seed --limit $(or $(LIMIT),500)

# Any kafka-*.sh tool against the broker, e.g.
# `make kafka ARGS="kafka-console-consumer.sh --topic events.user.v1 --from-beginning"`.
kafka:
	$(STREAM) exec kafka sh -c 'cd /opt/kafka/bin && ./$(firstword $(ARGS)) --bootstrap-server localhost:9092 $(wordlist 2,$(words $(ARGS)),$(ARGS))'

# Cloud (infra/terraform/aws). Needs `aws configure`. See infra/README.md for the layers.
cloud-init:
	$(TF_ENV) init -input=false -reconfigure -backend-config=../../backend.hcl

cloud-plan: cloud-init
	$(TF_ENV) plan

cloud-up: cloud-init
	$(TF_ENV) apply

# Runs the environment's own get_credentials output.
cloud-creds: cloud-init
	eval "$$($(TF_ENV) output -raw get_credentials)"

cloud-down: cloud-init
	$(TF_ENV) destroy

# Kubernetes and GitOps (platform/). K8S_ENV=local is the kind cluster from `make kind-up`;
# K8S_ENV=dev is EKS from `make cloud-up cloud-creds`. See platform/README.md.
K8S_ENV ?= local
REVISION ?= main
ARGOCD_CHART_VERSION := 10.10.5
KIND_CLUSTER := resonance
KUBE_CONTEXT_local := kind-$(KIND_CLUSTER)
KUBE_CONTEXT_dev := eks-resonance-dev
KUBE_CONTEXT = $(KUBE_CONTEXT_$(K8S_ENV))
KUBECTL = kubectl --context $(KUBE_CONTEXT)
KUBECONFORM = kubeconform -strict -summary -schema-location default \
	-schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'

kind-up:
	kind create cluster --config platform/kind/cluster.yaml

kind-down:
	kind delete cluster --name $(KIND_CLUSTER)

# Installs Argo CD and the environment's root app; Git drives everything after that. The patch
# always runs so a later `REVISION=main` really resets a cluster that once followed a branch.
gitops-up:
	@test -n "$(KUBE_CONTEXT)" || { echo "Unknown K8S_ENV=$(K8S_ENV); use local or dev"; exit 1; }
	helm upgrade --install argocd oci://ghcr.io/argoproj/argo-helm/argo-cd --version $(ARGOCD_CHART_VERSION) \
		--kube-context $(KUBE_CONTEXT) --namespace argocd --create-namespace \
		-f platform/argocd/values.yaml --wait --timeout 10m
	$(KUBECTL) apply -f platform/envs/$(K8S_ENV)/root.yaml
	$(KUBECTL) -n argocd patch application root --type merge \
		-p '{"spec":{"source":{"targetRevision":"$(REVISION)","helm":{"parameters":[{"name":"targetRevision","value":"$(REVISION)"}]}}}}'

# Argo CD on :5004, Grafana on :5005, feed on :5006 until Ctrl-C. Same on kind and EKS.
k8s-ports:
	@echo "Argo CD http://localhost:5004 | Grafana http://localhost:5005 | feed http://localhost:5006/docs"
	$(KUBECTL) -n argocd port-forward svc/argocd-server 5004:80 & \
	$(KUBECTL) -n observability port-forward svc/grafana 5005:3000 & \
	$(KUBECTL) -n resonance port-forward svc/feed 5006:80 & \
	wait

# What CI runs on platform/ changes. Needs helm and kubeconform.
platform-lint:
	helm lint --strict platform/charts/feed platform/argocd/apps --set env=local
	for env in local dev; do \
		helm template root platform/argocd/apps -f platform/envs/$$env/apps.yaml | $(KUBECONFORM) || exit 1; \
		helm template feed platform/charts/feed -f platform/envs/$$env/feed.yaml | $(KUBECONFORM) || exit 1; \
	done
	kubectl kustomize platform/observability | $(KUBECONFORM)
	for env in local dev; do $(KUBECONFORM) platform/envs/$$env/root.yaml || exit 1; done
