"""Season compile driver — read the raw repo's ``final/{gid}.json`` → datasets → parquet.

Port of the per-season loop in ``nhl_data_creation.R``: read every per-game ``final.json``
(the output of the Python scraper in ``fastRhockey-nhl-raw``), build the season-level
datasets, flatten nested columns, and write parquet per dataset (+ ``pbp_lite`` and the
combined ``player_box``). Publish to the ``sportsdataverse-data`` ``nhl_*`` releases is a
follow-up (left to a thin ``gh release upload`` wrapper / CI).
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from sportsdataverse._rds import write_rds

from nhl_data_build.build import build_season, pbp_lite, season_rosters
from nhl_data_build.config import DATASETS, TYPES
from nhl_data_build.flatten import prepare_for_parquet

# R writes these with a plain ``saveRDS(df)`` (R/nhl_data_creation.R:320) — no
# custom S3 stamp — so mirror a plain data.frame rather than a ``*_data`` class.
# The stamp ``fastRhockey:::make_fastRhockey_data()`` applies (fastRhockey/R/utils.R:364).
#
# R's own producer writes a bare ``saveRDS(df, compress = "xz")``, so the released files
# carry none of this — and ``rbindlist_with_attrs()`` (utils.R:400) reads
# fastRhockey_timestamp / fastRhockey_type off the last season's file to re-attach after
# the bind, so every load_nhl_*() call currently gets NULL for both and prints a blank
# header. Stamping here populates them for the first time.
RDS_CLASS: tuple[str, ...] = (
    "fastRhockey_data",
    "tbl_df",
    "tbl",
    "data.table",
    "data.frame",
)


def _season_start(game_id: int) -> int:
    return int(str(game_id)[:4])


def iter_final_dir(final_dir: str | Path, season_end_year: int | None = None) -> Iterator[dict]:
    """Yield each ``final/{gid}.json`` in ``final_dir`` one at a time (optionally one season).

    A generator (not a list) so a full season can be compiled without holding every game's
    parsed JSON in memory at once — the key to fitting a standard CI runner."""
    d = Path(final_dir)
    if not d.is_dir():  # fail fast on a bad --final-dir rather than silently compiling 0 games
        raise FileNotFoundError(f"final dir not found: {final_dir}")
    for p in sorted(d.glob("*.json")):
        try:
            gid = int(p.stem)
        except ValueError:
            continue
        if season_end_year is not None and _season_start(gid) != season_end_year - 1:
            continue
        try:
            yield json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue


def read_final_dir(final_dir: str | Path, season_end_year: int | None = None) -> list[dict]:
    """Eager list of every ``final/{gid}.json`` (thin wrapper over :func:`iter_final_dir`)."""
    return list(iter_final_dir(final_dir, season_end_year))


def build_season_from_dir(final_dir: str | Path, season_end_year: int | None = None) -> dict[str, pl.DataFrame]:
    """Stream final JSONs from a local dir and compile the season datasets (memory-bounded)."""
    return build_season(iter_final_dir(final_dir, season_end_year))


def write_datasets(
    season: dict[str, pl.DataFrame],
    out_dir: str | Path,
    season_year: int,
    timestamp: datetime | None = None,
) -> dict[str, int]:
    """Flatten + write each dataset to ``{out_dir}/{key}/{parquet,rds,csv}/{prefix}_{year}.*``.

    All three released formats are written from the same flattened frame, so they
    share one schema. ``rds``/``csv`` are release artifacts — they ship to the tag
    and are not committed to this repo.

    Each rds carries the ``make_fastRhockey_data`` stamp: the fastRhockey_data class
    chain plus fastRhockey_timestamp / fastRhockey_type. ``timestamp`` defaults to now
    and is injectable so tests can assert a fixed value.
    """
    out = Path(out_dir)
    written: dict[str, int] = {}
    stamped_at = timestamp or datetime.now(timezone.utc)

    def _write(df: pl.DataFrame, key: str, prefix: str) -> None:
        if df is None or df.height == 0:
            return
        flat = prepare_for_parquet(df, key)
        for sub in ("parquet", "rds", "csv"):
            (out / key / sub).mkdir(parents=True, exist_ok=True)
        stem = f"{prefix}_{season_year}"
        flat.write_parquet(out / key / "parquet" / f"{stem}.parquet", compression="gzip")
        write_rds(
            flat,
            out / key / "rds" / f"{stem}.rds",
            cls=RDS_CLASS,
            attributes={
                # one timestamp for the whole season run, as R's single Sys.time() would be
                "fastRhockey_timestamp": stamped_at,
                "fastRhockey_type": TYPES.get(key, key),
            },
        )
        flat.write_csv(out / key / "csv" / f"{stem}.csv")
        written[key] = df.height

    for key, _field, prefix, _tag, _desc in DATASETS:
        _write(season.get(key), key, prefix)
    if "pbp" in season:
        _write(pbp_lite(season["pbp"]), "pbp_lite", "play_by_play_lite")
    _write(season.get("player_box"), "player_box", "player_box")
    if "game_rosters" in season:
        _write(season_rosters(season["game_rosters"], season_year), "rosters", "rosters")
    return written


def in_game_wp_enabled() -> bool:
    """``NHL_PBP_IN_GAME_WP=1`` appends the in-game WP columns to the pbp compile (default: off)."""
    return os.environ.get("NHL_PBP_IN_GAME_WP", "0") == "1"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m nhl_data_build.season",
        description="Compile NHL season datasets from the raw repo's final JSONs.",
    )
    ap.add_argument("-s", "--start", type=int, required=True, help="start season end-year (e.g. 2025 = 2024-25)")
    ap.add_argument("-e", "--end", type=int, help="end season end-year (default: --start)")
    ap.add_argument("--final-dir", required=True, help="dir of final/{gid}.json (fastRhockey-nhl-raw nhl/json/final)")
    ap.add_argument("--out-dir", default="nhl")
    ap.add_argument(
        "--families", nargs="+", default=None, metavar="KEY", help="restrict to these dataset families (default: all)"
    )
    ap.add_argument(
        "--player-bio",
        default=None,
        metavar="PATH_OR_URL",
        help="nhl-raw bio index supplying game_rosters handedness (default: sibling "
        "checkout if present, else the raw repo URL). Pass '' to skip the join.",
    )
    args = ap.parse_args(argv)
    if args.families:
        from nhl_data_build.config import TYPES

        unknown = sorted(set(args.families) - set(TYPES))
        if unknown:
            ap.error(f"unknown families: {unknown} (known: {sorted(TYPES)})")
    for year in range(args.start, (args.end or args.start) + 1):
        season = build_season_from_dir(args.final_dir, season_end_year=year)
        if args.families:
            season = {k: v for k, v in season.items() if k in args.families}
        # Handedness is not in the game feed -- it comes from nhl-raw's per-player
        # landing capture. Enrichment, not a dependency: an unreachable index nulls
        # the column and the season still builds (see player_bio.load_player_bio).
        if "game_rosters" in season and args.player_bio != "":
            from nhl_data_build.player_bio import attach_player_bio, coverage

            season["game_rosters"] = attach_player_bio(season["game_rosters"], source=args.player_bio)
            cov = coverage(season["game_rosters"])
            print(f"season {year}: handedness on {cov['matched']:,}/{cov['rows']:,} roster rows ({cov['pct']}%)")
        # In-game WP columns (sdv-py nhl_in_game_win_prob), appended after every existing column;
        # nhl_pbp_lite is derived from this frame in write_datasets, so it carries them too.
        # OFF until the combined nhl_pbp_full rebuild (ClaudeCowork notes/2026-11-30-nhl-pbp-full-rebuild.md)
        # turns it on: a daily run must not republish one season with WP ahead of the refit model and
        # the other seventeen. Flip the default to on in the commit that follows the rebuild.
        if "pbp" in season and in_game_wp_enabled():
            from nhl_data_build.in_game_wp import add_in_game_wp

            season["pbp"] = add_in_game_wp(season["pbp"])
        written = write_datasets(season, args.out_dir, year)
        print(f"season {year}: {sum(written.values())} rows across {len(written)} datasets -> {args.out_dir}")
        # --families narrows `season` to a subset of dataset keys; the
        # schedule's completion flags need EVERY family's game_id set (a
        # narrowed run would otherwise flag every excluded family False for
        # every game, overwriting correct, previously-published flags). A
        # --families rerun is for one dataset, not the schedule -- skip it.
        if args.families:
            print(f"season {year}: schedule skipped (--families narrows the completion flags)")
        else:
            try:
                from nhl_data_build.schedule import build_and_write_schedule

                n_sched = build_and_write_schedule(season, args.out_dir, year)
                print(f"season {year}: schedule ({n_sched} games) -> {args.out_dir}/schedules")
            except Exception as exc:  # noqa: BLE001 — one season's schedule build
                # (missing raw parquet, an unexpected game_id dtype/null in an
                # older season) must not abort every OTHER season's compile.
                print(
                    f"season {year}: schedule build failed ({type(exc).__name__}: {exc}) -- skipping schedule dataset"
                )
    if not args.families:
        from nhl_data_build.games_index import refresh_games_index

        refresh_games_index(args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
