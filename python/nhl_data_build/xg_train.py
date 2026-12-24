"""Port of ``build_xg_model.R`` — train the fastRhockey xG models (5v5 + ST + PS constant).

Canonical R source: ``fastRhockey-nhl-data/R/build_xg_model.R``. The feature recipe
(secondary_type normalization, lag features, zones, era dummies, tactical flags, one-hot
shot_type + last_event_type) is the SAME recipe the inference path uses
(``nhl_raw.xg.prepare_xg_data``); this module keeps the ``goal`` target + all one-hot
columns and adds the XGBoost training loop (grouped 80/20 split + 5-fold grouped CV +
min_child_weight grid + final fit), then saves ``xg_model_5v5.json`` / ``xg_model_st.json``
/ ``xg_model_meta.json`` (feature lists + per-retrain holdout metrics, incl. the per-season
calibration table the ST drift gate reads) / ``xg_model_split.json`` (the training-time
train/test ``game_id`` partition, so the exact holdout stays reproducible as the corpus grows).

The "5v5" model is trained on ALL non-shootout, non-penalty-shot unblocked shots (no
strength filter, per the R script); the "st" model is trained only on the special-teams
strength states and adds ``total_skaters_on`` / ``event_team_advantage`` features.
"""

from __future__ import annotations

import argparse
import glob
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

_FENWICK = ["SHOT", "MISSED_SHOT", "GOAL"]
_VALID_LAST = [
    "FACEOFF",
    "GIVEAWAY",
    "TAKEAWAY",
    "BLOCKED_SHOT",
    "HIT",
    "MISSED_SHOT",
    "SHOT",
    "STOP",
    "PENALTY",
    "GOAL",
]
_ST_STRENGTHS = ["5v4", "5v3", "6v5", "6v4", "4v4", "4v3", "3v3", "4v5", "3v5", "5v6", "4v6", "3v4"]
_SEED = 37
_META_FILE = "xg_model_meta.json"
_SPLIT_FILE = "xg_model_split.json"

_SHOT_TYPE_NORM = {
    "wrist": "Wrist Shot",
    "wrist shot": "Wrist Shot",
    "snap": "Snap Shot",
    "snap shot": "Snap Shot",
    "slap": "Slap Shot",
    "slap shot": "Slap Shot",
    "backhand": "Backhand",
    "deflected": "Deflected",
    "tip-in": "Tip-In",
    "wrap-around": "Wrap-around",
    "bat": "Batted",
    "batted": "Batted",
    "poke": "Poke",
    "between-legs": "Between Legs",
    "between legs": "Between Legs",
    "cradle": "Cradle",
    "penalty shot": "Penalty Shot",
}
_SHOT_TYPE_COL = {
    "Wrist Shot": "wrist_shot",
    "Snap Shot": "snap_shot",
    "Slap Shot": "slap_shot",
    "Backhand": "backhand",
    "Wrap-around": "wrap_around",
    "Tip-In": "tip_in",
    "Deflected": "deflected",
    "Poke": "poke",
    "Batted": "batted",
    "Between Legs": "between_legs",
    "Cradle": "cradle",
}
_LAST_EVENT_COL = {
    "FACEOFF": "last_faceoff",
    "GIVEAWAY": "last_giveaway",
    "TAKEAWAY": "last_takeaway",
    "BLOCKED_SHOT": "last_blocked_shot",
    "HIT": "last_hit",
    "MISSED_SHOT": "last_missed_shot",
    "SHOT": "last_shot",
    "STOP": "last_stop",
    "PENALTY": "last_penalty",
    "GOAL": "last_goal",
}

# Every pbp column prepare_training_frame / penalty_shot_xg read (either spelling of the
# team columns, see _harmonize). The full pbp is 94 columns x ~19M rows across seasons;
# reading all of it killed both CI retrain jobs on 2026-11-12 (run 43147042866: no
# output, exit 143 / cancelled), so the stages read only these.
TRAINING_COLUMNS: tuple[str, ...] = (
    "game_id", "season", "period", "period_type", "event_type", "secondary_type", "strength_state",
    "game_seconds", "x", "y", "x_fixed", "shot_distance", "shot_angle", "empty_net",
    "home_skaters", "away_skaters", "event_team", "event_team_abbr", "home_team", "home_abbr",
    "away_team", "away_abbr",
)  # fmt: skip


