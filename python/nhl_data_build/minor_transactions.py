"""AHL, ECHL and SPHL transactions: recalls, loans, reassignments, signings, releases, injured reserve.

Usage (from ``python/``)::

    python -m nhl_data_build.minor_transactions [--out-dir ../nhl] [--publish]

The leagues' feed serves only the latest rows and ignores every season, date and page
parameter, so history exists only from the first run (2027-01-02): what a run does not see
before it scrolls off is lost. ``scripts/minor_transactions.sh`` runs four times a day.

Two views of one list are joined: ``statviewfeed`` has the latest 50 rows with few fields,
``modulekit`` the latest 20 with all of them. A row first seen only in the long view has no
``transaction_type``, ``transaction_time``, ``timezone`` or ``other_team``.
"""

from __future__ import annotations

import argparse
import re
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

LEAGUES = ("ahl", "echl", "sphl")
TAG = PREFIX = "minor_hockey_transactions"
SCHEMA = {
    "season": pl.Int32,
    "league": pl.String,
    "transaction_date": pl.Date,
    "transaction_time": pl.String,
    "timezone": pl.String,
    "action": pl.String,
    "transaction_type": pl.String,
    "description": pl.String,
    "player_id": pl.Int32,
    "player_name": pl.String,
    "position": pl.String,
    "team_id": pl.Int32,
    "team_name": pl.String,
    "team_code": pl.String,
    "other_team": pl.String,
}
SAME_MOVE = ("league", "player_id", "team_id", "action", "description")
KEY = ("transaction_date", *SAME_MOVE)


def season_of(day: date) -> int:
    """END year; a season starts on July 1."""
    return day.year + (day.month >= 7)


def _row(league: str, day: str, name: str, **fields) -> dict:
    m = re.fullmatch(r"(.*?)\s*(?:\((\w+)\))?", name.strip())
    row = dict.fromkeys(SCHEMA) | {"league": league, "transaction_date": date.fromisoformat(day)}
    row |= {"player_name": m[1], "position": m[2]}
    return row | {k: v or None for k, v in fields.items()}


def parse(league: str, full: dict, long: list) -> list[dict]:
    """The rows of both views, newest first, one per :data:`KEY`; the full view's row wins."""
    rows = [
        _row(
            league,
            r["transaction_date"],
            r["player_name"],
            transaction_time=r["transaction_time"],
            timezone=r["timezone"],
            action=r["ttype_text"],
            transaction_type=r["title"],
            description=r["detail"],
            player_id=int(r["player_id"]),
            team_id=int(r["team_id"]),
            team_name=r["team_name"],
            team_code=r["team_code"],
            other_team=r["response1"],
        )
        for r in full["SiteKit"]["Transactions"]["transactions"]
    ]
    for r in long[0]["sections"][0]["data"]:
        row, prop = r["row"], r["prop"]
        team = prop.get("team_name") or prop["team_city"]  # the AHL names its teams by city here
        rows.append(
            _row(
                league,
                row["transaction_date"],
                row["player_name"],
                action=row["transaction_type"],
                description=row["transaction"],
                player_id=int(prop["player_name"]["playerLink"]),
                team_id=int(team["teamLink"]),
                team_name=row.get("team_name"),
            )
        )
    seen: dict[tuple, dict] = {}
    for row in rows:
        seen.setdefault(tuple(row[k] for k in KEY), row)
    return list(seen.values())


