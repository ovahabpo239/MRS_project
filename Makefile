# Daily targets. Rarely used ones (bootstrap, nuke, resets, image builds) are in ops.mk:
# `make -f ops.mk <target>`.
.PHONY: up down logs test lint fmt web-dev web-deps web-migrate web-lint web-test web-test-int \
	lake-up lake-down data-dbt data-lint data-test data-fma-bronze data-fma-silver data-fma \
	data-mb-bronze data-mb-silver data-mb data-lb-bronze data-lb-silver data-lb data-crosswalk \
	data-ml \
	cloud-init cloud-plan cloud-up cloud-creds cloud-down \
	kind-up kind-down gitops-up k8s-ports platform-lint

COMPOSE ?= docker compose
CLOUD ?= aws
TF_ROOT = infra/terraform/$(CLOUD)
CLOUD_ENV ?= dev
TF_ENV = terraform -chdir=$(TF_ROOT)/envs/$(CLOUD_ENV)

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

# Download the real FMA metadata (342 MiB, SHA-1 verified), land it, then load bronze.
# SOURCE=sample uses the synthetic archive (seconds); SOURCE=<zip or url> SHA1=none another one.
data-fma-bronze: lake-up
	$(DATA_RUN) data fma download $(if $(SOURCE),--source $(SOURCE)) $(if $(SHA1),--sha1 $(SHA1))
	$(DATA_RUN) data fma bronze

# Type, validate and split the latest bronze batch into silver (silver_fma.* in the metastore).
data-fma-silver: lake-up
	$(DATA_RUN) data fma silver

# FMA end to end: bronze, silver, then the FMA gold marts and their dbt tests.
data-fma: data-fma-bronze data-fma-silver
	$(DATA_RUN) data dbt build --select source:silver_fma+ $(CROSS_SOURCE)

# Fetch a MusicBrainz full export (default: LATEST; several GB, SHA-256 verified), land it, then
# load bronze. SOURCE=sample uses the synthetic export; DUMP=<name> picks an older export.
data-mb-bronze: lake-up
	$(DATA_RUN) data musicbrainz download $(if $(SOURCE),--source $(SOURCE)) $(if $(DUMP),--dump $(DUMP))
	$(DATA_RUN) data musicbrainz bronze

# Type, validate and conform the latest bronze dump into silver (silver_musicbrainz.*).
data-mb-silver: lake-up
	$(DATA_RUN) data musicbrainz silver

# MusicBrainz end to end: bronze, silver, then the MusicBrainz gold marts and their dbt tests.
# The ListenBrainz marts also depend on dim_mb_recording; data-lb builds those.
data-mb: data-mb-bronze data-mb-silver
	$(DATA_RUN) data dbt build --select source:silver_musicbrainz+ --exclude source:silver_listenbrainz+ $(CROSS_PATHS)

# Fetch the ListenBrainz incremental Spark dumps of the last DAYS dates (default 7; 0.5-1 GB a
# day, SHA-256 verified), land the ones not landed yet, then load the new ones into bronze.
# SOURCE=sample uses the synthetic dumps; DUMP=<n-YYYYMMDD-HHMMSS> fetches one dump.
data-lb-bronze: lake-up
	$(DATA_RUN) data listenbrainz download $(if $(SOURCE),--source $(SOURCE)) $(if $(DAYS),--days $(DAYS)) $(if $(DUMP),--dump $(DUMP))
	$(DATA_RUN) data listenbrainz bronze

# Rebuild silver from every bronze dump (silver_listenbrainz.listens).
data-lb-silver: lake-up
	$(DATA_RUN) data listenbrainz silver

# ListenBrainz end to end. Needs the MusicBrainz gold marts (make data-mb) for the recording join.
data-lb: data-lb-bronze data-lb-silver
	$(DATA_RUN) data dbt build --select source:silver_listenbrainz+ $(CROSS_SOURCE)

# Marts that join several sources, built after the per-source ones (data-fma, data-mb, data-lb).
# The per-source targets leave them out, so each source still builds on its own.
CROSS_PATHS = path:models/marts/crosswalk path:models/marts/ml
CROSS_SOURCE = --exclude $(CROSS_PATHS)

# FMA track -> MusicBrainz recording (needs data-fma and data-mb).
data-crosswalk: lake-up
	$(DATA_RUN) data dbt build --select path:models/marts/crosswalk

# Time-split training set, user features and sessions (needs data-mb and data-lb). Pin the split
# with VARS='{train_end: "2026-11-24 00:00:00", valid_end: "2026-11-26 00:00:00"}'.
# Two tasks, not four: with four, sorting one heavy user's listens (983k) per task ran the 3g heap
# out of memory; with two it peaks just under the 5g container cap (about 10 min).
data-ml: lake-up
	SPARK_MASTER='$(or $(SPARK_MASTER),local[2])' SPARK_SHUFFLE_PARTITIONS=$(or $(SPARK_SHUFFLE_PARTITIONS),256) \
		$(DATA_RUN) data dbt build --select path:models/marts/ml $(if $(VARS),--vars '$(VARS)')

# Cloud (infra/terraform/$(CLOUD)). AWS by default and needs `aws configure`; CLOUD=azure needs
# `az login`. See infra/README.md (AWS) and infra/README-azure.md for the layers.
cloud-init:
	$(TF_ENV) init -input=false -reconfigure -backend-config=../../backend.hcl

cloud-plan: cloud-init
	$(TF_ENV) plan

cloud-up: cloud-init
	$(TF_ENV) apply

# Runs the environment's own get_credentials output. Azure also needs kubelogin: `az aks install-cli`.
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
