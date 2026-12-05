# Rarely used targets: `make -f ops.mk <target>`. Daily ones are in the Makefile, which this file
# includes for its variables (and its targets, so `make -f ops.mk up` works too).
include Makefile

.PHONY: openapi web-up web-build lake-reset data-build data-smoke data-fma-rebuild data-mb-rebuild \
	cloud-bootstrap cloud-nuke cloud-lint kind-load-feed argocd-password

CLOUDS := aws azure
FEED_IMAGE := ghcr.io/ovahabpo239/resonance-feed

# Regenerates the feed API snapshot that apps/feed/tests/test_api.py checks against.
openapi:
	uv run python -m feed.export_openapi apps/feed/openapi.json

# The web app fully in Docker, on :5003.
web-up:
	$(COMPOSE) --profile web up -d --build web

web-build:
	npm --prefix apps/web run build

# Deletes the lake and the metastore. Only these two volumes: `down -v` would also take the web
# database and Grafana data with it.
lake-reset:
	$(LAKE) rm -sf lake lake-init data
	docker volume rm -f resonance_lake-data resonance_spark-metastore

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
