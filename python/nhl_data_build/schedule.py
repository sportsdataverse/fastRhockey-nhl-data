"""Season schedule — fetch from fastRhockey-nhl-raw, enrich with per-dataset
completion flags, write + publish as ``nhl_schedules``.

Port of ``nhl_data_creation.R``'s STEP 1 (schedule fetch, lines 447-468) and
STEP 5 (completion flags, lines 644-694) -- the two pieces of the R producer
that never got a Python equivalent when this repo cut over to Python compile.
``build.py``/``season.py``'s DATASETS-driven extraction has no schedule source
of its own: the schedule is a fetch of the raw repo's own compiled file, not
something extracted from ``final/{gid}.json``.

Confirmed live 2026-09-09: without this, the release's ``nhl_schedule_{year}``
files for seasons 2014-2018 were never recompiled after fastRhockey-nhl-raw
renamed its own schedule files start-year -> end-year (2026-04-08,
afdddf9e6) -- each held the prior season's content, and 2013-14 was entirely
missing from the release.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import polars as pl
from sportsdataverse._rds import write_rds

from nhl_data_build.config import DATASETS
from nhl_data_build.fetch import RAW_BASE, _default_opener
from nhl_data_build.flatten import prepare_for_parquet
from nhl_data_build.season import RDS_CLASS as _RDS_CLASS

# Every family a schedule row can be flagged against: the 15 DATASETS keys
# plus the derived player_box. pbp_lite mirrors pbp's game_id set 1:1, so it
# gets no flag of its own -- matches the R tribble, which never had one either.
_FLAG_KEYS: list[str] = [key for key, *_ in DATASETS] + ["player_box"]
# R's flag column order (fastRhockey::.nhl_attach_data_flags flag_cols; every
# R-written nhl_schedule_{year}.parquet), keyed by DATASETS key.
_FLAG_ORDER: list[str] = [
    "pbp", "team_box", "player_box", "skater_box", "goalie_box", "game_info", "game_rosters", "scoring",
    "penalties", "scratches", "linescore", "three_stars", "shifts", "officials", "shots_by_period", "shootout",
]  # fmt: skip
assert sorted(_FLAG_ORDER) == sorted(_FLAG_KEYS), "flag order drifted from DATASETS"


def _sanitize_utf8(table: "object") -> "object":
    """Strip schema/field metadata and replace invalid UTF-8 column bytes
    before polars sees any of it.

    Confirmed live 2026-09-09 on season 2010, in two rounds: (1) R/arrow can
    write genuinely non-UTF-8 bytes into a Utf8 COLUMN's data, and (2) even
    after fixing that, the SAME panic recurred from the schema/field-level
    metadata dict (the latin1 key metadata fetch_schedule's docstring already
    called out for the ``polars.read_parquet`` path -- it turns out
    ``pl.from_arrow`` hits the identical FFI schema-conversion code, not a
    separate, safer path). Both are pyarrow-tolerant, polars-Rust-fatal: a
    Rust ``panic!`` (``pyo3_runtime.PanicException``) that is NOT a subclass
    of ``Exception`` and killed the whole process straight through a bare
    ``except Exception`` wrapper in season.py, aborting every remaining
    season in a multi-season compile run. Metadata isn't needed for this
    dataset's columns, so it's simplest to drop it entirely rather than
    attempt to re-encode it; casting each string column to binary is a
    zero-copy reinterpret (no validation), so its bytes can be decoded
    leniently in plain Python instead of Rust's strict validator.
    """
    import pyarrow as pa

    cols = []
    fields = []
    for i, field in enumerate(table.schema):
        col = table.column(i)
        clean_field = field.remove_metadata()
        if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
            raw_bytes = col.cast(pa.binary())
            cleaned = [b.decode("utf-8", "replace") if b is not None else None for b in raw_bytes.to_pylist()]
            cols.append(pa.array(cleaned, type=pa.string()))
        else:
            cols.append(col)
        fields.append(clean_field)
    clean_schema = pa.schema(fields)  # no table-level metadata either
    return pa.Table.from_arrays(cols, schema=clean_schema)


def fetch_schedule(
    season_end_year: int,
    *,
    raw_base: str = RAW_BASE,
    opener: Callable[[str], bytes | None] | None = None,
) -> pl.DataFrame:
    """The raw repo's own compiled schedule for one season (all columns).

    pyarrow, not polars.read_parquet: these files are R/arrow-written and can
    carry non-UTF-8 metadata/column bytes that trip polars' strict Rust-level
    ingestion (see fetch.py, and ``_sanitize_utf8`` above for the full story --
    it turns out pyarrow-then-``pl.from_arrow`` isn't actually a safe bypass on
    its own, contrary to what this docstring originally assumed).
    """
    import pyarrow.parquet as pq

    op = opener or _default_opener
    url = f"{raw_base}/nhl/schedules/parquet/nhl_schedule_{season_end_year}.parquet"
    raw = op(url)
    if raw is None:
        raise FileNotFoundError(f"schedule parquet not found: {url}")
    table = _sanitize_utf8(pq.read_table(io.BytesIO(raw)))
    return pl.from_arrow(table)


# R's tribble names every flag column after its DATASETS key verbatim except
# "pbp", which it stamps "PBP" (nhl_data_creation.R:661, and the same spelling
# is baked into fastRhockey::.nhl_attach_data_flags()'s flag_cols) -- match it
# so a consumer reading nhl_schedule_{year}.parquet across years sees one
# consistent schema, not a two-name drift for just the recompiled seasons.
_FLAG_COLUMN_NAME = {"pbp": "PBP"}


def add_completion_flags(sched: pl.DataFrame, season: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """Port of ``nhl_data_creation.R`` STEP 5 -- one boolean column per dataset
    family, true where that game's data made it into this season's compile."""
    # No cast of game_id itself: the raw file carries R's int32, and an Int64 cast here
    # is what turned the Python-compiled seasons' schedule ids int64.
    exprs = []
    for key in _FLAG_ORDER:
        df = season.get(key)
        ids: set[int] = set()
        if df is not None and "game_id" in df.columns:
            ids = {int(v) for v in df["game_id"].unique().to_list() if v is not None}
        col_name = _FLAG_COLUMN_NAME.get(key, key)
        exprs.append(pl.col("game_id").is_in(sorted(ids)).alias(col_name))
    # unique() keeps no order, so same-day games need the id: without it a rebuild with unchanged
    # data shuffles them, and the changed file hash uploads the schedule again.
    return sched.with_columns(exprs).unique().sort("game_date", "game_id", descending=[True, False])


def _write_r_typed_parquet(df: pl.DataFrame, path: Path) -> None:
    """Write with R/arrow's physical types -- int32 integers, plain ``string`` (polars
    always writes ``large_string``) -- so a compiled season reads back with the same
    arrow schema as every R-written one."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    tbl = df.to_arrow()
    fields = [
        pa.field(
            f.name,
            pa.string() if pa.types.is_large_string(f.type) else pa.int32() if pa.types.is_integer(f.type) else f.type,
        )
        for f in tbl.schema
    ]
    pq.write_table(tbl.cast(pa.schema(fields)), path, compression="gzip")


