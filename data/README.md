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
make data-lb SOURCE=sample   # ListenBrainz listens; needs the MusicBrainz marts first (see below)
make data-crosswalk    # FMA track -> MusicBrainz recording (after data-fma and data-mb)
make data-ml           # training split, user features, sessions (after data-mb and data-lb)
make data-events       # the app's plays, skips and likes from the event stream (after data-fma)
make data-freshness    # how old the loaded MusicBrainz export and ListenBrainz listens are
make data-lint     # ruff + mypy, in the image
make data-test     # pytest in the image; the landing test needs the lake and is skipped without it

# Occasional, from ops.mk
make -f ops.mk data-smoke        # Spark writes a Delta table to the lake and reads it back through the metastore
make -f ops.mk data-rebuild      # wipes the lake and metastore, then every source, crosswalk and ML mart: the Phase 1 exit check
make -f ops.mk data-fma-rebuild  # the same for FMA only
make -f ops.mk data-mb-rebuild   # the same for MusicBrainz (also wipes FMA)
make -f ops.mk data-lb-rebuild   # MusicBrainz and ListenBrainz
make -f ops.mk data-vacuum       # delete silver/gold files older table versions left behind (DRY_RUN=1 counts them)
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
`docker-compose.yml`. Their defaults are 3g, 8 and `local[4]`; big sources only need more
shuffle partitions. The `data` container is capped at `DATA_MEM_LIMIT` (default 5g, swap
included), so a job that outgrows it is killed instead of pushing the desktop into swap. Raise
the cap with the heap, e.g. `DATA_MEM_LIMIT=8g SPARK_DRIVER_MEMORY=5g`.

## ListenBrainz tables

