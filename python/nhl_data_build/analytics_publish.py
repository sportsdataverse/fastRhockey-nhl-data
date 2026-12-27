"""Build the sportsdataverse-py NHL analytics and publish one sportsdataverse-data release per analytic.

Every table is computed by sportsdataverse-py's public function, never re-implemented here: this
module only loads the inputs, calls the function, adds ``season`` where the function does not, and
writes ``{tag}_{season}.{rds,csv,parquet}`` (the ``pwhl_xg_pbp`` layout: the stem is the tag).

The release design (ClaudeCowork ``notes/2026-11-30-fastRhockey-analytics-port-plan.md``,
"Release design"): one tag per analytic, named after the sdv-py function. Each tag also carries
``{tag}_manifest.json`` -- the sdv-py commit, this repo's commit and, per season, the row count and
the sha256 of each file -- uploaded LAST, so a reader of the new manifest finds the files it names,
plus the ``timestamp``/``package_function`` sidecars, stamped only when something uploaded.

Families (``--only``):

* ``impact`` -- goaltending, special teams, RAPM, line ratings and WAR, one row per player- (or
  unit-) season, from the season's ``load_nhl_pbp_full`` + ``load_nhl_shifts`` frames. The shots are
  scored once and the stints built once, then shared, and one 5v5 RAPM feeds the ratings, the lines
  and WAR. A season's regular season and playoffs count together. ``--xg-model`` names the shot
  model: ``v2`` (the default, ``nhl_shot_quality``, read from this repo's committed ``models/`` unless
  ``--model-dir`` says otherwise) or ``v1`` (the ``nhl_xg_models`` release's first boosters, the
  play-by-play files' ``xg``).
* ``pregame`` -- the as-of tables. For every game date ``d`` of the season:
  ``nhl_team_ratings(season, as_of_date=d)`` (games strictly before ``d``) is that date's rating
  snapshot; ``nhl_predict_games`` prices the games on ``d`` from that snapshot alone;
  ``nhl_player_props`` projects the games on ``d`` with the same snapshot passed through its
  ``team_ratings=`` hook (its per-player rate is already strictly prior). The score and total-goals
  distributions are ``nhl_score_distribution`` / ``nhl_total_goals_distribution`` over those
  predictions. A season's first game date has no snapshot, so its games get no pregame rows.
* ``edge`` -- NHL EDGE puck and player tracking, 2022 onward: ``nhl_edge_season`` for the skaters,
  goalies and teams, regular season and playoffs apart in ``game_type``, and
  ``nhl_edge_skating_value`` over the regular season's skaters. EDGE is read one player and one
  topic at a time, about 46 minutes for 2022, its first season, so ``all`` leaves this family
  out: name it.

Blocked analytics are registered so ``--list`` shows them, and are never built or uploaded:
the microstat tables need an api-web pbp source sdv-py does not expose yet.

Usage::

    python -m nhl_data_build.analytics_publish --list
    python -m nhl_data_build.analytics_publish --seasons 2024                       # build into dist/analytics
    python -m nhl_data_build.analytics_publish --seasons 2024 --upload --dry-run    # + what would upload
    python -m nhl_data_build.analytics_publish --seasons 2010-2024 --only impact --upload
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import importlib.metadata
import json
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from sportsdataverse._rds import write_rds
from sportsdataverse.release import upload_release_sidecars

from nhl_data_build import publish
from nhl_data_build.season import RDS_CLASS

REPO_ROOT = Path(__file__).resolve().parents[2]
FIRST_SEASON = 2010
#: Where ``--xg-model v2`` reads its boosters: the committed files, so a table never depends on
#: whether (or which) v2 files are on the ``nhl_xg_models`` release.
MODEL_DIR = REPO_ROOT / "models"
XG_MODELS = ("v1", "v2")
FORMATS = ("rds", "csv", "parquet")  # parquet last: a matching parquet means its siblings finished
#: Model tags with no loader name their producer (the pwhl_xg_pbp / ncaa_*_rapm convention); each
#: switches to ``fastRhockey::load_{tag}()`` when that loader merges.
PRODUCER = "python/nhl_data_build/analytics_publish.py"
PKG_FUNCTION: dict[str, str] = {}

_WEB_PBP_BLOCK = "blocked: needs api-web (Task-0.1) pbp; sdv-py has no public source or converter yet"


@dataclasses.dataclass(frozen=True)
class Analytic:
    tag: str
    family: str
    function: str
    grain: str
    first_season: int = FIRST_SEASON
    blocked: str | None = None


ANALYTICS: tuple[Analytic, ...] = (
    Analytic("nhl_goalie_gsax", "impact", "nhl_goalie_gsax", "goalie-season"),
    Analytic("nhl_special_teams_value", "impact", "nhl_special_teams_value", "skater-season"),
    Analytic("nhl_skater_rapm", "impact", "nhl_skater_rapm", "skater-season"),
    Analytic("nhl_unit_ratings", "impact", "nhl_unit_ratings", "unit-season"),
    Analytic("nhl_skater_war", "impact", "nhl_skater_war", "skater-season"),
    Analytic("nhl_expected_assists", "microstat", "nhl_expected_assists", "player-season", blocked=_WEB_PBP_BLOCK),
    Analytic("nhl_faceoff_value", "microstat", "nhl_faceoff_value", "player-season", blocked=_WEB_PBP_BLOCK),
    Analytic("nhl_penalty_value", "microstat", "nhl_penalty_value", "player-season", blocked=_WEB_PBP_BLOCK),
    Analytic("nhl_zone_transitions", "microstat", "nhl_zone_transitions", "player-season", blocked=_WEB_PBP_BLOCK),
    Analytic("nhl_edge_skater_season", "edge", "nhl_edge_season", "skater-season x game type", first_season=2022),
    Analytic("nhl_edge_goalie_season", "edge", "nhl_edge_season", "goalie-season x game type", first_season=2022),
    Analytic("nhl_edge_team_season", "edge", "nhl_edge_season", "team-season x game type", first_season=2022),
    Analytic("nhl_edge_skating_value", "edge", "nhl_edge_skating_value", "skater-season", first_season=2022),
    Analytic("nhl_team_ratings", "pregame", "nhl_team_ratings", "team x game date (as-of)"),
    Analytic("nhl_game_predictions", "pregame", "nhl_predict_games", "game (pregame)"),
    Analytic("nhl_score_distribution", "pregame", "nhl_score_distribution", "game x final score (top 10)"),
    Analytic("nhl_total_goals_distribution", "pregame", "nhl_total_goals_distribution", "game x total goals"),
    Analytic("nhl_player_props", "pregame", "nhl_player_props", "player x game x stat (pregame)"),
)
BY_TAG = {a.tag: a for a in ANALYTICS}
FAMILIES = ("impact", "pregame", "edge")
#: What ``--only all`` builds. EDGE is asked for by name: thousands of requests to the league's site.
ALL_FAMILIES = ("impact", "pregame")


def hold_reason(a: Analytic, season: int) -> str | None:
    """Why *a* may not be built or published for *season*; ``None`` when it may."""
    if a.blocked:
        return a.blocked
    if season < a.first_season:
        return f"{a.tag} starts in {a.first_season}"
    return None


# ----------------------------------------------------------------------------- inputs


class SeasonInputs:
    """The sdv-py loaders, memoized per season: one download per dataset per run."""

    def __init__(self) -> None:
        from sportsdataverse.nhl import nhl_loaders

        self._loaders = {
            "pbp": nhl_loaders.load_nhl_pbp_full,
            "shifts": nhl_loaders.load_nhl_shifts,
            "schedule": nhl_loaders.load_nhl_schedules,
            "skater_box": nhl_loaders.load_nhl_skater_boxscores,
            "rosters": nhl_loaders.load_nhl_rosters,
        }
        self._memo: dict[tuple[str, int], pl.DataFrame] = {}

    def get(self, name: str, season: int) -> pl.DataFrame:
        key = (name, season)
        if key not in self._memo:
            self._memo[key] = self._loaders[name](season)
        return self._memo[key]

    def forget(self, season: int) -> None:
        """Drop *season*'s frames (a season's pbp is ~1M rows: a backfill must not hold them all)."""
        self._memo = {k: v for k, v in self._memo.items() if k[1] != season}

    def many(self, name: str) -> Callable[..., pl.DataFrame]:
        """A ``loader(seasons)`` drop-in over the memo (an int or a list of seasons)."""

        def load(seasons, return_as_pandas: bool = False) -> pl.DataFrame:
            seasons = [seasons] if isinstance(seasons, int) else list(seasons)
            out = pl.concat([self.get(name, s) for s in seasons], how="diagonal_relaxed")
            return out.to_pandas() if return_as_pandas else out

        return load


@contextlib.contextmanager
def memoized_team_rating_loaders(inputs: SeasonInputs) -> Iterator[None]:
    """Route ``nhl_team_ratings``' in-body loader imports to the memo for the ``with`` block.

    Stopgap: ``nhl_team_ratings`` loads the season's pbp and schedule itself, so one call per game
    date re-downloads ~40 MB each time. Remove this when sdv-py gives it a preloaded-frame or
    per-date history entry point (requested 2026-11-30).
    """
    from sportsdataverse.nhl import nhl_loaders

    saved = {n: getattr(nhl_loaders, n) for n in ("load_nhl_pbp_full", "load_nhl_schedules")}
    nhl_loaders.load_nhl_pbp_full = inputs.many("pbp")
    nhl_loaders.load_nhl_schedules = inputs.many("schedule")
    try:
        yield
    finally:
        for name, fn in saved.items():
            setattr(nhl_loaders, name, fn)


# ----------------------------------------------------------------------------- builders


def _with_season(df: pl.DataFrame, season: int) -> pl.DataFrame:
    if "season" in df.columns:
        df = df.with_columns(pl.col("season").cast(pl.Int64))
        if df.height and not (df["season"] == season).all():
            raise ValueError(f"season column {df['season'].unique().to_list()} is not {season}")
        return df
    return df.select(pl.lit(season, dtype=pl.Int64).alias("season"), pl.all())


def shot_model_files(xg_model: str, model_dir: Path | None = None) -> tuple[Path, str]:
    """The shot model's directory and its label, ``"v2 2026-12-24"``: the version its own manifest names.

    Every season of a build scores from this directory. Without one, sdv-py asks the release again for
    each season, so a release that changed during a long build would mix two models under one label.
    """
    from sportsdataverse.nhl.nhl_xg import ensure_xg_models

    if xg_model == "v2":
        files = model_dir or MODEL_DIR
        meta = files / "xg_v2_meta.json"
    else:
        files = ensure_xg_models(model_dir)
        meta = files / "xg_model_meta.json"
    version = json.loads(meta.read_text(encoding="utf-8")).get("version")
    if not version:  # the committed v1 file has none: only the released manifest names its version
        raise ValueError(f"{meta} names no version, so the build could not say which model scored it")
    return files, f"{xg_model} {version}"


def build_impact(
    season: int, inputs: SeasonInputs, tags: set[str], *, xg_model: str = "v2", model_dir: Path | None = None
) -> dict[str, pl.DataFrame]:
    """The player- and unit-season impact tables for one season; an impact tag with no builder raises.

    Every table reads the same scored shots, the same stints and the same constants set, so the
    tables of one build can be compared: ``xg_model`` picks all three.
    """
    from sportsdataverse.nhl._impact_xg import score_shots
    from sportsdataverse.nhl.nhl_gsax import nhl_goalie_gsax
    from sportsdataverse.nhl.nhl_rapm import build_stints, nhl_skater_rapm
    from sportsdataverse.nhl.nhl_special_teams import nhl_special_teams_value
    from sportsdataverse.nhl.nhl_unit_ratings import nhl_unit_ratings
    from sportsdataverse.nhl.nhl_war import nhl_skater_war

    if unknown := tags - IMPACT_KEYS.keys():
        raise ValueError(f"no impact builder for {sorted(unknown)}")
    shifts = inputs.get("shifts", season)
    scored = score_shots(
        inputs.get("pbp", season),
        xg_scored=False,
        xg_model=xg_model,
        players=inputs.get("rosters", season) if xg_model == "v2" else None,  # shooter position and hand
        model_dir=model_dir or (MODEL_DIR if xg_model == "v2" else None),
        league="nhl",
    )
    shared: dict = {"xg_scored": True, "xg_model": xg_model}
    out: dict[str, pl.DataFrame] = {}
    if "nhl_goalie_gsax" in tags:
        out["nhl_goalie_gsax"] = nhl_goalie_gsax(scored, shifts, **shared)
    if tags - {"nhl_goalie_gsax"}:
        shared["_stints"] = build_stints(shifts, scored)
    if tags & RAPM_DERIVED:
        # one 5v5 fit for all three: a rating over every strength would credit power-play ice time
        rapm = nhl_skater_rapm(scored, shifts, strength_states=["5v5"], **shared)
        if "nhl_skater_rapm" in tags:
            out["nhl_skater_rapm"] = rapm
        if "nhl_unit_ratings" in tags:
            players = inputs.get("rosters", season)  # who is a forward, and the names
            units = [
                nhl_unit_ratings(scored, shifts, unit_type=t, players=players, _rapm=rapm, **shared).with_columns(
                    unit_type=pl.lit(t)
                )
                for t in ("forward_line", "defense_pair")
            ]
            out["nhl_unit_ratings"] = pl.concat(units).select("unit_type", pl.exclude("unit_type"))
        if "nhl_skater_war" in tags:
            war = nhl_skater_war(scored, shifts, _rapm=rapm, **shared)
            # tied skaters come back in any order, and a reordered file would upload as a change
            out["nhl_skater_war"] = war.sort(["war", "player_id"], descending=[True, False])
    if "nhl_special_teams_value" in tags:
        out["nhl_special_teams_value"] = nhl_special_teams_value(scored, shifts, **shared)
    return {t: _with_season(df, season) for t, df in sorted(out.items())}


#: Each impact table's row key; a duplicate key means a join fanned out.
IMPACT_KEYS: dict[str, tuple[str, ...]] = {
    "nhl_goalie_gsax": ("player_id",),  # grouped by goalie id and name: two spellings would be two rows
    "nhl_special_teams_value": ("player_id",),
    "nhl_skater_rapm": ("player_id",),
    "nhl_skater_war": ("player_id",),
    "nhl_unit_ratings": ("team", "unit_ids"),
}


def build_edge(season: int, tags: set[str], *, log=print) -> dict[str, pl.DataFrame]:
    """The NHL EDGE season tables, and the skating value of the regular season's skaters.

    ``nhl_edge_season`` raises on a failed request, so a table is whole or is not written. Playoffs that
    have not started give no rows.
    """
    from sportsdataverse.nhl.nhl_edge_season import nhl_edge_season
    from sportsdataverse.nhl.nhl_edge_value import nhl_edge_skating_value

    if unknown := tags - EDGE_KEYS.keys():
        raise ValueError(f"no EDGE builder for {sorted(unknown)}")
    out: dict[str, pl.DataFrame] = {}
    regular = None
    for kind in ("skater", "goalie", "team"):
        if (tag := f"nhl_edge_{kind}_season") in tags:
            frames = [nhl_edge_season(season, kind, game_type=g) for g in (2, 3)]
            log(f"  {season} EDGE {kind}: {frames[0].height} regular season, {frames[1].height} playoffs")
            regular = frames[0] if kind == "skater" else regular
            out[tag] = pl.concat(frames)
    if "nhl_edge_skating_value" in tags:
        if regular is None:
            regular = nhl_edge_season(season, "skater")
        out["nhl_edge_skating_value"] = nhl_edge_skating_value(season=season, detail_frames=regular)
    return {t: _with_season(df, season) for t, df in sorted(out.items())}


#: Each EDGE table's row key.
EDGE_KEYS: dict[str, tuple[str, ...]] = {
    "nhl_edge_skater_season": ("player_id", "game_type"),
    "nhl_edge_goalie_season": ("player_id", "game_type"),
    "nhl_edge_team_season": ("team_id", "game_type"),
    "nhl_edge_skating_value": ("player_id",),
}
ROW_KEYS = IMPACT_KEYS | EDGE_KEYS


#: Tables fit by sdv-py's ridge RAPM; built only from the sdv-py commit uv.lock pins.
RAPM_DERIVED = frozenset({"nhl_skater_rapm", "nhl_unit_ratings", "nhl_skater_war"})


def check_sdv_py_pin(lock: Path = REPO_ROOT / "uv.lock") -> None:
    """Refuse a RAPM build from an sdv-py other than the locked one (an older venv lacks the RAPM fixes)."""
    pin = re.search(r"sportsdataverse-py\?branch=main#([0-9a-f]{40})", lock.read_text(encoding="utf-8"))
    have = _sdv_py_source().rsplit("@", 1)[-1]
    if pin is None or have != pin.group(1):
        raise SystemExit(
            f"RAPM-derived tables need the locked sdv-py {pin and pin.group(1)[:12]}, this env has {have[:12]}; "
            "run `uv sync --frozen`"
        )


#: Row floors for a completed season, 40% of the 2024 build (gsax 98, special teams 923, RAPM 1,008,
#: WAR 1,010; acc0233-nhl-an4 on 2026-12-13; units 2,080, 1,277 forward lines and 803 pairs with 20
#: minutes together at 5v5, 2026-12-24). The short seasons hold too: 1,344 units in the 48 games of
#: 2013 and 1,604 in the 56 of 2021. The skater tables keep every skater with ice time
#: (~900 even in 2013). Pregame tables are per game and keep only the 0-row allowance. A floor
#: raised later also blocks re-uploading an older season that sits under it. EDGE tables hold the
#: playoffs too: 924 + 339 skaters and 98 + 27 goalies in 2024, and always 32 + 16 teams.
MIN_ROWS: dict[str, int] = {
    "nhl_goalie_gsax": 40,
    "nhl_special_teams_value": 370,
    "nhl_skater_rapm": 400,
    "nhl_skater_war": 400,
    "nhl_unit_ratings": 830,
    "nhl_edge_skater_season": 500,
    "nhl_edge_goalie_season": 50,
    "nhl_edge_team_season": 48,
    "nhl_edge_skating_value": 370,
}


def _season_complete(season: int, today: dt.date | None = None) -> bool:
    """An NHL season (end year) is over once its July has come; the floors hold only then."""
    today = today or dt.date.today()
    return (today.year, today.month) >= (season, 7)


def check_frame(df: pl.DataFrame, tag: str, season: int, *, today: dt.date | None = None) -> None:
    """Refuse a table that must not be written: an empty impact or EDGE table, one under its completed-season
    floor, a NaN/inf, a duplicated key."""
    where = f"{tag}_{season}"
    if df.height == 0 and tag in ROW_KEYS:
        raise ValueError(f"{where}: 0 rows (this table is never empty for a played season)")
    if (floor := MIN_ROWS.get(tag)) and df.height < floor and _season_complete(season, today):
        raise ValueError(f"{where}: {df.height} rows, under the completed-season floor {floor}")
    floats = [c for c, t in df.schema.items() if t.is_float()]
    if floats and (bad := df.select(pl.sum_horizontal((~pl.col(floats).is_finite()).sum()))).item():
        raise ValueError(f"{where}: {bad.item()} NaN/inf cells in {floats}")
    key = ROW_KEYS.get(tag)
    if key and df.height and df.select(pl.struct(key).is_duplicated().any()).item():
        raise ValueError(f"{where}: duplicate {key}")


def season_games(schedule: pl.DataFrame) -> pl.DataFrame:
    """Regular-season and playoff games with a date, in the ``nhl_predict_games`` shape."""
    return (
        schedule.filter(pl.col("game_type").is_in(["R", "P"]))
        .select(
            pl.col("game_id").cast(pl.Int64),
            pl.col("game_date").str.strptime(pl.Date, "%Y-%m-%d", strict=False).alias("game_date"),
            pl.col("home_team_abbr").cast(pl.String).alias("home_team"),
            pl.col("away_team_abbr").cast(pl.String).alias("away_team"),
            pl.lit(False).alias("neutral_site"),  # as nhl_team_ratings: the NHL schedule has no neutral flag
        )
        .drop_nulls(["game_id", "game_date", "home_team", "away_team"])
        .unique("game_id")
        .sort("game_date", "game_id")
    )


def build_pregame(season: int, inputs: SeasonInputs, tags: set[str], *, log=print) -> dict[str, pl.DataFrame]:
    """The as-of ratings, game predictions, distributions and props for one season."""
    from sportsdataverse.nhl.nhl_market import nhl_predict_games, nhl_score_distribution, nhl_total_goals_distribution
    from sportsdataverse.nhl.nhl_player_props import nhl_player_props
    from sportsdataverse.nhl.nhl_team_ratings import nhl_team_ratings

    games = season_games(inputs.get("schedule", season))
    ratings, preds, props = [], [], []
    want_props = "nhl_player_props" in tags
    started = time.monotonic()
    with memoized_team_rating_loaders(inputs):
        dates = games["game_date"].unique().sort().to_list()
        for i, d in enumerate(dates):
            snap = nhl_team_ratings(season, as_of_date=d)
            if snap.is_empty():
                continue  # no game before d: nothing to rate from
            ratings.append(
                snap.select(pl.col("season").cast(pl.Int64), pl.lit(d).alias("as_of_date"), pl.exclude("season"))
            )
            day = games.filter(pl.col("game_date") == d)
            p = nhl_predict_games(day.drop("game_date"), snap)
            if p.height:
                preds.append(p.join(day.select("game_id", "game_date"), on="game_id", how="left"))
            if want_props:
                pr = nhl_player_props(
                    season,
                    as_of_date=d + dt.timedelta(days=1),  # the box rows up to d; each row's rate is strictly prior
                    load_skater_boxscores=inputs.many("skater_box"),
                    team_ratings=lambda _seasons, as_of_date=None, _snap=snap: _snap,  # d's snapshot, not d+1's
                )
                pr = pr.filter(pl.col("game_id").is_in(day["game_id"].implode()))
                if pr.height:
                    # the skater box spells the season 20232024; every table here carries the end year
                    end_year = pl.col("season").cast(pl.Int64) % 10_000
                    props.append(pr.with_columns(end_year.alias("season"), pl.lit(d).alias("game_date")))
            if i % 25 == 0:
                log(f"  {season} pregame: {i + 1}/{len(dates)} dates ({time.monotonic() - started:.0f}s)")
    out: dict[str, pl.DataFrame] = {}
    if "nhl_team_ratings" in tags and ratings:
        out["nhl_team_ratings"] = pl.concat(ratings).sort("as_of_date", "team")
    pred = None
    if preds:
        pred = pl.concat(preds, how="diagonal_relaxed")
        pred = pred.select(
            pl.lit(season, dtype=pl.Int64).alias("season"),
            "game_id",
            "game_date",
            pl.col("game_date").alias("as_of_date"),
            pl.exclude("game_id", "game_date"),
        ).sort("game_date", "game_id")
    if pred is not None and "nhl_game_predictions" in tags:
        out["nhl_game_predictions"] = pred
    if pred is not None and "nhl_score_distribution" in tags:
        out["nhl_score_distribution"] = _with_season(nhl_score_distribution(pred), season)
    if pred is not None and "nhl_total_goals_distribution" in tags:
        out["nhl_total_goals_distribution"] = _with_season(nhl_total_goals_distribution(pred), season)
    if want_props and props:
        props_df = pl.concat(props).sort("game_date", "game_id", "player_id", "stat")
        out["nhl_player_props"] = _with_season(props_df, season)  # raises on another season's rows
    return out


# ----------------------------------------------------------------------------- write


def asset_path(out: Path, tag: str, season: int, fmt: str) -> Path:
    return out / tag / fmt / f"{tag}_{season}.{fmt}"


def write_tag_season(
    df: pl.DataFrame, out: Path, tag: str, season: int, *, stamped_at: datetime, xg_model: str | None = None
) -> list[Path]:
    """Write ``{tag}_{season}.{rds,csv,parquet}``; an empty frame writes nothing.

    ``xg_model`` (the ``shot_model_files`` label) goes into the parquet's file metadata, so a later
    ``--no-build --upload`` still knows which shot model the season was built with. An empty frame
    also removes the season's files from an earlier build, so a stale file can never be uploaded as
    this build's result.
    """
    if df.height == 0:
        for fmt in FORMATS:
            asset_path(out, tag, season, fmt).unlink(missing_ok=True)
        return []
    paths = []
    for fmt in FORMATS:
        path = asset_path(out, tag, season, fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        if fmt == "parquet":
            df.write_parquet(path, compression="gzip", metadata={"xg_model": xg_model} if xg_model else None)
        elif fmt == "csv":
            df.write_csv(path)
        else:
            write_rds(
                df, path, cls=RDS_CLASS, attributes={"fastRhockey_timestamp": stamped_at, "fastRhockey_type": tag}
            )
        paths.append(path)
    return paths


def build(
    seasons: list[int],
    tags: set[str],
    out: Path,
    *,
    inputs: SeasonInputs | None = None,
    xg_model: str = "v2",
    model_dir: Path | None = None,
    log=print,
) -> dict:
    """Build *tags* for *seasons* into *out*; returns ``{tag: {season: rows | hold reason}}``."""
    if tags & RAPM_DERIVED:
        check_sdv_py_pin()
    inputs = inputs or SeasonInputs()
    stamped_at = datetime.now(timezone.utc)
    label = None
    if any(BY_TAG[t].family == "impact" for t in tags):
        model_dir, label = shot_model_files(xg_model, model_dir)
    report: dict[str, dict[int, int | str]] = {t: {} for t in sorted(tags)}
    for season in seasons:
        for family in FAMILIES:
            todo = set()
            for t in tags:
                if BY_TAG[t].family != family:
                    continue
                reason = hold_reason(BY_TAG[t], season)
                if reason:
                    report[t][season] = reason
                else:
                    todo.add(t)
            if not todo:
                continue
            log(f"{season} {family}: {', '.join(sorted(todo))}")
            if family == "impact":
                frames = build_impact(season, inputs, todo, xg_model=xg_model, model_dir=model_dir)
            elif family == "edge":
                frames = build_edge(season, todo)
            else:
                frames = build_pregame(season, inputs, todo)
            for t in sorted(todo):
                df = frames.get(t, pl.DataFrame())
                check_frame(df, t, season)
                write_tag_season(
                    df, out, t, season, stamped_at=stamped_at, xg_model=label if family == "impact" else None
                )
                report[t][season] = df.height
                log(f"  {t}_{season}: {df.height} rows")
        inputs.forget(season)
    return report


# ----------------------------------------------------------------------------- upload


def manifest_name(tag: str) -> str:
    return f"{tag}_manifest.json"


def _remote_manifest(tag: str, repo: str) -> dict:
    """The manifest on the release. A failed download raises: read as "none", it would drop the other seasons."""
    raw = publish._gh(["release", "download", tag, "--repo", repo, "--pattern", manifest_name(tag), "--output", "-"])
    return json.loads(raw)


def _sdv_py_source() -> str:
    dist = importlib.metadata.distribution("sportsdataverse")
    vcs = json.loads(dist.read_text("direct_url.json") or "{}").get("vcs_info", {})
    return f"sportsdataverse/sportsdataverse-py@{vcs.get('commit_id') or dist.version}"


def _producer_source() -> str:
    sha = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return f"sportsdataverse/fastRhockey-nhl-data@{sha}"


def plan_upload(out: Path, tag: str, seasons: list[int], remote: dict[str, str]) -> tuple[list[Path], list[int]]:
    """The changed season files to upload (parquet last per season) and the seasons they cover.

    A season whose parquet already matches its release asset, with its rds and csv present, is
    skipped whole: the rds embeds a write time and never matches itself. Held seasons are refused.
    """
    files, changed = [], []
    for season in seasons:
        if hold_reason(BY_TAG[tag], season):
            continue
        paths = [p for f in FORMATS if (p := asset_path(out, tag, season, f)).exists()]
        if not paths:
            continue
        pq = paths[-1] if paths[-1].suffix == ".parquet" else None
        if pq is not None:
            check_frame(pl.read_parquet(pq), tag, season)  # a --no-build upload passes the same gate as a build
        if pq is not None and remote.get(pq.name) == publish._sha256(pq) and all(p.name in remote for p in paths):
            continue
        files += [p for p in paths if p is pq or remote.get(p.name) != publish._sha256(p)]
        changed.append(season)
    return files, changed


def unrecorded(out: Path, tag: str, seasons: list[int], remote: dict[str, str], previous: dict) -> list[int]:
    """Seasons whose parquet is on the release as built here and whose manifest entry is missing or older.

    A run that stopped after its files and before its manifest leaves them, and no file is left to upload.
    """
    entries, found = previous.get("seasons") or {}, []
    for season in seasons:
        pq = asset_path(out, tag, season, "parquet")
        if not pq.exists() or remote.get(pq.name) != publish._sha256(pq):
            continue
        recorded = (entries.get(str(season)) or {}).get("files", {}).get(pq.name)
        if f"sha256:{recorded}" != remote[pq.name]:
            found.append(season)
    return found


def check_one_model(tag: str, entries: dict[str, dict], live: set[str]) -> None:
    """Refuse an impact release whose seasons do not all name one shot model.

    *live* is every asset the release will hold. A season on it with no entry, or an entry with no
    model, could be either model, so it is refused like a second one.
    """
    if BY_TAG[tag].family != "impact":
        return
    on_release = {m.group(1) for n in live if (m := re.fullmatch(rf"{tag}_(\d{{4}})\.parquet", n))}
    unknown = sorted(s for s in on_release | entries.keys() if not entries.get(s, {}).get("xg_model"))
    if unknown:
        raise RuntimeError(f"{tag}: no shot model is recorded for {unknown}; rebuild and upload those seasons too")
    if len(models := {e["xg_model"] for e in entries.values()}) > 1:
        raise RuntimeError(
            f"{tag}: seasons would mix shot models {sorted(models)}, whose ratings are on different scales; "
            "build and upload every published season with one model"
        )


def write_manifest(
    out: Path,
    tag: str,
    seasons: list[int],
    previous: dict,
    *,
    source: str,
    producer: str,
    remote: dict[str, str] | None = None,
    recorded: list[int] | None = None,
) -> Path:
    """Merge *seasons*' files into the *previous* manifest and write it into ``out/tag``.

    The *recorded* seasons are on the release already, so their digests are the release's own
    (*remote*): an rds embeds its write time and differs from build to build.
    """
    entries = {str(k): v for k, v in (previous.get("seasons") or {}).items()}
    remote, recorded = remote or {}, recorded or []
    for season in sorted({*seasons, *recorded}):
        pq = asset_path(out, tag, season, "parquet")
        entries[str(season)] = {
            "rows": pl.scan_parquet(pq).select(pl.len()).collect().item(),
            "built_at": datetime.fromtimestamp(pq.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "source": source,  # per season: a later partial upload must not relabel older seasons
            **({"xg_model": m} if (m := pl.read_parquet_metadata(pq).get("xg_model")) else {}),
            "files": {
                p.name: (remote[p.name] if season in recorded else publish._sha256(p)).removeprefix("sha256:")
                for f in FORMATS
                if (p := asset_path(out, tag, season, f)).exists() and (season not in recorded or p.name in remote)
            },
        }
    check_one_model(tag, entries, {*remote, *(asset_path(out, tag, s, "parquet").name for s in seasons)})
    a = BY_TAG[tag]
    manifest = {
        "tag": tag,
        "function": f"sportsdataverse.nhl.{a.function}",
        "grain": a.grain,
        "version": source.rsplit("@", 1)[-1][:12],
        "source": source,
        "producer": producer,
        "seasons": dict(sorted(entries.items())),
    }
    path = out / tag / manifest_name(tag)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def check_same_package(out: Path, tags: set[str]) -> None:
    """Refuse a ``--no-build`` upload of files built with another sportsdataverse-py than the installed one.

    The manifest names the installed commit as the files' source, so it would be wrong for them. A
    build without a manifest (one made with ``--upload``) says nothing and passes.
    """
    here = _sdv_py_source()
    for tag in sorted(tags):
        path = out / tag / manifest_name(tag)
        built = json.loads(path.read_text(encoding="utf-8")).get("source") if path.exists() else here
        if built != here:
            raise RuntimeError(f"{tag}: built with {built}, the upload runs with {here}; use the same uv.lock")


def upload_tag(
    out: Path, tag: str, seasons: list[int], *, repo: str = publish._REPO, dry_run: bool = False
) -> list[str]:
    """Upload *tag*'s changed season files, then its manifest LAST, stamp the sidecars, check digests."""
    remote = publish._release_digests(tag, repo)
    files, changed = plan_upload(out, tag, seasons, remote or {})
    # a release can hold files and no manifest, or an old one: a run that stopped before its last upload
    previous = _remote_manifest(tag, repo) if manifest_name(tag) in (remote or {}) else {}
    recorded = [s for s in unrecorded(out, tag, seasons, remote or {}, previous) if s not in changed]
    if not files and not recorded:
        print(f"{tag}: nothing changed")
        return []
    manifest = write_manifest(
        out,
        tag,
        changed,
        previous,
        source=_sdv_py_source(),
        producer=_producer_source(),
        remote=remote,
        recorded=recorded,
    )
    todo = [*files, manifest]
    if dry_run:
        state = "new release" if remote is None else "existing release"
        for p in todo:
            print(f"[dry-run] {p.name} -> {repo}@{tag} ({state})")
        return [p.name for p in todo]
    if remote is None:
        a = BY_TAG[tag]
        notes = (
            f"{tag}: sportsdataverse-py `{a.function}()`, one row per {a.grain}. "
            "Built by fastRhockey-nhl-data analytics_publish; see the manifest for the sdv-py commit."
        )
        publish._gh(["release", "create", tag, "--repo", repo, "--title", tag, "--notes", notes])
    for p in todo:
        publish.publish_file(p, tag, repo=repo)
    upload_release_sidecars(tag, runner=publish._gh, pkg_function=PKG_FUNCTION.get(tag, PRODUCER), repo=repo)
    live = publish._release_digests(tag, repo) or {}
    bad = {p.name: live.get(p.name) for p in todo if live.get(p.name) != publish._sha256(p)}
    if bad:
        raise RuntimeError(f"{tag}: release digests do not match what was uploaded: {bad}")
    print(f"{tag}: uploaded {len(todo)} assets (seasons {sorted({*changed, *recorded})}); digests verified")
    return [p.name for p in todo]