def load_pbp(pattern: str) -> pl.DataFrame:
    """Concatenate the pbp parquets matching ``pattern``, reading only ``TRAINING_COLUMNS``."""
    import pyarrow.parquet as pq

    files = sorted(glob.glob(pattern))
    if not files:
        raise SystemExit(f"no pbp parquet matched {pattern!r}")
    frames = []
    for f in files:
        present = set(pq.read_schema(f).names)
        frames.append(pl.read_parquet(f, columns=[c for c in TRAINING_COLUMNS if c in present]))
    return pl.concat(frames, how="diagonal_relaxed")


def _harmonize(pbp: pl.DataFrame) -> pl.DataFrame:
    """Standardize to event_team / home_team / away_team (R column harmonisation)."""
    ren = {}
    if "event_team" not in pbp.columns and "event_team_abbr" in pbp.columns:
        ren["event_team_abbr"] = "event_team"
    if "home_team" not in pbp.columns and "home_abbr" in pbp.columns:
        ren["home_abbr"] = "home_team"
    if "away_team" not in pbp.columns and "away_abbr" in pbp.columns:
        ren["away_abbr"] = "away_team"
    return pbp.rename(ren) if ren else pbp


def _norm_secondary() -> pl.Expr:
    e = pl.col("secondary_type")
    expr = pl.when(e.is_null()).then(None)
    for raw, canon in _SHOT_TYPE_NORM.items():
        expr = expr.when(e.str.to_lowercase() == raw).then(pl.lit(canon))
    return expr.otherwise(e)


def _event_zone() -> pl.Expr:
    x, xf, eta = pl.col("x"), pl.col("x_fixed"), pl.col("event_team")
    home, away = pl.col("home_team"), pl.col("away_team")
    return (
        pl.when((x >= -25) & (x <= 25))
        .then(pl.lit("NZ"))
        .when(((xf < -25) & (eta == home)) | ((xf > 25) & (eta == away)))
        .then(pl.lit("DZ"))
        .when(((xf > 25) & (eta == home)) | ((xf < -25) & (eta == away)))
        .then(pl.lit("OZ"))
        .otherwise(None)
    )


