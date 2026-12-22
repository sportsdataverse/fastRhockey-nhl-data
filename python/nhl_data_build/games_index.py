"""The two all-season schedule files on ``nhl_schedules``: the master schedule and the
index of games this repo has data for.

Port of ``nhl_data_creation.R``'s STEP 6, which the Python cutover left behind: both
files stopped at 2026-07-22, so ``fastRhockey::nhl_schedule()`` and ``load_nhl_games()``
report no data for any 2026-27 game. The last R build also read a ``2015`` schedule that
held 2015-16, so it lists those 1,321 games twice and none of 2014-15. Reading the
committed season parquets (each checked against its file name) fixes both.

``nhl_schedule_master``     every game of every season
``nhl_games_in_data_repo``  the rows whose ``PBP`` flag is true
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pyarrow.parquet as pq
from sportsdataverse._rds import write_rds

from nhl_data_build.schedule import _sanitize_utf8, _write_r_typed_parquet
from nhl_data_build.season import RDS_CLASS

FIRST_SEASON = 2010
#: published games that may drop out of a rebuilt index (a corrected or voided id), else nothing uploads
MAX_LOST_GAMES = 5
MASTER = "nhl_schedule_master"
INDEX = "nhl_games_in_data_repo"
# fastRhockey_type of each rds, as nhl_data_creation.R labelled its uploads
_RDS_TYPE = {MASTER: "NHL schedules", INDEX: "NHL games available in fastRhockey data repo"}


def build_master(nhl_dir: str | Path) -> pl.DataFrame:
    """Every committed season schedule in one frame, newest game first.

    Raises rather than return a short or wrong table: both files are overwritten in
    place on the release, so a missing season would drop its games for every reader.
    """
    files: dict[int, Path] = {}
    for path in (Path(nhl_dir) / "schedules" / "parquet").glob("nhl_schedule_*.parquet"):
        if m := re.fullmatch(r"nhl_schedule_(\d{4})", path.stem):
            files[int(m[1])] = path
    missing = sorted(set(range(FIRST_SEASON, max(files, default=FIRST_SEASON) + 1)) - set(files))
    if missing:
        raise FileNotFoundError(f"no committed schedule for season(s) {missing} in {nhl_dir}/schedules/parquet")

    frames = []
    for year, path in sorted(files.items()):
        df = pl.from_arrow(_sanitize_utf8(pq.read_table(path)))
        if df["season"].unique().to_list() != [year]:
            raise ValueError(f"{path.name} holds season(s) {sorted(df['season'].unique().to_list())}, not {year}")
        frames.append(df)
    # diagonal: a column added to this season's schedule is null in the older files, as in R's bind_rows
    master = pl.concat(frames, how="diagonal")
    if dupes := master.height - master["game_id"].n_unique():
        raise ValueError(f"{dupes} game_id(s) appear in more than one row of the committed schedules")
    return master.sort("game_date", "game_id", descending=[True, False], nulls_last=True)


def write_games_index(nhl_dir: str | Path) -> dict[str, int]:
    """Write both files to ``{nhl_dir}/{name}.{parquet,rds,csv}``; returns their row counts."""
    master = build_master(nhl_dir)
    frames = {MASTER: master, INDEX: master.filter(pl.col("PBP") == True)}  # noqa: E712
    for name, df in frames.items():
        stem = Path(nhl_dir) / name
        _write_r_typed_parquet(df, stem.with_suffix(".parquet"))
        write_rds(
            df,
            stem.with_suffix(".rds"),
            cls=RDS_CLASS,
            attributes={"fastRhockey_timestamp": datetime.now(timezone.utc), "fastRhockey_type": _RDS_TYPE[name]},
        )
        df.write_csv(stem.with_suffix(".csv"))
    return {name: df.height for name, df in frames.items()}


def check_against_published(index: pl.DataFrame, published_ids: set[int]) -> None:
    """Raise when more than :data:`MAX_LOST_GAMES` published games are not in *index*.

    A game with data keeps it, so the index only grows. Losing games means a stale or
    half-compiled season schedule (its newest file missing, its flags all false).
    """
    lost = published_ids - set(index["game_id"].to_list())
    if len(lost) > MAX_LOST_GAMES:
        raise ValueError(f"{len(lost)} games on the release are missing from the new index, e.g. {sorted(lost)[:3]}")


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        prog="python -m nhl_data_build.games_index",
        description="Rebuild the all-season schedule and games index from the committed season schedules.",
    )
    ap.add_argument("--nhl-dir", default="nhl", help="this repo's committed nhl/ data dir (read and written)")
    rows = write_games_index(ap.parse_args(argv).nhl_dir)
    print(f"games index: {rows[INDEX]} of {rows[MASTER]} scheduled games have data")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