# ----------------------------------------------------------------------------- cli


def parse_seasons(spec: str) -> list[int]:
    """``2024``, ``2010-2024`` or ``2022,2024``."""
    out: list[int] = []
    for part in spec.split(","):
        lo, _, hi = part.strip().partition("-")
        out += range(int(lo), int(hi or lo) + 1)
    return sorted(set(out))


def select_tags(only: str) -> set[str]:
    """``all`` (every family but EDGE), a family, or a comma list of tags; blocked analytics are never selected."""
    tags: set[str] = set()
    for item in only.split(","):
        item = item.strip()
        if item == "all":
            tags |= {a.tag for a in ANALYTICS if a.family in ALL_FAMILIES}
        elif item in FAMILIES:
            tags |= {a.tag for a in ANALYTICS if a.family == item}
        elif item in BY_TAG:
            tags.add(item)
        else:
            raise SystemExit(f"--only: {item!r} is not all, a family {FAMILIES} or a tag")
    for t in sorted(t for t in tags if BY_TAG[t].blocked):
        print(f"skip {t}: {BY_TAG[t].blocked}")
    return {t for t in tags if not BY_TAG[t].blocked}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nhl_data_build.analytics_publish")
    ap.add_argument("--seasons", help="end years: 2024, 2010-2024 or 2022,2024")
    ap.add_argument("--only", default="all", help="all (impact and pregame), impact, pregame, edge, or tags")
    ap.add_argument("--xg-model", choices=XG_MODELS, default="v2", help="the shot model behind the impact tables")
    ap.add_argument("--model-dir", type=Path, help="that model's files (default: v1 the release, v2 models/)")
    ap.add_argument("--out", default=str(REPO_ROOT / "dist" / "analytics"))
    ap.add_argument("--no-build", action="store_true", help="upload what is already in --out")
    ap.add_argument("--upload", action="store_true", help="upload changed assets, manifest last; verify digests")
    ap.add_argument("--dry-run", action="store_true", help="with --upload: list what would upload, upload nothing")
    ap.add_argument("--repo", default=publish._REPO)
    ap.add_argument("--list", action="store_true", help="print the analytics and their status, then exit")
    args = ap.parse_args(argv)
    if args.list:
        for a in ANALYTICS:
            print(f"{a.tag:32} {a.family:10} {a.grain:32} {a.blocked or 'buildable'}")
        return 0
    if not args.seasons:
        ap.error("--seasons is required")
    seasons, tags, out = parse_seasons(args.seasons), select_tags(args.only), Path(args.out)
    if not args.no_build:
        report = build(seasons, tags, out, xg_model=args.xg_model, model_dir=args.model_dir)
        print(json.dumps(report, indent=2, sort_keys=True))
        if not args.upload:  # a local manifest for the build (an upload rewrites it, merged with the release's)
            for tag, by_season in report.items():
                if built := [s for s, rows in by_season.items() if isinstance(rows, int) and rows > 0]:
                    write_manifest(out, tag, built, {}, source=_sdv_py_source(), producer=_producer_source())
    if args.upload:
        if args.no_build:
            check_same_package(out, tags)
        for tag in sorted(tags):
            upload_tag(out, tag, seasons, repo=args.repo, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
