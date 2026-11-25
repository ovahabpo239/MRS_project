"""Command line entry point: `python -m resonance_data <command>`."""

import argparse
import sys
import tempfile
from pathlib import Path

from resonance_data.fma import bronze, download, sample, silver
from resonance_data.lake_s3 import LakeStore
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
    with tempfile.TemporaryDirectory() as tmp:
        if source == SAMPLE_SOURCE:
            source, expected = str(Path(tmp) / "fma_sample.zip"), None
            sample.write_sample_archive(Path(source))
        archive = Path(tmp) / download.ARCHIVE_NAME
        actual = download.fetch(source, archive, expected)
        batch_id = download.land(archive, actual, LakeStore())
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
        paths = mb_download.fetch_dump(source, name, Path(tmp), verify)
        batch_id = mb_download.land(paths, name, LakeStore())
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
    return parser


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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "smoke":
        return smoke()
    if args.command == "dbt":
        return dbt(args.dbt_args)
    if args.command == "musicbrainz":
        return musicbrainz(args)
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