_FINAL_STATES = ("OFF", "FINAL")
# Below this many finished games a single scoreline is plausible (a test slice, a
# season's first night); above it, it is a placeholder, not results.
_MIN_FINALS_FOR_SCORE_CHECK = 50


def _check_final_scores(df: pl.DataFrame, season_year: int) -> None:
    """Refuse a schedule whose finished games all carry one scoreline.

    Confirmed 2026-11-11: the ``nhl_schedules`` release assets for 2010-2013 and
    2019-2023 (uploaded 2026-07-18, before the Python cutover) gave every final game
    the same score (3-6 for all 1,504 games of 2022, 3-2 for 2023), while the raw
    repo's schedules and this repo's committed copies had the real ones.
    """
    if not {"game_state", "home_score", "away_score"} <= set(df.columns):
        return
    finals = df.filter(pl.col("game_state").is_in(_FINAL_STATES))
    if finals.height < _MIN_FINALS_FOR_SCORE_CHECK:
        return
    if finals.select("home_score", "away_score").unique().height == 1:
        h, a = finals.row(0, named=True)["home_score"], finals.row(0, named=True)["away_score"]
        raise ValueError(
            f"schedule {season_year}: all {finals.height} final games score {a}-{h} (away-home); "
            "placeholder scores, not results -- refusing to write"
        )