The source is the daily [incremental dumps](https://data.metabrainz.org/pub/musicbrainz/listenbrainz/incremental/)
(CC0). Each day has a Spark dump: a tar of parquet files with the listens submitted that day,
already matched to MusicBrainz recordings where ListenBrainz could. The JSON listens dump of the
same day is skipped: it carries user names and no matched MBIDs. The official "sample" dump is
not used either: it has metadata and aggregates, but no listens.

The dump's `<n>-<YYYYMMDD-HHMMSS>` is the batch id, and each archive is checked against its
`.sha256`. Every day also has a near-empty twin dump (a one-second window, no parquet). It is
landed and loads zero rows. The index keeps about two weeks of dumps and has no LATEST pointer,
so the download step takes the dumps of the last `DAYS` dates. It skips dumps already landed, so
a broken run resumes, and running it daily adds the new day.

```bash
make data-lb SOURCE=sample       # synthetic dumps, about a minute
SPARK_MASTER='local[4]' SPARK_SHUFFLE_PARTITIONS=256 make data-lb   # the last 7 dates (5.5 GB, about 75 min)
make data-lb-bronze DAYS=1       # just the newest date
make data-lb-bronze DUMP=2810-20261126-000002
```

| Layer | Tables | Built by |
|---|---|---|
| bronze `bronze/listenbrainz/` | `listens`: the parquet columns as delivered (already typed), every dump kept | `listenbrainz/bronze.py` |
| silver `silver/listenbrainz/`, `silver_listenbrainz.*` | `listens`: every dump, one row per (`user_id`, `listened_at`, `recording_msid`), the latest submission winning | `listenbrainz/silver.py` |
| gold `gold/`, `gold.*` | `fact_listen` (with the matched `recording_id`), `user_item_interactions`, `item_popularity_daily` | dbt, `dbt/resonance/models/marts/listenbrainz/` |

The gold marts join `dim_mb_recording`, so load MusicBrainz first. `make data-mb` leaves the
ListenBrainz marts out, and `make data-lb` builds only them. Silver lowercases MBIDs (51 of
132M listens had mixed-case ones) and then requires them to be UUIDs. Once real dumps are loaded,
silver leaves out the synthetic sample's batches, so `SOURCE=sample` cannot mix into real data.

Real dumps 2798 to 2811 (submitted 2026-11-19 to 2026-11-26), on the workstation:

| Table | Rows |
|---|---|
| bronze `listens` | 132,548,905 (7 dumps with listens, 7 empty twins) |
| silver `listens` / `fact_listen` | 131,697,751 (851,154 resubmitted duplicates dropped) |
| `user_item_interactions` | 22,371,598 (43,018 users, 4,894,199 recordings) |
| `item_popularity_daily` | 80,202,471 |

- **Matching:** 84.7% of listens carry a recording MBID, and 84.1% match a recording in the
  loaded MusicBrainz export. The other 753,386 MBIDs are mostly recordings merged since;
  MusicBrainz's `recording_gid_redirect` table would recover them.
- **Imports:** only 8.1% of the listens took place in the dump window. The rest are listening
  histories imported that week, going back to 2005. Days before the window in
  `item_popularity_daily` therefore undercount.
- **Heavy users:** a few users dominate. The median user has 88 matched listens, the 90th
  percentile 524, the top one 983,482. For popularity, `listener_count` is less skewed than
  `listen_count`.

| Step | Time | Notes |
|---|---|---|
| download + land + bronze | 27 min | 5.5 GB at about 5 MB/s; one archive on local disk at a time |
| silver | 23 min | dedup window over 132M rows, `local[4]`, 256 partitions |
| gold, `dbt build` (3 models, 17 tests) | 21 min | `fact_listen` 12 min, the aggregates 2-3 min each |

Lake size: 17.6 GB under `bronze/listenbrainz/` (5.5 GB of it the raw archives), 21.4 GB of
silver and 7 GB of gold (see [Storage](#storage-partitioning-and-compaction) for why silver is
3.6 times `fact_listen`).

The first `docker compose --profile lake build data` takes a few minutes and produces a
4 GB image: it contains PySpark, dbt and the Delta/S3A jars (resolved once at build time, so
jobs start offline). Spark's driver is capped at 3 GB (`SPARK_DRIVER_MEMORY`).

## Crosswalk: FMA to MusicBrainz

`make data-crosswalk` (after `data-fma` and `data-mb`) builds `bridge_fma_mb_recording`: each FMA
track matched to a MusicBrainz recording by normalized artist and title (macro
`normalize_name`: lowercase, a "feat." clause dropped, only letters and digits kept). When several
recordings share the key, the closest duration wins. Measured on the real data:

| match_method | FMA tracks | % of FMA |
|---|---|---|
| `artist_title_duration` (within 5 s, score 1.0) | 29,344 | 27.5% |
| `artist_title_duration_mismatch` (score 0.4) | 4,365 | 4.1% |
| `artist_title` (a duration missing, score 0.7) | 2,305 | 2.2% |
| all | 36,014 | 33.8% |

A third of FMA links to MusicBrainz, but almost none of it is listened to: 5,927 of the 34,565
linked recordings have a ListenBrainz listen, 97,860 listens in all, against 110.8M matched listens
(0.09%) on 4.89M recordings. So the collaborative models (spec M1-M3) learn on the MusicBrainz
recording space, and FMA tracks are cold-start items. They reach users through audio and metadata
similarity (the audio encoder, M4), and the 5,927 tracks with both audio and listens are the set
to train and check that mapping on.

The match is exact on the normalized key, so it misses spelling variants and accents
("Beyoncé" vs "Beyonce"). Build time: 2.5-3 min, peak 4.6 GiB in the 5 GiB container.

## ML-ready marts

`make data-ml` (after `data-mb` and `data-lb`) builds the training inputs of spec 7.1 and 7.2:

| Table | Grain |
|---|---|
| `split_boundaries` | one row: `live_start`, `train_end`, `valid_end` |
| `training_examples` | (split, user_id, recording_id): listen counts and slicing flags |
| `user_features` | user, from train-window listens only |
| `sessions` | session: listens with gaps of at most 30 min (`session_gap_minutes`) |

**Imported history.** The dumps of one week (Nov 18-26) hold 110.8M matched listens, but only
8.2M were played that week. The other 93% is history that users imported that week, back to
2005, most of it from about 1,300 users. Cutoffs taken over all listens landed a year back and put
every live listen into test, so the cutoffs are percentiles of the live listens only. Train
holds all imported history plus the first 80% of the live week; validation and test hold the
last two 10% slices. `live_listen_count` separates the two, so training can drop or down-weight
imported history without a rebuild.

| split | pairs | listens | live listens | users | cold users | cold items | re-listens |
|---|---|---|---|---|---|---|---|
| train (to Nov 24 14:37) | 21.6M | 109.1M | 6.6M | 40,730 | - | - | - |
| valid (to Nov 25 07:11) | 552k | 822k | 822k | 25,173 | 1.2% | 6.8% | 28.6% |
| test (to Nov 26 00:21) | 568k | 822k | 822k | 25,339 | 1.8% | 7.5% | 26.1% |

Shares are of the split's (user, recording) pairs. `tests/ml/assert_training_split_has_no_leakage`
fails if a listen falls outside its split's window or `user_features` saw one after `train_end`.
`user_features` has 41,884 users, 96% with a top genre; there are 8.5M sessions, median 7 listens.

**Memory.** Sorting one heavy user's listens (983k) per task ran the 3g heap out of memory with
four tasks, so `data-ml` runs two. The JVM also sat about 1.7 GB above its heap, which glibc's
per-thread malloc arenas explain; `MALLOC_ARENA_MAX=2` (in `docker-compose.yml`) brought the
peak from the 5 GiB cap, where the kernel killed the job, to 4.65 GiB. That is still tight:
`DATA_MEM_LIMIT=6g` is the next step if a job is killed again. Build time: about 10 min.

## Quality checks and the full rebuild

Silver fails on a bad type, a null key or a duplicate key. Gold has the dbt tests (keys,
relationships, accepted values, the `tests/<source>/*.sql` reconciliations and the leakage check),
plus two kinds of check that look at the data as a whole:

- **Row-count bounds** (`tests/generic/row_count_between.sql`) on the main marts. They catch a
  load that silently lost most of its input, or a join that fanned out. Static sources get both
  bounds (`dim_track` 100k-120k; `dim_mb_recording` 35M-60M, 41.1M now); the ListenBrainz and ML
  marts get only a floor, since their size depends on how many days are loaded and how much
  history users imported. With `SOURCE=sample` the Makefile passes `--vars '{sample: true}'`,
  which skips them.
- **Freshness** (`make data-freshness`, thresholds in `models/sources.yml`): the newest
  ListenBrainz submission (warn after 2 days, error after 8, before the dump index drops the
  missed days) and the date of the loaded MusicBrainz export (warn after 8 days, error after 35).
  It is a separate command, not part of `dbt build`, so a stale source does not block a rebuild.
  On 2026-12-05 it reported ListenBrainz as an error (newest listen Nov 26) and MusicBrainz as a
  warning (export of Nov 25); the daily ingestion will keep them current.

`make -f ops.mk data-rebuild` is the Phase 1 exit check: it deletes the lake and the metastore,
then runs `data-fma`, `data-mb`, `data-lb`, `data-crosswalk`, `data-ml` and `data-events`, each
`dbt build` with its tests, and stops at the first failure. `data-mb` and `data-lb` now default to the shuffle
partitions their real dumps need (128 and 256), so the rebuild needs no extra settings. From the
step times above, a real rebuild takes about 2.5 hours and downloads 14 GB. To keep the current
lake, run it as a separate compose project (its own volumes, about 75 GB of disk):

```bash
make lake-down
COMPOSE_PROJECT_NAME=resonance-rebuild make -f ops.mk data-rebuild   # SOURCE=sample: minutes
```

With `SOURCE=sample` (2026-12-06) the rebuild from an empty lake passed in about 12 minutes:
5 `dbt build` steps, 153 models and tests, no failures.

## Orchestration: Airflow

`make airflow-up` starts Airflow 3.4 (standalone, SQLite, one task at a time) with the UI on
http://localhost:5007 (no login; local only). `make airflow-down` stops it. It is not part of
`make up`: it holds about 850 MB at rest (capped at 1.5 GB) on top of the Spark job it starts.
The DAGs in `dags/lake.py` are created paused; unpause one in the UI to put it on its schedule.

| DAG | Schedule | Tasks (each one `make` target) |
|---|---|---|
| `ingest_fma` | manual | `data-fma-bronze` → `data-fma-silver` → `data-fma-gold` |
| `ingest_musicbrainz` | monthly | `data-mb-bronze` → `data-mb-silver` → `data-mb-gold` |
| `ingest_listenbrainz` | daily | `data-lb-bronze DAYS=3` → `data-lb-silver` → `data-lb-gold` |
| `build_training_sets` | when a source's gold is rebuilt | `data-crosswalk` → `data-ml` |
| `build_event_tables` | daily | `data-events-silver` → `data-events-gold` |
| `quality_report` | daily 06:00 UTC | `data-freshness` → row-count tests |
| `lake_maintenance` | daily 05:00 UTC | `data-vacuum RETAIN_HOURS=24` |

A task runs the same `make` target you would run by hand, through the host's Docker socket, so
the DAGs hold no pipeline logic (ADR-0007). A gold task is a `dbt build`: a failing test fails it,
its asset is not updated, and `build_training_sets` does not run.

Don't run `make data-*` by hand while an Airflow task is running: both open the Derby metastore,
which takes one connection, and the second job fails (seen on 2026-12-06, when a freshness task
and a manual VACUUM dry run overlapped). Pause the DAGs, or stop Airflow, before working by hand.

Tried on 2026-12-06: all six DAGs load. A `quality_report` run went through the scheduler, `make`
and the `data` container. Its freshness task failed on the stale ListenBrainz data (newest listen
Nov 26), was retried once, and the row-count task was marked `upstream_failed`.

## Streaming: user events

`make stream-up` starts Kafka, the schema registry, the ingest API and the streaming job
([ADR-0008](../docs/adr/0008-event-streaming-kafka-spark.md), [plan](../docs/phase-2.md)). The job
(`python -m resonance_data stream events`, in the `stream` container) reads `events.user.v1` and
writes every 5 seconds:

| Table | Contents |
|---|---|
| `bronze/events` | one row per event: the `UserEvent` fields (client flattened to `client_app`, `client_version`), `event_date` (partition, from `occurred_at`), Kafka partition, offset and timestamp, `schema_id`, `_loaded_at` |
| `bronze/events_rejected` | rows the job could not read, raw, with a `reason`: another schema id, no registry framing, not decodable, null value |

- **Duplicates** (the same `event_id` within 10 minutes of `ingested_at`) are dropped; the state
  is in the checkpoint, so a restart does not forget it. Events with an old `occurred_at` (an
  offline client) are kept.
- **Exactly once**: checkpoints are in `bronze/_checkpoints/<query>/v1`, and each Delta append
  carries the batch id (`txnAppId`/`txnVersion`), so a batch replayed after a crash is skipped.
  To start over from an empty checkpoint, bump `CHECKPOINT_VERSION` in `streaming/events.py`.
- **Online features**: after the Delta append, the same batch updates the user's session and recency
  features in Redis (`streaming/features.py`; keys in the [plan](../docs/phase-2.md)). `feed` serves
  them on <http://localhost:5001/docs>, `GET /v1/users/{id}/features`. A replayed batch changes
  nothing there either. Without `REDIS_URL` the job writes only the lake.
- `make stream-logs` shows a progress line per query every minute. `make stream-once` processes
  what is in the topic and stops, for a backfill.
- The `stream` container runs the code of the checked-out branch (it bind-mounts `data/`). On a
  branch without the streaming code it restarts in a loop.

Tried on 2026-12-11: 6 posted events, 3 of them a retry with the same ids, gave 3 rows; nothing
was rejected. From ingest to the lake took 1.5 s with the job warm (12.7 s for events sent while
it was starting). The job used about 1.1 GB of its 2.5 GB cap.

**Phase 2 exit criterion** (an event becomes an online feature in under 60 s), measured on
2026-12-13 on the workstation while it was short of memory (5 to 7 GB in swap):

| Check | Result |
|---|---|
| `make stream-e2e`: 200 events of 20 users at 5 per second, ingest to feed | p50 9.7 s, p95 19.5 s, max 21.4 s, none missing |
| Play, Play and Like clicked on `/resonance`, until the panel showed all three | 9.3 s |
| Streaming job killed with events in flight (two runs) | caught up after 27 s and 83 s, counts exact |

The last row is a restart, not the criterion: starting Spark again took most of that time. With
the job at 2.0 GB of its 2.5 GB cap, leave `STREAM_MEM_LIMIT` as it is.

To try it by hand: `make stream-up catalog-seed`, `make -f ops.mk web-up`, sign in on
<http://localhost:5003> and open `/resonance`. `make catalog-seed` copies about 500 popular FMA
tracks from gold into Postgres `catalog.tracks` (`catalog.py`). The events of `make stream-e2e` stay
in `bronze/events` with `client_app = 'e2e'`; the gold tables below leave them out.

### Offline event tables

`make data-events` (after `data-fma`) turns `bronze/events` into tables for training and analysis.
It is safe while the streaming job runs: it reads one version of bronze and leaves later events for
the next run.

| Layer | Table | Contents |
|---|---|---|
| silver `silver/events/`, `silver_events.*` | `events` | one row per `event_id`, every type and client |
| gold `gold/`, `gold.*` | `events_play`, `events_skip`, `events_like` | one row per event of that type, without test clients, with `fma_track_id` (joins `dim_track`) |

- **Duplicates**: the stream drops repeats only within 10 minutes. Silver drops the rest and keeps
  the copy ingest accepted first.
- **Time**: use `event_at`, which is `occurred_at` capped at `ingested_at`. The online features use
  the same rule, so offline and online see a user's events in the same order.
- **Test clients**: `client_app` values in the dbt var `test_client_apps` (`e2e`, `smoke`,
  `live-check`) stay in silver but never reach gold. Add a new test client's name there.
- **Unknown tracks**: ingest accepts any track id, so `fma_track_id` is NULL when `dim_track` does
  not have the track.
- `SOURCE=sample` writes nine synthetic events, but only to a lake that has no `bronze/events` yet.

Real lake on 2026-12-13: 309 events in silver, no duplicates, and 3 in gold (2 plays, 1 like); the
rest came from test clients. All 21 dbt tests passed; the whole target took under 2 minutes.

## Storage: partitioning and compaction

Live size and files of the current version of the biggest tables (`DESCRIBE DETAIL`, 2026-12-05):

| Table | Size | Files | Average file |
|---|---|---|---|
| `silver_listenbrainz.listens` | 21.4 GB | 256 | 83 MB |
| `gold.fact_listen` | 5.9 GB | 292 | 20 MB |
| `silver_musicbrainz.recordings` | 3.7 GB | 128 | 29 MB |
| `gold.dim_mb_recording` | 3.7 GB | 32 | 116 MB |
| `gold.user_item_interactions` | 0.6 GB | 37 | 17 MB |
| `gold.training_examples` | 0.6 GB | 18 | 32 MB |
| `gold.item_popularity_daily` | 0.5 GB | 20 | 25 MB |

The whole lake is 74.5 GB, 14.4 GB of it raw archives.

**No table is partitioned**, on purpose. The largest is 21 GB, every build reads whole tables,
and Delta's per-file min/max statistics already skip files for selective filters. The obvious key,
listen date, would give about 7,000 partitions (imported history goes back to 2005), most of them a
few small files. Partitioning pays when each partition holds about a gigabyte or more. It
becomes worth it once ListenBrainz loads incrementally: partitioned by dump (`_batch_id`, about
3 GB of silver a day), a daily run would append one partition instead of rewriting 21 GB.

**File sizes** come from the shuffle partitions at write time (`SPARK_SHUFFLE_PARTITIONS`), so
the tables need no `OPTIMIZE` pass: files are 17-116 MB, within the usual 16 MB-1 GB range.
Small daily appends would change that, and `OPTIMIZE` would then go into the daily DAG.

**Silver ListenBrainz is 3.6 times `fact_listen`** with the same columns. The likely cause is row
order: silver is written in the hash order of its dedup window, so neighbouring rows rarely share
an artist or title, while `fact_listen` comes out of the join on `recording_mbid` with the rows of
a recording together, which dictionary encoding compresses well. Sorting silver within partitions
before the write should shrink it severalfold; not yet measured.

**Old versions.** Every silver build and every dbt table build rewrites its table, and Delta keeps
the previous files for time travel until a `VACUUM`. On 2026-12-05 that was 5.2 GB (3.6 GB of it
an earlier `silver_musicbrainz.recordings`). `make -f ops.mk data-vacuum` (macro `vacuum_lake`)
vacuums every silver and gold table, keeping 7 days of history. A daily ListenBrainz load would
leave 21 GB behind each run as silver works today, so the daily DAG has to vacuum or silver has to
become incremental.

## Layout

| Path | Contents |
|---|---|
| `src/resonance_data/spark.py` | `get_spark()` (Delta + S3A + optional Hive metastore) and `lake_uri()` |
| `src/resonance_data/cli.py` | `python -m resonance_data {smoke,dbt,fma,musicbrainz,listenbrainz}` |
| `src/resonance_data/landing.py`, `layers.py` | shared by every source: fetch, verify and land raw files; bronze batch writes and strict silver typing, keys and registration |
| `src/resonance_data/lake_s3.py` | plain S3 access (raw landing copies, test buckets) |
| `src/resonance_data/fma/` | `download.py` (fetch, verify, land), `csvflat.py` (multi-row headers), `bronze.py`, `silver.py`, `sample.py` (synthetic archive) |
| `src/resonance_data/packages.py` | Maven coordinates; keep `HADOOP_VERSION` equal to the Hadoop version bundled in pyspark |
| `src/resonance_data/musicbrainz/` | `download.py` (LATEST, SHA256SUMS, land), `pgdump.py` (COPY text format), `tables.py` (columns per table), `bronze.py`, `silver.py`, `sample.py` (synthetic export) |
| `src/resonance_data/listenbrainz/` | `download.py` (dump index, `.sha256`, land, resume), `bronze.py` (parquet schema check), `silver.py` (dedup, MBID rules), `sample.py` (synthetic dumps) |
| `dags/`, `airflow/` | the Airflow DAGs (`lake.py`) and the Airflow image (ADR-0007) |
| `src/resonance_data/streaming/` | `events.py`: the Kafka-to-lake streaming job (ADR-0008); `features.py`: the online features it writes to Redis; `e2e.py`: the latency check |
| `schemas/` | Avro event schemas and `register.py`, which registers them (`make stream-up`) |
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