def prepare_training_frame(pbp: pl.DataFrame, *, variant: str) -> pl.DataFrame:
    """Build the model matrix (features + ``goal`` target) for one variant.

    variant ``"5v5"`` = non-shootout/non-PS unblocked shots at ``strength_state == "5v5"``;
    ``"st"`` = special-teams strengths only (+ total_skaters_on / event_team_advantage).

    The 5v5 booster was once fit on every strength (the R recipe's population) while every
    scorer -- fastRhockey, fastRhockey-nhl-raw, sportsdataverse-py -- applies it to 5v5 shots
    only. With no skater-count feature it learned a blended conversion rate and over-predicted
    the 5v5 shots it scores (2010-11 published goals/xG 0.934 vs 1.003 on its own frame).

    Rows are filtered and lagged exactly as the scorers do it: line changes are not events, a lag
    never crosses a period, and the strength filter comes AFTER the lags, so the event before a
    shot is the real previous event and not the previous one at the same strength. Until the
    2026-12-23 rebuild the published files had no ``game_id`` on CHANGE rows, which kept them out
    of the per-game lag by accident; with it filled, a lag that keeps them reads "CHANGE" as the
    last event and silently drops 40% of 5v5 and 27% of special-teams shots (2025-26).
    """
    if variant not in ("5v5", "st"):
        raise ValueError(f"variant must be '5v5' or 'st', got {variant!r}")
    df = _harmonize(pbp).with_columns(secondary_type=_norm_secondary())
    df = df.filter(
        (pl.col("period_type") != "SHOOTOUT")
        & ((pl.col("secondary_type") != "Penalty Shot") | pl.col("secondary_type").is_null())
        & (pl.col("event_type") != "CHANGE")
    )

    grp = ["game_id", "period"]
    df = (
        df.with_columns(event_zone=_event_zone())
        .with_columns(
            last_event_type=pl.col("event_type").shift(1).over(grp),
            time_since_last=pl.col("game_seconds") - pl.col("game_seconds").shift(1).over(grp),
            last_x=pl.col("x").shift(1).over(grp),
            last_y=pl.col("y").shift(1).over(grp),
            last_event_zone=pl.col("event_zone").shift(1).over(grp),
        )
        .with_columns(
            distance_from_last=((pl.col("y") - pl.col("last_y")) ** 2 + (pl.col("x") - pl.col("last_x")) ** 2)
            .sqrt()
            .round(1),
        )
    )
    df = df.filter(pl.col("event_type").is_in(_FENWICK) & pl.col("last_event_type").is_in(_VALID_LAST))
    # Train each booster on the population the scorers route to it.
    if variant == "st":
        df = df.filter(pl.col("strength_state").is_in(_ST_STRENGTHS))
    else:
        df = df.filter(pl.col("strength_state") == "5v5")
    # No early return on empty: the expressions below run on a 0-row frame so the output keeps
    # the full feature schema callers/tests expect.

    season = pl.col("season").cast(pl.Utf8)
    eta, home = pl.col("event_team"), pl.col("home_team")
    ets = pl.when(eta == home).then(pl.col("home_skaters")).otherwise(pl.col("away_skaters"))
    ots = pl.when(eta == home).then(pl.col("away_skaters")).otherwise(pl.col("home_skaters"))
    lz, lt, tsl = pl.col("last_event_zone"), pl.col("last_event_type"), pl.col("time_since_last")
    df = df.with_columns(
        era_2011_2013=season.is_in(["20102011", "20112012", "20122013"]).cast(pl.Int64),
        era_2014_2018=season.is_in(["20132014", "20142015", "20152016", "20162017", "20172018"]).cast(pl.Int64),
        era_2019_2021=season.is_in(["20182019", "20192020", "20202021"]).cast(pl.Int64),
        era_2022_2024=season.is_in(["20212022", "20222023", "20232024"]).cast(pl.Int64),
        era_2025_on=(season.cast(pl.Float64) > 20232024).cast(pl.Int64),
        total_skaters_on=ets + ots,
        event_team_advantage=ets - ots,
        rebound=(lt.is_in(_FENWICK) & (tsl <= 2)).cast(pl.Int64),
        rush=(lz.is_in(["NZ", "DZ"]) & (tsl <= 4)).cast(pl.Int64),
        cross_ice_event=(
            (lz == "OZ")
            & (((pl.col("last_y") > 3) & (pl.col("y") < -3)) | ((pl.col("last_y") < -3) & (pl.col("y") > 3)))
            & (tsl <= 2)
        ).cast(pl.Int64),
        empty_net=pl.col("empty_net").cast(pl.Boolean).fill_null(False).cast(pl.Int64),
        goal=(pl.col("event_type") == "GOAL").cast(pl.Int64),
    )
    # null secondary_type/last_event -> 0 (not null), so the drop_nulls() below keeps these
    # shots with all-zero one-hots (R's pivot_wider(values_fill=0)) instead of discarding them.
    onehots = {
        col: (pl.col("secondary_type") == canon).cast(pl.Int64).fill_null(0) for canon, col in _SHOT_TYPE_COL.items()
    }
    onehots |= {
        col: (pl.col("last_event_type") == raw).cast(pl.Int64).fill_null(0) for raw, col in _LAST_EVENT_COL.items()
    }

    base = [
        "shot_distance",
        "shot_angle",
        "rebound",
        "rush",
        "time_since_last",
        "distance_from_last",
        "cross_ice_event",
        "empty_net",
        "last_x",
        "last_y",
        "era_2011_2013",
        "era_2014_2018",
        "era_2019_2021",
        "era_2022_2024",
        "era_2025_on",
    ]
    if variant == "st":
        base += ["total_skaters_on", "event_team_advantage"]
    keep = ["game_id", *base, *_SHOT_TYPE_COL.values(), *_LAST_EVENT_COL.values(), "goal"]
    return df.with_columns(**onehots).select(keep).drop_nulls()


def penalty_shot_xg(pbp: pl.DataFrame) -> float:
    """xG constant for penalty shots/shootouts = historical conversion rate."""
    df = _harmonize(pbp).with_columns(secondary_type=_norm_secondary())
    pens = df.filter(
        ((pl.col("period_type") == "SHOOTOUT") | (pl.col("secondary_type") == "Penalty Shot"))
        & pl.col("event_type").is_in(_FENWICK)
    )
    return float((pens["event_type"] == "GOAL").mean()) if pens.height else 0.326


