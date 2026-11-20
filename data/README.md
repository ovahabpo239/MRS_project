# data

The batch data platform (Phase 1): a medallion lakehouse of Delta tables, built with Spark and
dbt. Bronze is raw and append-only, silver is cleaned and typed, gold is the analytics and
ML-ready marts. See [docs/spec.md](../docs/spec.md) section 7.1.

Everything runs locally first, against an S3-compatible store ([RustFS](https://rustfs.com), the
`lake` compose service) using the same `s3a://` paths AWS S3 will use later. Spark, Delta and dbt
run in the `data` image because the host has no Java.

## Run it

```bash
make lake-up       # local S3 on :5019, console on http://localhost:5020 (resonance / resonance-local-only)
make data-fma-bronze   # download FMA metadata (342 MiB, SHA-1 checked), land it, load bronze (~3 min)
make data-fma-silver   # type, validate and split the latest batch into silver (~1.5 min)
make data-dbt ARGS="build"   # gold marts + every dbt test (~1 min)
make data-fma          # all three steps
make data-lint     # ruff + mypy, in the image
make data-test     # pytest in the image; the landing test needs the lake and is skipped without it

# Occasional, from ops.mk
make -f ops.mk data-smoke        # Spark writes a Delta table to the lake and reads it back through the metastore
make -f ops.mk data-fma-rebuild  # wipes the lake and metastore first: the Phase 1 "rebuild from scratch" check
make -f ops.mk lake-reset        # deletes the lake and the metastore (only those two volumes)
make -f ops.mk data-build        # rebuild the data image
```

To try the pipeline without the big download, use the synthetic sample archive (same shape as the
real files, a handful of rows). It needs no checksum:

```bash
make data-fma SOURCE=sample
```

The sample becomes the latest batch, so silver and gold then show the sample, not the real data.
`make data-fma` (without `SOURCE`) switches back: it downloads the real archive again, finds that
batch already landed, marks it latest and rebuilds every layer from it.

## FMA tables

| Layer | Tables | Built by |
|---|---|---|
| bronze `bronze/fma/` | `tracks`, `raw_tracks`, `genres`, `echonest`: every column a string, every batch kept | `fma/bronze.py` |
| silver `silver/fma/`, `silver_fma.*` | `tracks`, `track_genres`, `albums`, `artists`, `genres`, `track_audio_features`, `track_links`: typed, one batch | `fma/silver.py` |
| gold `gold/`, `gold.*` | `dim_track`, `dim_artist`, `dim_album`, `dim_genre`, `bridge_track_genre`, `item_features` | dbt, `dbt/resonance/models/marts/` |

Silver is strict: a non-blank value that does not convert to its type, or a null or duplicated
key, fails the job with the column and example values; blank strings become NULL. Gold carries
the dbt tests (keys, relationships, accepted values, `tests/*.sql`).

Real archive (batch `f0df49ffe5f2`), on the workstation:

| Silver table | Rows |
|---|---|
| tracks | 106,574 |
| track_genres | 349,160 |
| albums / artists | 14,854 / 16,341 |
| genres | 163 |
| track_audio_features | 13,129 |
| track_links | 109,727 |

Silver takes about 85 s, `dbt build` (7 models, 32 tests) about 60 s.

The first `docker compose --profile lake build data` takes a few minutes and produces a
4 GB image: it contains PySpark, dbt and the Delta/S3A jars (resolved once at build time, so
jobs start offline). Spark's driver is capped at 3 GB (`SPARK_DRIVER_MEMORY`).

## Layout

| Path | Contents |
|---|---|
| `src/resonance_data/spark.py` | `get_spark()` (Delta + S3A + optional Hive metastore) and `lake_uri()` |
| `src/resonance_data/cli.py` | `python -m resonance_data {smoke,dbt,fma}` |
| `src/resonance_data/lake_s3.py` | plain S3 access (raw landing copies, test buckets) |
| `src/resonance_data/fma/` | `download.py` (fetch, verify, land), `csvflat.py` (multi-row headers), `bronze.py`, `silver.py`, `sample.py` (synthetic archive) |
| `src/resonance_data/packages.py` | Maven coordinates; keep `HADOOP_VERSION` equal to the Hadoop version bundled in pyspark |
| `dbt/` | `profiles.yml` and the `resonance` dbt project: `models/sources.yml` (silver), `models/marts/` (gold), `tests/` (singular tests) |
| `tests/` | pytest |

This is its own uv project (`pyproject.toml`, `uv.lock`), outside the root workspace, so the
Python service CI does not install Spark.

## How the pieces fit

- `get_spark()` reads the endpoint and credentials from env vars (`S3_ENDPOINT`, `AWS_*`). With
  `S3_ENDPOINT` unset it talks to AWS S3 using the default credential chain, which is how the same
  code will run on EMR Serverless.
- dbt runs inside the Spark session that `get_spark(hive=True)` creates (`dbt-spark`, method
  `session`), so there is no Thrift server. Table definitions live in a Derby metastore on the
  `spark-metastore` volume; a single connection means dbt uses one thread.
- The container user cannot write to the bind-mounted source tree, so dbt logs and `target/` go to
  `/tmp/dbt` inside the container.
