"""Command line entry point: `python -m resonance_data <command>`."""

import argparse
import sys
import tempfile
from pathlib import Path

from resonance_data import catalog
from resonance_data.fma import bronze, download, sample, silver
from resonance_data.lake_s3 import LakeStore
from resonance_data.listenbrainz import bronze as lb_bronze
from resonance_data.listenbrainz import download as lb_download
from resonance_data.listenbrainz import sample as lb_sample
from resonance_data.listenbrainz import silver as lb_silver
from resonance_data.musicbrainz import bronze as mb_bronze
from resonance_data.musicbrainz import download as mb_download
from resonance_data.musicbrainz import sample as mb_sample
from resonance_data.musicbrainz import silver as mb_silver
from resonance_data.musicbrainz.tables import ARCHIVES as MB_ARCHIVES
from resonance_data.spark import get_spark, lake_uri

DBT_DIR = Path(__file__).resolve().parents[2] / "dbt"

# `--source sample` lands the synthetic archive instead of downloading the real one.
SAMPLE_SOURCE = "sample"


def smoke() -> int:
    """Writes a Delta table to the lake, reads it back and registers it in the metastore."""
    spark = get_spark("smoke", hive=True)
    path = lake_uri("bronze", "_smoke")
    spark.range(5).withColumnRenamed("id", "n").write.format("delta").mode("overwrite").save(path)
    rows = spark.read.format("delta").load(path).count()
    spark.sql("CREATE DATABASE IF NOT EXISTS scratch")
    spark.sql(f"CREATE TABLE IF NOT EXISTS scratch.smoke USING delta LOCATION '{path}'")
    via_catalog = spark.table("scratch.smoke").count()
    print(f"delta rows at {path}: {rows}; through the metastore: {via_catalog}")
    return 0 if rows == via_catalog == 5 else 1


def fma_download(source: str, sha1: str) -> int:
    """Downloads (or copies) the FMA metadata archive, verifies it and lands it in the lake."""
    expected = None if sha1 == "none" else sha1
    store = LakeStore()
    # The batch id comes from the SHA-1, so a known archive that is landed needs no download.
    if expected and source != SAMPLE_SOURCE:
        batch_id = download.batch_id_for(expected)
        if store.exists(download.raw_key(batch_id)):
            store.put_text(download.LATEST_KEY, batch_id)
            print(f"already landed at {download.raw_key(batch_id)}; batch_id={batch_id}")
            return 0
    with tempfile.TemporaryDirectory() as tmp:
        if source == SAMPLE_SOURCE:
            source, expected = str(Path(tmp) / "fma_sample.zip"), None
            sample.write_sample_archive(Path(source))
        archive = Path(tmp) / download.ARCHIVE_NAME
        actual = download.fetch(source, archive, expected)
        batch_id = download.land(archive, actual, store)
    print(f"batch_id={batch_id}")
    return 0


def resolve_batch(
    store: LakeStore, batch_id: str | None, latest_key: str = download.LATEST_KEY
) -> str:
    """The given batch id, or the latest landed one."""
    return batch_id or store.get_text(latest_key)


def fma_bronze(batch_id: str | None) -> int:
    """Loads the landed archive of a batch (default: the latest) into the bronze tables."""
    store = LakeStore()
    batch = resolve_batch(store, batch_id)
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / download.ARCHIVE_NAME
        store.download(download.raw_key(batch), archive)
        bronze.run_bronze(get_spark("fma-bronze"), archive, batch)
    return 0


def fma_silver(batch_id: str | None) -> int:
    """Builds the silver tables from one bronze batch (default: the latest) and registers them."""
    batch = resolve_batch(LakeStore(), batch_id)
    silver.run_silver(get_spark("fma-silver", hive=True), batch)
    return 0


def mb_download_step(source: str, dump: str | None, verify: bool) -> int:
    """Fetches one MusicBrainz full export (default: the latest), verifies it and lands it."""
    with tempfile.TemporaryDirectory() as tmp:
        if source == SAMPLE_SOURCE:
            source = str(Path(tmp) / "mb_sample")
            mb_sample.write_sample_dump(Path(source))
        name = mb_download.check_dump_name(dump) if dump else mb_download.latest_dump(source)
        store = LakeStore()
        keys = [mb_download.raw_key(name, archive) for archive in MB_ARCHIVES]
        if all(store.exists(key) for key in keys):
            store.put_text(mb_download.LATEST_KEY, name)
            print(f"dump {name} already landed; batch_id={name}")
            return 0
        paths = mb_download.fetch_dump(source, name, Path(tmp), verify)
        batch_id = mb_download.land(paths, name, store)
    print(f"batch_id={batch_id}")
    return 0