def _grouped_split(df: pl.DataFrame, rng: np.random.Generator, frac: float = 0.8) -> tuple[pl.DataFrame, pl.DataFrame]:
    gids = df["game_id"].unique().to_list()
    train_ids = set(rng.choice(gids, size=int(frac * len(gids)), replace=False).tolist())
    in_train = pl.col("game_id").is_in(list(train_ids))
    return df.filter(in_train), df.filter(~in_train)


def _rank_auc(pred: np.ndarray, actual: np.ndarray) -> float:
    """Rank-based AUC (build_xg_model.R's .calc_auc, with a tie counted as half)."""
    actual = np.asarray(actual)
    n1, n0 = float((actual == 1).sum()), float((actual == 0).sum())
    if n1 == 0 or n0 == 0:
        return float("nan")
    _, value, count = np.unique(pred, return_inverse=True, return_counts=True)
    ranks = (np.cumsum(count) - (count - 1) / 2)[value]
    return float((ranks[actual == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def _logloss(y: np.ndarray, p: np.ndarray) -> float:
    p = np.clip(p, 1e-15, 1 - 1e-15)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def season_of_game(game_id: pl.Expr | None = None) -> pl.Expr:
    """NHL ``game_id`` = SSSSTTNNNN -> season START year (SSSS).

    Verified on the committed corpus: equals ``season // 10000`` for every game, so the
    model frame (which carries ``game_id`` but not ``season``) can be bucketed by season
    without threading a non-feature column through the feature matrix.
    """
    return (pl.col("game_id") if game_id is None else game_id).cast(pl.Int64) // 1_000_000


def per_season_calibration(game_ids: np.ndarray, y: np.ndarray, p: np.ndarray) -> list[dict]:
    """Goals-vs-xG calibration of one scored frame, one row per season.

    ``z = (goals - sum xG) / sqrt(sum xG (1 - xG))`` is the binomial calibration z-score: a
    season the model prices correctly has ``|z|`` ~ N(0, 1) regardless of its shot count, which
    is what makes ``max |z|`` usable as a drift gate across seasons of unequal size. ``ratio``
    (goals / xG) is the human-readable companion; ``auc`` is the per-season rank AUC.
    """
    df = pl.DataFrame(
        {
            "game_id": np.asarray(game_ids, dtype=np.int64),
            "goal": np.asarray(y, dtype=float),
            "xg": np.asarray(p, dtype=float),
        }
    ).with_columns(season=season_of_game())
    tab = (
        df.group_by("season")
        .agg(
            n=pl.len(),
            goals=pl.col("goal").sum(),
            xg_sum=pl.col("xg").sum(),
            var=(pl.col("xg") * (1 - pl.col("xg"))).sum(),
        )
        .sort("season")
    )
    rows = []
    for r in tab.iter_rows(named=True):
        sub = df.filter(pl.col("season") == r["season"])
        z = (r["goals"] - r["xg_sum"]) / np.sqrt(r["var"]) if r["var"] > 0 else float("nan")
        rows.append(
            {
                "season": int(r["season"]),
                "n": int(r["n"]),
                "goals": int(r["goals"]),
                "xg_sum": round(float(r["xg_sum"]), 2),
                "goal_rate": round(float(r["goals"]) / r["n"], 4),
                "mean_xg": round(float(r["xg_sum"]) / r["n"], 4),
                "ratio": round(float(r["goals"]) / r["xg_sum"], 4) if r["xg_sum"] > 0 else None,
                "se_ratio": round(float(np.sqrt(r["var"])) / r["xg_sum"], 4) if r["xg_sum"] > 0 else None,
                # NOT rounded: max_abs_season_z gates on this, and a true |z| of 3.0004
                # rounded to 3.0 would slip under a <= 3.0 ceiling. Rounding is presentation
                # (docs/models/nhl_xg.qmd formats the column), never storage.
                "z": float(z),
                "auc": round(_rank_auc(sub["xg"].to_numpy(), sub["goal"].to_numpy()), 4),
            }
        )
    return rows


def max_abs_season_z(rows: list[dict]) -> float | None:
    """The drift statistic a stage gates on: the worst per-season |z| (None if no season has one).

    Full precision on purpose -- this value is compared against the drift ceiling, and a
    rounded 3.0004 -> 3.0 would pass a ``<= 3.0`` gate it should fail. Round at render time.
    """
    zs = [abs(r["z"]) for r in rows if r.get("z") is not None and r["z"] == r["z"]]
    return max(zs) if zs else None


def _json_safe(obj: object) -> object:
    """Recursively replace NaN/inf floats with None so the meta is standards-compliant JSON."""
    if isinstance(obj, float):
        return obj if (obj == obj and obj not in (float("inf"), float("-inf"))) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def _train_variant(pbp: pl.DataFrame, variant: str, rng: np.random.Generator, *, quick: bool) -> tuple:
    import xgboost as xgb

    frame = prepare_training_frame(pbp, variant=variant)
    train, test = _grouped_split(frame, rng)
    feats = [c for c in train.columns if c not in ("game_id", "goal")]
    gids = train["game_id"].unique().to_list()
    folds = {g: i % 5 for i, g in enumerate(rng.permutation(gids))}
    fold_vec = np.array([folds[g] for g in train["game_id"].to_list()])

    Xtr, ytr = train.select(feats).to_numpy().astype(float), train["goal"].to_numpy()
    dtrain = xgb.DMatrix(Xtr, label=ytr, feature_names=feats)
    base = {
        "objective": "binary:logistic",
        "eval_metric": ["logloss", "auc"],
        "max_depth": 4,
        "eta": 0.06,
        "gamma": 1,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
    }
    grid = [1] if quick else list(range(1, 11))
    nrounds = 60 if quick else 1500

    best = min(
        (
            (
                xgb.cv(
                    {**base, "min_child_weight": m},
                    dtrain,
                    num_boost_round=nrounds,
                    folds=[(np.where(fold_vec != k)[0], np.where(fold_vec == k)[0]) for k in range(5)],
                    early_stopping_rounds=30,
                    verbose_eval=False,
                ),
                m,
            )
            for m in grid
        ),
        key=lambda cm: cm[0]["test-logloss-mean"].min(),
    )
    cv_log, mcw = best[0], best[1]
    rounds = int(cv_log["test-logloss-mean"].idxmin()) + 1
    booster = xgb.train({**base, "min_child_weight": mcw}, dtrain, num_boost_round=rounds)

    # ----- holdout evaluation + feature importance (the reporting) -----
    Xte, yte = test.select(feats).to_numpy().astype(float), test["goal"].to_numpy()
    preds = booster.predict(xgb.DMatrix(Xte, feature_names=feats))
    gain = booster.get_score(importance_type="gain")
    top_imp = sorted(gain.items(), key=lambda kv: kv[1], reverse=True)[:15]
    base_rate = float(train["goal"].mean())
    calibration = per_season_calibration(test["game_id"].to_numpy(), yte, preds)
    info = {
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "min_child_weight": mcw,
        "nrounds": rounds,
        "n_train": train.height,
        "n_test": test.height,
        "n_games_train": train["game_id"].n_unique(),
        "n_games_test": test["game_id"].n_unique(),
        "goal_rate": round(float(frame["goal"].mean()), 4),
        "cv_logloss": round(float(cv_log["test-logloss-mean"].min()), 4),
        "cv_auc": round(float(cv_log["test-auc-mean"].iloc[rounds - 1]), 4) if "test-auc-mean" in cv_log else None,
        "test_logloss": round(_logloss(yte, preds), 4),
        "baseline_logloss": round(_logloss(yte, np.full(len(yte), base_rate)), 4),
        "test_auc": round(_rank_auc(preds, yte), 4),
        "per_season_calibration": calibration,
        "max_abs_season_z": max_abs_season_z(calibration),
        "importance": [{"feature": f, "gain": round(g, 2)} for f, g in top_imp],
    }
    # The exact partition, persisted: today's corpus filtered to test_game_ids IS the
    # training-time holdout, however many games land later (those are out-of-time).
    split = {
        "train_game_ids": sorted(int(g) for g in train["game_id"].unique().to_list()),
        "test_game_ids": sorted(int(g) for g in test["game_id"].unique().to_list()),
    }
    return booster, feats, info, split


def train_xg_models(
    pbp: pl.DataFrame,
    out_dir: str | Path,
    *,
    quick: bool = False,
    report: bool = True,
    figures: bool = False,
    variants: tuple[str, ...] = ("5v5", "st"),
) -> dict:
    """Train + save the 5v5 / ST boosters (JSON) + the two sidecars + a training report.

    Sidecars: ``xg_model_meta.json`` (feature lists, per-retrain CV + exact-holdout metrics,
    per-season calibration, PS constant) and ``xg_model_split.json`` (the train/test
    ``game_id`` partition per variant). With ``report`` (default), writes
    ``xg_model_report.md`` (per-model CV/test logloss + AUC, PS constant, era groupings, top
    feature importance). With ``figures``, also writes feature-importance PNGs (best-effort;
    needs matplotlib).
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(_SEED)
    ps = penalty_shot_xg(pbp)

    # Single-variant runs merge into the existing sidecars (numbered per-model
    # stages retrain one booster without clobbering the sibling's entries).
    meta_path, split_path = out / _META_FILE, out / _SPLIT_FILE
    meta: dict = {}
    split_doc: dict = {}
    if set(variants) != {"5v5", "st"}:
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if split_path.is_file():
            split_doc = json.loads(split_path.read_text(encoding="utf-8"))
    meta["xg_model_ps"] = round(ps, 7)
    meta["seed"] = _SEED
    meta["xgboost_version"] = _xgboost_version()
    meta["split_file"] = _SPLIT_FILE
    if "season" in pbp.columns:
        meta["corpus_seasons"] = sorted(str(s) for s in pbp["season"].unique().to_list())
    split_doc["seed"] = _SEED
    for variant in variants:
        booster, feats, info, split = _train_variant(pbp, variant, rng, quick=quick)
        booster.save_model(str(out / f"xg_model_{variant}.json"))
        meta[f"xg_feature_names_{variant}"] = feats
        meta[f"info_{variant}"] = info
        split_doc[variant] = split
    # NaN/inf (e.g. a holdout AUC with no goals) -> null so the meta stays valid JSON.
    meta_path.write_text(json.dumps(_json_safe(meta), indent=2), encoding="utf-8")
    split_path.write_text(_dump_split(split_doc), encoding="utf-8")

    if report:
        from nhl_data_build.xg_report import write_xg_report

        write_xg_report(meta, out)
    if figures:
        from nhl_data_build.xg_report import write_importance_figures

        write_importance_figures(meta, out / "figures")
    return meta


def _xgboost_version() -> str | None:
    try:
        import xgboost
    except ImportError:  # the trainer needs it; a monkeypatched test run may not
        return None
    return str(xgboost.__version__)


def _dump_split(doc: dict) -> str:
    """Valid JSON, one id list per line (a retrain rewrites whole lists, so per-id lines buy nothing)."""
    parts = []
    for key, val in doc.items():
        if isinstance(val, dict):
            inner = ",\n".join(f'    "{k}": {json.dumps(v, separators=(",", ":"))}' for k, v in val.items())
            parts.append(f'  "{key}": {{\n{inner}\n  }}')
        else:
            parts.append(f'  "{key}": {json.dumps(val)}')
    return "{\n" + ",\n".join(parts) + "\n}\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m nhl_data_build.xg_train",
        description="Train the fastRhockey xG models (5v5 / ST / PS) from pbp parquet(s).",
    )
    ap.add_argument("--pbp", required=True, help="pbp parquet path or glob (e.g. 'nhl/pbp/parquet/*.parquet')")
    ap.add_argument("--out", default="models", help="output dir for the .json models + meta + report")
    ap.add_argument("--quick", action="store_true", help="reduced grid/rounds (smoke run)")
    ap.add_argument("--figures", action="store_true", help="also write feature-importance PNGs (needs matplotlib)")
    ap.add_argument(
        "--variant", choices=["5v5", "st", "both"], default="both", help="train one booster (meta merges) or both"
    )
    args = ap.parse_args(argv)

    pbp = load_pbp(args.pbp)
    variants = ("5v5", "st") if args.variant == "both" else (args.variant,)
    meta = train_xg_models(pbp, args.out, quick=args.quick, figures=args.figures, variants=variants)
    feats_bits = ", ".join(f"{v} {len(meta[f'xg_feature_names_{v}'])} feats" for v in variants)
    print(
        f"trained xG models -> {args.out} ({feats_bits}); sidecars: {_META_FILE}, {_SPLIT_FILE}; "
        f"report: {args.out}/xg_model_report.md"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
