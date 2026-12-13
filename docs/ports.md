# Ports

Host ports for the local stack, as defined in [docker-compose.yml](../docker-compose.yml). Container ports are unchanged; services reach each other by name on the container port.

## 5000-5009: UIs opened manually

| Host port | Container port | Service | Link | Notes |
| --- | --- | --- | --- | --- |
| 5000 | 3000 | Grafana | [localhost:5000](http://localhost:5000) | |
| 5001 | 8000 | feed API | [localhost:5001/healthz](http://localhost:5001/healthz) | Health probe |
| 5002 | 9090 | Prometheus | [localhost:5002](http://localhost:5002) | |
| 5003 | 3000 | web app | [localhost:5003](http://localhost:5003) | `--profile web` / `make -f ops.mk web-up` |
| 5004 | 80 (svc) | Argo CD | [localhost:5004](http://localhost:5004) | `make k8s-ports`, kind or EKS; user `admin`, `make -f ops.mk argocd-password` |
| 5005 | 3000 (svc) | Grafana in the cluster | [localhost:5005](http://localhost:5005) | `make k8s-ports` |
| 5006 | 80 (svc) | feed API in the cluster | [localhost:5006/docs](http://localhost:5006/docs) | `make k8s-ports` |
| 5007 | 8080 | Airflow | [localhost:5007](http://localhost:5007) | `make airflow-up`; no login (local only) |

## 5010+: everything else

| Host port | Container port | Service | Link | Notes |
| --- | --- | --- | --- | --- |
| 5010 | 4317 | OTel collector | - | OTLP gRPC |
| 5011 | 4318 | OTel collector | - | OTLP HTTP (accepts POST only) |
| 5012 | 3100 | Loki | [localhost:5012/ready](http://localhost:5012/ready) | Readiness probe |
| 5013 | 3200 | Tempo | [localhost:5013/ready](http://localhost:5013/ready) | Readiness probe |
| 5014 | 5432 | Postgres (pgvector) | - | `make catalog-seed` or `--profile data`; `catalog.tracks` |
| 5015 | 6379 | Redis | - | `make stream-up` or `--profile data`; online features |
| 5016 | 1025 | Mailpit | - | SMTP |
| 5017 | 8025 | Mailpit | [localhost:5017](http://localhost:5017) | Web UI |
| 5018 | 5432 | web-db (Postgres) | - | Web app accounts and sessions |
| 5019 | 9000 | Lake (RustFS, S3 API) | - | `--profile lake` / `make lake-up`; credentials `resonance` / `resonance-local-only` |
| 5020 | 9001 | Lake console | [localhost:5020](http://localhost:5020) | Browse bronze, silver and gold; same credentials |
| 5021 | 9094 | Kafka | - | `make stream-up`; bootstrap `localhost:5021` from the host, `kafka:9092` from containers |
| 5022 | 8081 | Schema registry (Karapace) | [localhost:5022/subjects](http://localhost:5022/subjects) | `make stream-up`; Confluent API |
| 5023 | 8000 | Event ingest API | [localhost:5023/docs](http://localhost:5023/docs) | `make stream-up`; `POST /v1/events` |

Rows without a link are not HTTP UIs (databases, SMTP, gRPC) or only accept POST.

## Outside the compose stack

Runs as a standalone container, not defined in this repo.

| Host port | Container port | Service | Link | Notes |
| --- | --- | --- | --- | --- |
| 9443 | 9443 | Portainer | [localhost:9443](https://localhost:9443) | HTTPS with a self-signed certificate, so the browser shows a warning |