def mb_bronze_step(batch_id: str | None) -> int:
    """Loads the landed archives of a dump (default: the latest) into the bronze tables."""
    store = LakeStore()
    batch = resolve_batch(store, batch_id, mb_download.LATEST_KEY)
    with tempfile.TemporaryDirectory() as tmp:
        archives = {}
        for archive in MB_ARCHIVES:
            archives[archive] = Path(tmp) / archive
            store.download(mb_download.raw_key(batch, archive), archives[archive])
        mb_bronze.run_bronze(get_spark("musicbrainz-bronze"), archives, batch)
    return 0


def mb_silver_step(batch_id: str | None) -> int:
    """Builds the MusicBrainz silver tables from one bronze batch and registers them."""
    batch = resolve_batch(LakeStore(), batch_id, mb_download.LATEST_KEY)
    mb_silver.run_silver(get_spark("musicbrainz-silver", hive=True), batch)
    return 0


def lb_download_step(source: str, days: int, dumps: list[str], verify: bool) -> int:
    """Fetches the incremental dumps of the last `days` dates (or the given ones) and lands them."""
    with tempfile.TemporaryDirectory() as tmp:
        if source == SAMPLE_SOURCE:
            source = str(Path(tmp) / "lb_sample")
            lb_sample.write_sample_dumps(get_spark("listenbrainz-sample"), Path(source))
        if dumps:
            batches = [lb_download.check_batch(dump) for dump in dumps]
        else:
            batches = lb_download.recent(lb_download.list_dumps(source), days)
        print(f"{len(batches)} dumps: {', '.join(batches)}")
        landed = lb_download.download(source, batches, Path(tmp), LakeStore(), verify)
    print(f"landed {len(landed)} new of {len(batches)} dumps")
    return 0


def lb_bronze_step(batch_id: str | None) -> int:
    """Loads one landed dump, or every landed dump not in bronze yet, into bronze."""
    store = LakeStore()
    spark = get_spark("listenbrainz-bronze")
    if batch_id:
        batches = [lb_download.check_batch(batch_id)]
    else:
        loaded = lb_bronze.loaded_batches(spark)
        batches = [b for b in lb_download.landed_batches(store) if b not in loaded]
    for batch in batches:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / lb_download.archive_name(batch)
            store.download(lb_download.raw_key(batch), archive)
            members = Path(tmp) / "members"
            members.mkdir()
            lb_bronze.run_bronze(spark, archive, batch, members)
    print(f"bronze listenbrainz: loaded {len(batches)} dumps")
    return 0


def lb_silver_step() -> int:
    """Rebuilds the ListenBrainz silver tables from every bronze batch and registers them."""
    lb_silver.run_silver(get_spark("listenbrainz-silver", hive=True))
    return 0