def committed_game_ids(nhl_dir: str | Path, season_year: int) -> dict[str, pl.DataFrame]:
    """Each family's ``game_id`` set from this repo's committed season parquets.

    Lets :func:`rebuild_schedule` set the completion flags without recompiling a
    season: the committed ``nhl/{key}/parquet/{prefix}_{year}.parquet`` files are what
    the daily job published for that season. A missing file means that family has no
    games that season, which flags every game False -- the same as a compile would.
    """
    import pyarrow.parquet as pq

    out: dict[str, pl.DataFrame] = {}
    prefixes = [(key, prefix) for key, _field, prefix, _tag, _desc in DATASETS] + [("player_box", "player_box")]
    for key, prefix in prefixes:
        path = Path(nhl_dir) / key / "parquet" / f"{prefix}_{season_year}.parquet"
        if path.exists():
            ids = pq.read_table(path, columns=["game_id"]).column("game_id").to_pylist()
            out[key] = pl.DataFrame({"game_id": ids}, schema={"game_id": pl.Int64})
    return out


def rebuild_schedule(
    nhl_dir: str | Path,
    season_year: int,
    *,
    raw_base: str = RAW_BASE,
    opener: Callable[[str], bytes | None] | None = None,
) -> int:
    """Rewrite one season's schedule from the raw repo, flagged against the committed
    season files -- a schedule-only repair that recompiles no games."""
    sched = fetch_schedule(season_year, raw_base=raw_base, opener=opener)
    enriched = add_completion_flags(sched, committed_game_ids(nhl_dir, season_year))
    return write_schedule(enriched, nhl_dir, season_year)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        prog="python -m nhl_data_build.schedule",
        description="Rebuild season schedules from the raw repo without recompiling the season.",
    )
    ap.add_argument("-s", "--start", type=int, required=True, help="start season end-year (e.g. 2023 = 2022-23)")
    ap.add_argument("-e", "--end", type=int, help="end season end-year (default: --start)")
    ap.add_argument("--nhl-dir", default="nhl", help="this repo's committed nhl/ data dir (read and written)")
    args = ap.parse_args(argv)
    for year in range(args.start, (args.end or args.start) + 1):
        n = rebuild_schedule(args.nhl_dir, year)
        print(f"season {year}: schedule ({n} games) -> {args.nhl_dir}/schedules")
    return 0


def write_schedule(df: pl.DataFrame, out_dir: str | Path, season_year: int) -> int:
    """Write to ``{out_dir}/schedules/{parquet,rds,csv}/nhl_schedule_{year}.*`` --
    the exact path ``fetch.py`` and the raw repo's own convention expect."""
    if df.height == 0:
        return 0
    _check_final_scores(df, season_year)
    flat = prepare_for_parquet(df, "schedules")
    out = Path(out_dir)
    for sub in ("parquet", "rds", "csv"):
        (out / "schedules" / sub).mkdir(parents=True, exist_ok=True)
    stem = f"nhl_schedule_{season_year}"
    _write_r_typed_parquet(flat, out / "schedules" / "parquet" / f"{stem}.parquet")
    write_rds(
        flat,
        out / "schedules" / "rds" / f"{stem}.rds",
        cls=_RDS_CLASS,
        attributes={
            "fastRhockey_timestamp": datetime.now(timezone.utc),
            "fastRhockey_type": "NHL schedule",
        },
    )
    flat.write_csv(out / "schedules" / "csv" / f"{stem}.csv")
    return df.height


def build_and_write_schedule(
    season: dict[str, pl.DataFrame],
    out_dir: str | Path,
    season_year: int,
    *,
    raw_base: str = RAW_BASE,
) -> int:
    sched = fetch_schedule(season_year, raw_base=raw_base)
    enriched = add_completion_flags(sched, season)
    return write_schedule(enriched, out_dir, season_year)


if __name__ == "__main__":
    raise SystemExit(main())
