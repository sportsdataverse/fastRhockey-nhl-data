"""Train the second-generation shot model: expected goals, shot outcomes and shots on goal.

Six boosters: three models (``goal``, ``outcome``, ``on_goal``) for each of two eras. The league's feed
changed in 2023-24 how it times whistles, goals and rebounds, so seasons from then on have their own model.
Both read the season, because goals per shot move from one to the next. Every strength is in one model.

The inputs come from ``sportsdataverse.nhl.nhl_shot_quality.nhl_shot_features`` and the outcome labels from
``nhl_shot_value``: the code the scorer runs, so there is nothing here to drift from it.

Gates: the pooled out-of-fold AUC floors and the special-teams per-season drift ceiling are the first-generation
stages' own, on the same two populations (5v5 and special teams). The new one is that out-of-fold log loss must beat
the committed first-generation boosters by more than two standard errors. It is read only on games those boosters
did not train on (their held-out fifth and everything played since, ``xg_model_split.json``): on the other
four fifths they have seen the answers.

The files are ``xg_v2_<model>_<era>.json`` and the manifest ``xg_v2_meta.json``. The first-generation files are
never touched: installed packages read them by name.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from nhl_data_build.xg_train import _json_safe, _logloss, _rank_auc, max_abs_season_z, per_season_calibration

# sportsdataverse holds xgboost to one thread when it is imported (right for a server, 3x slower here).
# The fit is identical on any number of threads.
os.environ.setdefault("SDV_XGB_THREADS", str(os.cpu_count()))

META_FILE = "xg_v2_meta.json"
ERAS = ("early", "recent")
PARTS = ("goal", "outcome", "on_goal")
BOOSTERS = tuple(f"xg_v2_{part}_{era}.json" for part in PARTS for era in ERAS)
_SEED = 37
_FOLDS = 5
# Tested on seasons left out of training: models/REGISTRY.md, 2026-12-24.
_PARAMS = {
    "max_depth": 4,
    "gamma": 1,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "min_child_weight": 6,
    "tree_method": "hist",
    "seed": _SEED,
}
_ETA = {"goal": 0.06, "outcome": 0.12, "on_goal": 0.12}
_OBJECTIVE = {
    "goal": {"objective": "binary:logistic", "eval_metric": "logloss"},
    "outcome": {"objective": "multi:softprob", "eval_metric": "mlogloss", "num_class": 5},
    "on_goal": {"objective": "binary:logistic", "eval_metric": "logloss"},
}
_HAND = ["shooter_is_defence", "shooter_shoots_right", "y_off_wing"]
# Share of training rows whose shooter is hidden, so the model has a learned answer for an unlisted player.
_HIDE_SHOOTER = 0.10


def training_frame(pbp: pl.DataFrame, players: pl.DataFrame, model_dir: str | Path) -> pl.DataFrame:
    """One season's rows: features, the three labels, and the first-generation xG of the same shot."""
    from sportsdataverse.nhl.nhl_shot_quality import nhl_shot_features
    from sportsdataverse.nhl.nhl_shot_value import nhl_shot_value
    from sportsdataverse.nhl.nhl_xg import nhl_xg

    first = nhl_xg(pbp, model_dir=model_dir)
    labels = nhl_shot_value(first, xg_scored=True).filter("is_unblocked")
    return nhl_shot_features(pbp, players).join(
        labels.select("game_id", "event_id", "strength_state", "outcome", "is_goal", "is_on_goal", first_xg="xg"),
        on=["game_id", "event_id"],
        how="inner",
        validate="1:1",
    )


def _labels(frame: pl.DataFrame, part: str) -> np.ndarray:
    from sportsdataverse.nhl.nhl_shot_quality import SHOT_OUTCOMES

    if part == "outcome":
        return frame["outcome"].replace_strict({o: i for i, o in enumerate(SHOT_OUTCOMES)}).to_numpy()
    return frame["is_goal" if part == "goal" else "is_on_goal"].cast(pl.Int8).to_numpy()