def merge(stored: list[dict], answer: list[dict], today: date) -> tuple[list[dict], bool]:
    """``(rows, gap)`` for one league: what was stored plus the answer.

    A stored row is dropped only when the league moved it to another date: inside the answer's
    dates, absent from it, and the same move is in it as a new row. Absence alone means nothing,
    because the list restarts short when the playoffs begin. ``gap``: no row of the answer was
    stored, so rows between the two may have been missed.
    """
    old = {tuple(r[k] for k in KEY): r for r in stored}
    new = {tuple(r[k] for k in KEY): r for r in answer}
    added = {k[1:] for k in new.keys() - old.keys()}
    oldest = min((r["transaction_date"] for r in answer), default=date.max)
    kept = {k: r for k, r in old.items() if k in new or k[0] <= oldest or k[1:] not in added}
    for k, r in new.items():
        if k in kept:  # fill what an earlier run did not get, never blank it
            kept[k] = kept[k] | {c: v for c, v in r.items() if v is not None}
        else:
            # a mistyped future date still belongs to the season it was listed in
            kept[k] = r | {"season": season_of(min(r["transaction_date"], today))}
    teams = {r["team_id"]: (r["team_name"], r["team_code"]) for r in kept.values() if r["team_name"]}
    for r in kept.values():
        if not r["team_name"] and r["team_id"] in teams:
            r["team_name"], r["team_code"] = teams[r["team_id"]]
    return list(kept.values()), bool(old and new and not old.keys() & new.keys())


def _path(out: Path, season: int, ext: str) -> Path:
    return out / "minor_transactions" / ext / f"{PREFIX}_{season}.{ext}"


def _write(df: pl.DataFrame, out: Path, season: int) -> list[Path]:
    from sportsdataverse._rds import write_rds

    paths = [_path(out, season, ext) for ext in ("rds", "csv", "parquet")]  # parquet last, as publish wants
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
    write_rds(
        df,
        paths[0],
        cls=["fastRhockey_data", "tbl_df", "tbl", "data.table", "data.frame"],
        attributes={
            "fastRhockey_timestamp": datetime.now(timezone.utc),
            "fastRhockey_type": "AHL, ECHL and SPHL transactions",
        },
    )
    df.write_csv(paths[1])
    df.write_parquet(paths[2])
    return paths


def run(out: Path, today: date, fetch) -> tuple[dict[int, list[Path]], int]:
    """Save what is new. Returns the files written by season, and how many leagues failed."""
    files = sorted((out / "minor_transactions" / "parquet").glob(f"{PREFIX}_*.parquet"))
    before = pl.concat([pl.read_parquet(f) for f in files]) if files else pl.DataFrame(schema=SCHEMA)
    rows, failed = [], 0
    for league in LEAGUES:
        stored = before.filter(league=league).to_dicts()
        try:
            answer = parse(league, fetch(league, "modulekit"), fetch(league, "statviewfeed"))
            merged, gap = merge(stored, answer, today)
        except Exception as exc:  # noqa: BLE001 - one league must not cost the others their rows
            print(f"::error::{league}: {type(exc).__name__}: {exc}")
            merged, gap, failed = stored, False, failed + 1
        else:
            print(f"{league}: {len(answer)} rows served, {len(merged) - len(stored)} new, {len(merged)} saved")
        if gap:
            print(f"::warning::{league}: no served row was saved before, so some may have been missed")
        rows += merged
    order = ["league", *(c for c in SCHEMA if c not in ("league", "season"))]
    after = pl.DataFrame(rows, schema=SCHEMA, orient="row").sort(order)
    written = {}
    for (season,), df in sorted(after.group_by("season", maintain_order=True)):
        if not df.equals(before.filter(season=season).sort(order)):
            written[season] = _write(df, out, season)
    return written, failed


def main(argv: list[str] | None = None) -> int:
    from sportsdataverse.hockeytech._client import hockeytech_api

    from nhl_data_build.publish import _REPO, _publish_dataset

    ap = argparse.ArgumentParser(prog="python -m nhl_data_build.minor_transactions")
    ap.add_argument("--out-dir", default="../nhl")
    ap.add_argument("--publish", action="store_true", help=f"upload the seasons that changed to {TAG}")
    a = ap.parse_args(argv)
    today = datetime.now(ZoneInfo("America/New_York")).date()
    out = Path(a.out_dir)
    written, failed = run(out, today, lambda lg, feed: hockeytech_api(lg, feed=feed, view="transactions"))
    if a.publish:
        # The current season every time: an upload that failed last run is repaired by this one.
        season = season_of(today)
        for s in sorted({season, *written}):
            paths = [p for ext in ("rds", "csv", "parquet") if (p := _path(out, s, ext)).exists()]
            if paths:
                print(f"{s}: {len(_publish_dataset(paths, TAG, repo=_REPO, dry_run=False))} files uploaded")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