def dbt(args: list[str]) -> int:
    """Runs dbt inside a Spark session configured by `get_spark`, so dbt reuses it."""
    from dbt.cli.main import dbtRunner

    get_spark("dbt", hive=True)
    result = dbtRunner().invoke(
        [*args, "--project-dir", str(DBT_DIR / "resonance"), "--profiles-dir", str(DBT_DIR)]
    )
    return 0 if result.success else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="resonance_data")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("smoke", help="check Spark + Delta + S3 + metastore end to end")

    dbt_parser = sub.add_parser("dbt", help="run a dbt command, e.g. `dbt build`")
    dbt_parser.add_argument("dbt_args", nargs=argparse.REMAINDER)

    fma = sub.add_parser("fma", help="Free Music Archive metadata").add_subparsers(
        dest="step", required=True
    )
    dl = fma.add_parser("download", help="fetch the archive and land it in the lake")
    dl.add_argument(
        "--source",
        default=download.FMA_METADATA_URL,
        help=f"URL, local zip path, or '{SAMPLE_SOURCE}' for the synthetic archive",
    )
    dl.add_argument(
        "--sha1", default=download.FMA_METADATA_SHA1, help="expected SHA-1, or 'none' to skip"
    )
    br = fma.add_parser("bronze", help="load a landed archive into the bronze tables")
    br.add_argument("--batch", default=None, help="batch id (default: the latest landed)")
    sv = fma.add_parser("silver", help="type, validate and split one bronze batch into silver")
    sv.add_argument("--batch", default=None, help="batch id (default: the latest landed)")
    sm = fma.add_parser("sample", help="write a tiny synthetic archive (tests, CI, demos)")
    sm.add_argument("--out", required=True, help="path of the zip to write")

    mb = sub.add_parser("musicbrainz", help="MusicBrainz database dumps").add_subparsers(
        dest="step", required=True
    )
    mdl = mb.add_parser("download", help="fetch a full export, verify it and land it")
    mdl.add_argument(
        "--source",
        default=mb_download.DUMP_URL,
        help=f"export root (URL or local directory), or '{SAMPLE_SOURCE}' for the synthetic one",
    )
    mdl.add_argument(
        "--dump", default=None, help="dump name, e.g. 20261118-002316 (default: LATEST)"
    )
    mdl.add_argument(
        "--no-verify", dest="verify", action="store_false", help="skip the SHA256SUMS check"
    )
    for step, text in (
        ("bronze", "load a landed dump into the bronze tables"),
        ("silver", "type, validate and conform one bronze batch into silver"),
    ):
        mb.add_parser(step, help=text).add_argument(
            "--batch", default=None, help="batch id (default: the latest landed)"
        )
    msm = mb.add_parser("sample", help="write a tiny synthetic export (tests, CI, demos)")
    msm.add_argument("--out", required=True, help="directory to write the export root to")

    lb = sub.add_parser("listenbrainz", help="ListenBrainz listens").add_subparsers(
        dest="step", required=True
    )
    ldl = lb.add_parser("download", help="fetch incremental Spark dumps, verify and land them")
    ldl.add_argument(
        "--source",
        default=lb_download.INCREMENTAL_URL,
        help=f"incremental/ root (URL or local directory), or '{SAMPLE_SOURCE}'",
    )
    ldl.add_argument("--days", type=int, default=7, help="dates to fetch, newest first (default 7)")
    ldl.add_argument(
        "--dump", action="append", default=[], help="a dump, e.g. 2810-20261126-000002 (repeatable)"
    )
    ldl.add_argument(
        "--no-verify", dest="verify", action="store_false", help="skip the .sha256 check"
    )
    lb.add_parser("bronze", help="load landed dumps that are not in bronze yet").add_argument(
        "--batch", default=None, help="reload one dump (default: every new one)"
    )
    lb.add_parser("silver", help="rebuild silver from every bronze dump")
    lsm = lb.add_parser("sample", help="write a tiny synthetic incremental root (tests, demos)")
    lsm.add_argument("--out", required=True, help="directory to write the incremental root to")

    st = sub.add_parser("stream", help="streaming jobs (ADR-0008)").add_subparsers(
        dest="job", required=True
    )
    ev = st.add_parser("events", help="events.user.v1 into bronze/events, until stopped")
    ev.add_argument(
        "--once", action="store_true", help="process what is in the topic, then stop (backfill)"
    )

    evs = sub.add_parser("events", help="the streamed user events, in batch").add_subparsers(
        dest="step", required=True
    )
    evs.add_parser("silver", help="rebuild silver from all of bronze/events")
    evs.add_parser("sample", help="write synthetic bronze/events, if there are none (CI, demos)")

    cat = sub.add_parser("catalog", help="the app's track catalog").add_subparsers(
        dest="step", required=True
    )
    seed = cat.add_parser("seed", help="copy popular FMA tracks from gold to Postgres")
    seed.add_argument("--limit", type=int, default=500, help="how many tracks (default 500)")
    return parser


def listenbrainz(args: argparse.Namespace) -> int:
    if args.step == "download":
        return lb_download_step(args.source, args.days, args.dump, args.verify)
    if args.step == "sample":
        batches = lb_sample.write_sample_dumps(get_spark("listenbrainz-sample"), Path(args.out))
        print(f"wrote {args.out}: {', '.join(batches)}")
        return 0
    if args.step == "silver":
        return lb_silver_step()
    return lb_bronze_step(args.batch)


def musicbrainz(args: argparse.Namespace) -> int:
    if args.step == "download":
        return mb_download_step(args.source, args.dump, args.verify)
    if args.step == "sample":
        dump = mb_sample.write_sample_dump(Path(args.out))
        print(f"wrote {args.out}/{dump}")
        return 0
    if args.step == "silver":
        return mb_silver_step(args.batch)
    return mb_bronze_step(args.batch)


def user_events(args: argparse.Namespace) -> int:
    # Imported here for the same reason as the streaming job in `main`.
    from resonance_data.streaming import sample as events_sample
    from resonance_data.streaming import silver as events_silver

    if args.step == "sample":
        written = events_sample.write_sample(get_spark("events-sample"))
        print("wrote the sample to bronze/events" if written else "bronze/events exists, kept")
        return 0
    events_silver.run_silver(get_spark("events-silver", hive=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "smoke":
        return smoke()
    if args.command == "dbt":
        return dbt(args.dbt_args)
    if args.command == "musicbrainz":
        return musicbrainz(args)
    if args.command == "listenbrainz":
        return listenbrainz(args)
    if args.command == "stream":
        # Imported here: it pulls in the Avro functions, which the batch commands do not need.
        from resonance_data.streaming import events

        return events.run(once=args.once)
    if args.command == "events":
        return user_events(args)
    if args.command == "catalog":
        return catalog.seed(args.limit)
    if args.step == "download":
        return fma_download(args.source, args.sha1)
    if args.step == "sample":
        sample.write_sample_archive(Path(args.out))
        print(f"wrote {args.out}")
        return 0
    if args.step == "silver":
        return fma_silver(args.batch)
    return fma_bronze(args.batch)


if __name__ == "__main__":
    sys.exit(main())
