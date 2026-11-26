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
make data-fma          # all three steps (dbt builds and tests the FMA marts only)
make data-mb SOURCE=sample   # MusicBrainz: download, bronze, silver, gold (see below)
make data-lint     # ruff + mypy, in the image
make data-test     # pytest in the image; the landing test needs the lake and is skipped without it

# Occasional, from ops.mk
make -f ops.mk data-smoke        # Spark writes a Delta table to the lake and reads it back through the metastore
make -f ops.mk data-fma-rebuild  # wipes the lake and metastore first: the Phase 1 "rebuild from scratch" check
make -f ops.mk data-mb-rebuild   # the same for MusicBrainz (also wipes FMA)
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
| gold `gold/`, `gold.*` | `dim_track`, `dim_artist`, `dim_album`, `dim_genre`, `bridge_track_genre`, `item_features` | dbt, `dbt/resonance/models/marts/fma/` |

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

## MusicBrainz tables

The source is the [full export](https://data.metabrainz.org/pub/musicbrainz/data/fullexport/):
headerless PostgreSQL COPY files in `mbdump.tar.bz2` (core entities, CC0) and
`mbdump-derived.tar.bz2` (tags and ratings, CC BY-NC-SA 3.0). The export's directory name
(e.g. `20261118-002316`) is the batch id, and both archives are checked against its
`SHA256SUMS`. Column order comes from the schema, so a dump whose `SCHEMA_SEQUENCE` is not the
one in `musicbrainz/tables.py` is rejected instead of misread.

```bash
make data-mb SOURCE=sample          # synthetic export, seconds
SPARK_MASTER='local[4]' SPARK_SHUFFLE_PARTITIONS=128 make data-mb   # the LATEST real export (8.3 GB, about 55 min)
make data-mb-bronze DUMP=20261118-002316   # a specific export
```

| Layer | Tables | Built by |
|---|---|---|
| bronze `bronze/musicbrainz/` | 18 dump tables (`artist`, `recording`, `release_group`, `artist_credit_name`, `tag`, `*_tag`, `*_meta`, lookups): every column a string, every dump kept | `musicbrainz/bronze.py` |
| silver `silver/musicbrainz/`, `silver_musicbrainz.*` | `artists`, `artist_credits`, `recordings`, `release_groups`, `genres`, `tags`, `artist_tags`, `recording_tags`, `release_group_tags`: typed, lookups resolved, one dump | `musicbrainz/silver.py` |
| gold `gold/`, `gold.*` | `dim_mb_artist`, `dim_mb_recording`, `dim_mb_release_group`, `dim_mb_genre`, `bridge_mb_artist_credit`, `bridge_mb_genre` | dbt, `dbt/resonance/models/marts/musicbrainz/` |

`dim_mb_recording` is the catalog item ListenBrainz listens refer to (by `recording_mbid`).
`bridge_mb_genre` keeps only official genres with net votes above zero, for artists, recordings
and release groups (`entity_type`).

Real export (batch `20261125-002239`, schema 31), on the workstation:

| Silver / gold table | Rows |
|---|---|
| recordings / `dim_mb_recording` | 41,116,583 |
| artist_credits / `bridge_mb_artist_credit` | 7,435,287 |
| release_groups / `dim_mb_release_group` | 4,666,437 |
| artists / `dim_mb_artist` | 3,052,481 |
| genres / `dim_mb_genre` | 2,227 |
| tags | 247,024 |
| artist_tags / recording_tags / release_group_tags | 790,145 / 7,423,896 / 5,048,298 |
| `bridge_mb_genre` (artist / recording / release group rows) | 10,743,653 (488,106 / 5,633,221 / 4,622,326) |

| Step | Time | Notes |
|---|---|---|
| download + land | 20 min | 8.3 GB at about 5 MB/s from data.metabrainz.org, SHA-256 checked |
| bronze | 23 min | mostly single-threaded bz2 decompression of the 7.8 GB core archive |
| silver | 6.5 min | with `SPARK_MASTER=local[4]` (see below) |
| gold, `dbt build` (6 models, 50 tests) | 5 min | |

Lake size: 7.8 GB of raw archives, 4.2 GB of bronze Delta, 8.5 GB of silver and about 4 GB of gold.
The silver and gold figures include the earlier table versions Delta keeps until a `VACUUM`.

Only 5% of recordings and 7% of artists carry a genre of their own, against 35% of release
groups, so recording features should inherit genres from the release group and the artist.

**Memory.** With `local[*]` every core runs a task, and all of them share the driver heap. On a
20-core, 14 GB machine the recordings join (41M rows) ran out of memory with a 5 GB heap. Fewer
tasks and smaller partitions finish quickly with the default 3 GB:

```bash
SPARK_MASTER='local[4]' SPARK_SHUFFLE_PARTITIONS=128 make data-mb-silver
```

`SPARK_DRIVER_MEMORY`, `SPARK_SHUFFLE_PARTITIONS` and `SPARK_MASTER` all pass through
`docker-compose.yml`. Their defaults (3g, 8, `local[*]`) suit FMA and the tests.

The first `docker compose --profile lake build data` takes a few minutes and produces a
4 GB image: it contains PySpark, dbt and the Delta/S3A jars (resolved once at build time, so
jobs start offline). Spark's driver is capped at 3 GB (`SPARK_DRIVER_MEMORY`).

## Layout

| Path | Contents |
|---|---|
| `src/resonance_data/spark.py` | `get_spark()` (Delta + S3A + optional Hive metastore) and `lake_uri()` |
| `src/resonance_data/cli.py` | `python -m resonance_data {smoke,dbt,fma,musicbrainz}` |
| `src/resonance_data/landing.py`, `layers.py` | shared by every source: fetch, verify and land raw files; bronze batch writes and strict silver typing, keys and registration |
| `src/resonance_data/lake_s3.py` | plain S3 access (raw landing copies, test buckets) |
| `src/resonance_data/fma/` | `download.py` (fetch, verify, land), `csvflat.py` (multi-row headers), `bronze.py`, `silver.py`, `sample.py` (synthetic archive) |
| `src/resonance_data/packages.py` | Maven coordinates; keep `HADOOP_VERSION` equal to the Hadoop version bundled in pyspark |
| `src/resonance_data/musicbrainz/` | `download.py` (LATEST, SHA256SUMS, land), `pgdump.py` (COPY text format), `tables.py` (columns per table), `bronze.py`, `silver.py`, `sample.py` (synthetic export) |
| `dbt/` | `profiles.yml` and the `resonance` dbt project: `models/sources.yml` (silver), `models/marts/<source>/` (gold), `tests/<source>/` (singular tests). Build one source with `--select source:silver_<source>+` |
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
