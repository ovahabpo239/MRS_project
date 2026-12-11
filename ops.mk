# Rarely used targets: `make -f ops.mk <target>`. Daily ones are in the Makefile, which this file
# includes for its variables (and its targets, so `make -f ops.mk up` works too).
include Makefile

.PHONY: openapi web-up web-build lake-reset data-build data-smoke data-fma-rebuild data-mb-rebuild \
	data-lb-rebuild data-rebuild data-vacuum cloud-bootstrap cloud-nuke cloud-lint kind-load-feed argocd-password

CLOUDS := aws azure
FEED_IMAGE := ghcr.io/ovahabpo239/resonance-feed

# Regenerates the API snapshots the services' tests check against (apps/*/openapi.json).
openapi:
	uv run python -m feed.export_openapi apps/feed/openapi.json
	uv run python -m ingest.export_openapi apps/ingest/openapi.json

# The web app fully in Docker, on :5003.
web-up:
	$(COMPOSE) --profile web up -d --build web

web-build:
	npm --prefix apps/web run build

# Deletes the lake and the metastore. Only these two volumes: `down -v` would also take the web
# database and Grafana data with it. COMPOSE_PROJECT_NAME=<name> works on a separate lake (its own
# volumes); stop the main one first (`make lake-down`), as both use ports 5019/5020.
#
# KEEP_RAW=1 keeps the landed source archives (bronze/<source>/_raw/, immutable, about 14 GB) and
# deletes everything else in the bucket: every bronze, silver and gold table and the metastore.
PROJECT = $(or $(COMPOSE_PROJECT_NAME),resonance)
lake-reset:
ifdef KEEP_RAW
	$(LAKE) rm -sf lake-init data
	$(LAKE) up -d --wait lake
	$(LAKE) run --rm --entrypoint aws lake-init --endpoint-url http://lake:9000 \
		s3 rm s3://lake/ --recursive --only-show-errors --exclude 'bronze/*/_raw/*'
	docker volume rm -f $(PROJECT)_spark-metastore
else
	$(LAKE) rm -sf lake lake-init data
	docker volume rm -f $(PROJECT)_lake-data $(PROJECT)_spark-metastore
endif

data-build:
	$(LAKE) build data

# Spark writes a Delta table to the lake and reads it back through the metastore.
data-smoke: lake-up
	$(DATA_RUN) data smoke

# Phase 1 exit check for FMA: wipe the lake and the metastore, then rebuild gold from nothing.
# Deletes everything in the lake. Combine with SOURCE=sample for a fast run.
data-fma-rebuild: lake-reset
	$(MAKE) data-fma

# The same check for MusicBrainz. Also wipes FMA: lake-reset deletes the whole lake.
data-mb-rebuild: lake-reset
	$(MAKE) data-mb

# ListenBrainz, with the MusicBrainz marts its recording join needs.
data-lb-rebuild: lake-reset
	$(MAKE) data-mb data-lb

# The Phase 1 exit criterion: from an empty lake, every source, the crosswalk and the ML marts,
# each with its dbt tests; the first failing step stops the run. Real data: about 2.5 hours and
# 14 GB of downloads. SOURCE=sample: about 12 minutes. Without touching the current lake:
#   make lake-down && COMPOSE_PROJECT_NAME=resonance-rebuild make -f ops.mk data-rebuild
# KEEP_RAW=1: from the landed archives, no downloads (OFFLINE=1); rebuilds the same batches.
data-rebuild: lake-reset
	$(MAKE) data-fma data-mb data-lb data-crosswalk data-ml $(if $(KEEP_RAW),OFFLINE=1)

# Deletes the silver and gold files that no table version of the last RETAIN_HOURS (default 168,
# a week of time travel) references: what earlier rebuilds left behind. Bronze is not touched.
# DRY_RUN=1 only counts the files.
data-vacuum: lake-up
	$(DATA_RUN) data dbt run-operation vacuum_lake \
		--args '{retain_hours: $(or $(RETAIN_HOURS),168), dry_run: $(if $(DRY_RUN),true,false)}'

# Permanent layer: state storage, CI identity, budget. Run once per account or subscription.
cloud-bootstrap:
	infra/scripts/$(CLOUD)/bootstrap.sh

# Deletes every ephemeral resource and its state, even if Terraform lost track of it.
cloud-nuke:
	infra/scripts/$(CLOUD)/nuke.sh
	@printf "Delete all of the above? [y/N] "; read answer; \
	if [ "$$answer" = y ]; then infra/scripts/$(CLOUD)/nuke.sh --yes; else echo "Nothing deleted."; fi

# Both clouds, whatever CLOUD is set to.
cloud-lint:
	terraform fmt -check -recursive infra/terraform
	for cloud in $(CLOUDS); do \
		(cd infra/terraform/$$cloud && tflint --init && tflint --recursive --config "$$(pwd)/.tflint.hcl") || exit 1; \
	done

# Builds the feed image locally and loads it into kind as :main, so the chart can be tried
# before CI has pushed an image (or from a branch with REVISION=<branch>).
kind-load-feed:
	docker build -f apps/feed/Dockerfile --build-arg GIT_SHA=$$(git rev-parse --short HEAD) -t $(FEED_IMAGE):main .
	kind load docker-image --name $(KIND_CLUSTER) $(FEED_IMAGE):main

# Password of the Argo CD `admin` user.
argocd-password:
	@$(KUBECTL) -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
