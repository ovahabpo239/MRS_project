# Resonance

Conversational, explainable music discovery, built as an end-to-end AI / ML / data / platform
portfolio system. The full design is in [docs/spec.md](docs/spec.md).

> **Status:** Phase 0 (walking skeleton). Most of the system described in the spec does not exist yet.

## Quick start

```bash
make up        # local stack: feed service + OpenTelemetry, Prometheus, Loki, Tempo, Grafana
make test      # unit tests
make lint      # ruff + mypy
make down      # stop everything
```

The same service on Kubernetes, delivered by Argo CD from this repository (needs kind and helm,
see [platform/README.md](platform/README.md)):

```bash
make kind-up gitops-up   # local cluster, Argo CD and the root app
make k8s-ports           # Argo CD :5004, Grafana :5005, feed :5006
```

All host ports are in the 5000 range. The first ten are the UIs you open by hand; the rest are
plumbing.

| Port | Service | |
|---|---|---|
| 5000 | Grafana | <http://localhost:5000> |
| 5001 | Feed API | <http://localhost:5001/docs> |
| 5002 | Prometheus | <http://localhost:5002> |
| 5003 | Web app | <http://localhost:5003> (`make -f ops.mk web-up`) |
| 5004 | Argo CD | <http://localhost:5004> (`make k8s-ports`) |
| 5005 | Grafana in the cluster | <http://localhost:5005> (`make k8s-ports`) |
| 5006 | Feed API in the cluster | <http://localhost:5006/docs> (`make k8s-ports`) |
| 5010 / 5011 | OTLP gRPC / HTTP | collector |
| 5012 / 5013 | Loki / Tempo | |
| 5014 / 5015 | Postgres / Redis | `--profile data` |
| 5016 / 5017 | Mailpit SMTP / inbox UI | `--profile web`, <http://localhost:5017> |
| 5018 | Web app database | `--profile web` |
| 5019 / 5020 | Lake S3 API / console | `--profile lake` (`make lake-up`), <http://localhost:5020> |

## Layout

| Path | Contents |
|---|---|
| `apps/` | Application services (`feed` first) |
| `ml/` | Training code, configs, evaluation |
| `data/` | dbt project, Airflow DAGs, streaming jobs, schemas |
| `llm/` | Prompts, eval sets, fine-tuning, RAG pipeline |
| `platform/` | Helm charts, Argo CD apps, policies, local observability config |
| `infra/` | Terraform modules and environments, Ansible playbooks |
| `sim/` | User behavior simulator and load-test scenarios |
| `docs/` | Spec, ADRs, runbooks, postmortems |

Architecture decisions are recorded in [docs/adr/](docs/adr/). Cloud environments are ephemeral
(`make cloud-up` / `make cloud-down`) on AWS, the main cloud, or on Azure with `CLOUD=azure`; see
[infra/README.md](infra/README.md) and [infra/README-azure.md](infra/README-azure.md).