def _game_folds(game_ids: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """A fold for each row, the same for all the rows of a game."""
    games, row = np.unique(game_ids, return_inverse=True)
    return rng.integers(0, _FOLDS, len(games))[row]


def _train_part(frame: pl.DataFrame, part: str, *, quick: bool) -> tuple:
    """Fit one booster; returns it, its tree count and the out-of-fold predictions in *frame*'s row order.

    Out-of-fold rows are predicted with the shooter known. Each fold stops where its own held-out games say, which
    flatters the pooled log loss a little; the booster is fitted on all rows with the folds' mean count.
    """
    import xgboost as xgb
    from sportsdataverse.nhl.nhl_shot_quality import shot_feature_matrix

    x, names = shot_feature_matrix(frame)
    y = _labels(frame, part)
    rng = np.random.default_rng(_SEED)
    hidden = x.copy()
    hide = rng.random(len(x)) < _HIDE_SHOOTER
    hidden[np.ix_(hide, [names.index(c) for c in _HAND])] = np.nan
    fold = _game_folds(frame["game_id"].to_numpy(), rng)
    params = {**_PARAMS, **_OBJECTIVE[part], "eta": _ETA[part], "nthread": os.cpu_count()}
    cap = 40 if quick else 1500

    best, oof = [], None
    for k in range(_FOLDS):
        fit, held = fold != k, fold == k
        dfit = xgb.QuantileDMatrix(hidden[fit], y[fit], feature_names=names)
        dheld = xgb.QuantileDMatrix(x[held], y[held], feature_names=names, ref=dfit)
        booster = xgb.train(params, dfit, cap, evals=[(dheld, "held")], early_stopping_rounds=30, verbose_eval=False)
        best.append(booster.best_iteration + 1)
        pred = booster.predict(dheld, iteration_range=(0, booster.best_iteration + 1))
        if oof is None:
            oof = np.empty((len(x), *pred.shape[1:]))
        oof[held] = pred
    rounds = int(np.mean(best))
    booster = xgb.train(params, xgb.QuantileDMatrix(hidden, y, feature_names=names), rounds)
    return booster, best, oof


def penalty_shot_rate(pbp: pl.DataFrame) -> float:
    """Share of penalty shots and shootout attempts that scored: the constant xG of a penalty shot."""
    from sportsdataverse.nhl.nhl_shot_quality import _penalty_shot

    shootout = (pl.col("period_type") == "SHOOTOUT").fill_null(False)
    taken = pbp.filter(pl.col("event_type").is_in(["SHOT", "MISSED_SHOT", "GOAL"]) & (shootout | _penalty_shot()))
    if taken.is_empty():
        raise ValueError("no penalty shot or shootout attempt in the play-by-play: the model needs their goal rate")
    return (taken["event_type"] == "GOAL").mean()


def _score(y: np.ndarray, p: np.ndarray) -> dict:
    return {"n": len(y), "logloss": _logloss(y, p), "auc": _rank_auc(p, y), "goals_per_xg": float(y.sum() / p.sum())}


def _against_first_generation(rows: pl.DataFrame, trained_on: list[int]) -> dict:
    """Log loss of both models on games the first one never saw; the standard error clusters by game."""
    unseen = rows.filter(pl.col("game_id").cast(pl.Int64).is_in(trained_on) == False).with_columns(
        p=pl.col("xg").clip(1e-9, 1 - 1e-9), q=pl.col("first_xg").clip(1e-9, 1 - 1e-9)
    )
    gain = (
        pl.when("is_goal")
        .then((pl.col("q") / pl.col("p")).log())
        .otherwise(((1 - pl.col("q")) / (1 - pl.col("p"))).log())
    )
    games = unseen.group_by("game_id").agg(d=gain.sum(), n=pl.len())
    n = unseen.height
    mean = games["d"].sum() / n if n else float("nan")
    y = unseen["is_goal"].cast(pl.Float64).to_numpy()
    return {
        "n": n,
        "games": games.height,
        "logloss": _logloss(y, unseen["first_xg"].to_numpy()) if n else None,
        "new_logloss": _logloss(y, unseen["xg"].to_numpy()) if n else None,
        "difference": mean,
        "se": float(((games["d"] - mean * games["n"]) ** 2).sum() ** 0.5 / n) if n else float("nan"),
    }


def evaluate(oof: pl.DataFrame, split: dict) -> dict:
    """Pooled out-of-fold metrics, and the comparison with the first generation, given its ``split`` of games."""
    both = oof.filter(pl.col("first_xg").is_not_null())
    out = {}
    for name, rows in (
        ("all", both),
        ("5v5", both.filter(pl.col("strength_state") == "5v5")),
        ("st", both.filter(pl.col("strength_state") != "5v5")),
    ):
        y = rows["is_goal"].cast(pl.Float64).to_numpy()
        cal = per_season_calibration(rows["game_id"].to_numpy(), y, rows["xg"].to_numpy())
        out[name] = {
            "new": _score(y, rows["xg"].to_numpy()),
            "per_season_calibration": cal,
            "max_abs_season_z": max_abs_season_z(cal),
        }
        if name in split:
            out[name]["first_generation"] = _against_first_generation(rows, split[name]["train_game_ids"])
    return out


def train(
    seasons: dict[int, tuple[pl.DataFrame, pl.DataFrame]],
    out_dir: str | Path,
    *,
    model_dir: str | Path,
    quick: bool = False,
) -> dict:
    """Train the six boosters from ``{season end year: (pbp, players)}``; writes them and the manifest."""
    from sportsdataverse.nhl.nhl_shot_quality import RECENT_FROM, SHOT_FEATURES, SHOT_OUTCOMES

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    split = json.loads((Path(model_dir) / "xg_model_split.json").read_text(encoding="utf-8"))
    penalty_shot = penalty_shot_rate(pl.concat([p for p, _ in seasons.values()], how="diagonal_relaxed"))
    frames = {s: training_frame(p, r, model_dir) for s, (p, r) in seasons.items()}
    info: dict = {}
    scored = []
    for era in ERAS:
        years = [s for s in sorted(frames) if (s >= RECENT_FROM) == (era == "recent")]
        if not years:
            raise ValueError(f"no season for the {era} model")
        frame = pl.concat([frames[s] for s in years])
        info[era] = {"seasons": years, "n_shots": frame.height, "n_games": frame["game_id"].n_unique()}
        for part in PARTS:
            rows = frame.filter(pl.col("outcome") != "goal") if part == "outcome" else frame
            booster, best, oof = _train_part(rows, part, quick=quick)
            booster.save_model(str(out / f"xg_v2_{part}_{era}.json"))
            y = _labels(rows, part)
            loss = _logloss(y, oof) if part != "outcome" else float(-np.log(oof[np.arange(len(y)), y]).mean())
            info[era][part] = {"rounds_per_fold": best, "rounds": int(np.mean(best)), "cv_logloss": loss}
            print(f"[xg_v2] {era} {part}: rounds {best}, out-of-fold log loss {loss:.5f}", flush=True)
            if part == "goal":
                scored.append(frame.select("game_id", "strength_state", "is_goal", "first_xg", xg=pl.Series(oof)))
            if part == "outcome":
                info[era][part]["auc"] = {o: _rank_auc(oof[:, i], y == i) for i, o in enumerate(SHOT_OUTCOMES)}
            if part == "on_goal":
                info[era][part]["auc"] = _rank_auc(oof, y)
    trained_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta = {
        "xg_model_ps": round(penalty_shot, 7),
        "version": trained_at[:10],
        "trained_at": trained_at,
        "recent_from": RECENT_FROM,
        "features": list(SHOT_FEATURES),
        "outcomes": list(SHOT_OUTCOMES),
        "info": info,
        "out_of_fold": evaluate(pl.concat(scored), split),
        "files": {n: hashlib.sha256((out / n).read_bytes()).hexdigest() for n in BOOSTERS},
    }
    (out / META_FILE).write_text(json.dumps(_json_safe(meta), indent=2) + "\n", encoding="utf-8")
    return meta


_PBP_COLUMNS = [
    "game_id", "event_id", "season", "period", "period_type", "game_seconds", "event_type", "secondary_type",
    "event_team_abbr", "home_abbr", "away_abbr", "x", "y", "x_fixed", "y_fixed", "home_skaters", "away_skaters",
    "strength_state", "empty_net", "event_player_1_id", "home_goalie_id", "away_goalie_id", "reason",
    "game_seconds_remaining", "event_team", "home_name", "away_name", "shot_distance", "shot_angle",
]  # fmt: skip


def load_seasons(pbp: str, players: str) -> dict[int, tuple[pl.DataFrame, pl.DataFrame]]:
    """``{end year: (pbp, players)}`` from two globs of ``..._<year>.parquet`` files."""
    rosters = {Path(f).stem.rsplit("_", 1)[-1]: f for f in glob.glob(players)}
    out = {}
    for f in sorted(glob.glob(pbp)):
        year = Path(f).stem.rsplit("_", 1)[-1]
        if year not in rosters:
            raise FileNotFoundError(f"no roster file for {f} in {players}")
        have = pl.read_parquet_schema(f)
        frame = pl.read_parquet(f, columns=[c for c in _PBP_COLUMNS if c in have])
        out[int(year)] = (frame, pl.read_parquet(rosters[year]))
    if not out:
        raise FileNotFoundError(f"no play-by-play matches {pbp}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nhl_data_build.xg_v2_train", description=__doc__.splitlines()[0])
    ap.add_argument("--pbp", default="nhl/pbp/parquet/*.parquet")
    ap.add_argument("--players", default="nhl/rosters/parquet/*.parquet")
    ap.add_argument("--first-generation", default="models", help="directory of the boosters to beat")
    ap.add_argument("--out", required=True)
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args(argv)
    meta = train(load_seasons(args.pbp, args.players), args.out, model_dir=args.first_generation, quick=args.quick)
    print(
        json.dumps(
            {
                k: {m: v[m] for m in ("new", "first_generation", "max_abs_season_z") if m in v}
                for k, v in meta["out_of_fold"].items()
            },
            indent=1,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
