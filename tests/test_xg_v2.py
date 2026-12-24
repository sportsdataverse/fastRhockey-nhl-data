"""The second-generation shot model: its committed manifest meets the gates, and it never publishes by default."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from nhl_data_build import xg_publish
from nhl_data_build.xg_v2_train import (
    BOOSTERS,
    META_FILE,
    _against_first_generation,
    _labels,
    _train_part,
    train,
    training_frame,
)
from nhl_model_03_xg_v2 import v2_gates

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def meta() -> dict:
    return json.loads((MODELS / META_FILE).read_text(encoding="utf-8"))


def test_the_committed_model_passes_its_gates(meta):
    verdict = v2_gates(meta["out_of_fold"])
    assert verdict["gate_pass"] is True, verdict["checks"]


@pytest.mark.parametrize(
    ("check", "path", "value"),
    [
        ("5v5_auc", ("5v5", "new", "auc"), 0.7699),
        ("st_auc", ("st", "new", "auc"), 0.7499),
        ("st_drift", ("st", "max_abs_season_z"), 3.0001),
        ("5v5_beats_first_generation", ("5v5", "first_generation", "se"), 1.0),
        ("st_beats_first_generation", ("st", "first_generation", "se"), 1.0),
    ],
)
def test_each_gate_can_fail(meta, check, path, value):
    block = copy.deepcopy(meta["out_of_fold"])
    at = block
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    verdict = v2_gates(block)
    assert [k for k, ok in verdict["checks"].items() if not ok] == [check]
    assert verdict["gate_pass"] is False


def test_the_manifest_describes_the_committed_boosters(meta):
    from sportsdataverse.nhl.nhl_shot_quality import SHOT_FEATURES, SHOT_OUTCOMES

    assert set(meta["files"]) == set(BOOSTERS)
    for name, digest in meta["files"].items():
        raw = (MODELS / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest, name
        assert json.loads(raw)["learner"]["feature_names"] == [*SHOT_FEATURES, "season_end"], name
    # the scorer sportsdataverse-py runs is the one these were trained for
    assert meta["features"] == list(SHOT_FEATURES)
    assert meta["outcomes"] == list(SHOT_OUTCOMES)


def test_publishing_it_takes_an_explicit_ask(tmp_path, monkeypatch):
    monkeypatch.setattr(xg_publish, "_source", lambda: "test@0")
    assert xg_publish.main(["--out", str(tmp_path / "default")]) == 0
    names = {p.name for p in (tmp_path / "default").iterdir()}
    assert {"xg_model_5v5.json", xg_publish.WP_MODEL} <= names and not [n for n in names if n.startswith("xg_v2")]
    assert xg_publish.main(["--only", "xg", "--out", str(tmp_path / "xg")]) == 0
    assert not list((tmp_path / "xg").glob("xg_v2*"))
    assert xg_publish.main(["--only", "xg_v2", "--out", str(tmp_path / "v2")]) == 0
    assert {p.name for p in (tmp_path / "v2").iterdir()} == {*BOOSTERS, META_FILE}


def test_a_manifest_from_another_fit_is_refused(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    for name in (*BOOSTERS, META_FILE):
        (models / name).write_bytes((MODELS / name).read_bytes())
    (models / BOOSTERS[0]).write_bytes(b"{}")
    with pytest.raises(ValueError, match="from another fit"):
        xg_publish.build_v2(models, tmp_path / "out", source="test@0")


def _real_game() -> tuple[pl.DataFrame, pl.DataFrame]:
    """A finished game's plays, and a roster row for each of its shooters."""
    final = json.loads((FIX / "final_2024020001.json").read_text(encoding="utf-8"))
    pbp = pl.DataFrame(final["all_plays"], infer_schema_length=None)
    shots = pbp.filter(pl.col("event_type").is_in(["SHOT", "MISSED_SHOT", "GOAL"]))
    ids = shots["event_player_1_id"].drop_nulls().unique().cast(pl.Int64)
    players = pl.DataFrame({"player_id": ids}).with_columns(
        season=pl.lit("20242025"), position_code=pl.lit("C"), shoots_catches=pl.lit("L")
    )
    return pbp, players


def _copies(frame: pl.DataFrame, games: list[int]) -> pl.DataFrame:
    """The game's rows once under each id: enough games to fold, from the one full capture in the repository."""
    return pl.concat([frame.with_columns(game_id=pl.lit(g).cast(frame.schema["game_id"])) for g in games])


def test_training_rows_are_the_unblocked_shots_of_a_real_game():
    pbp, players = _real_game()
    shots = pbp.filter(pl.col("event_type").is_in(["SHOT", "MISSED_SHOT", "GOAL"]))
    frame = training_frame(pbp, players, MODELS)
    assert frame.height == shots.height
    assert _labels(frame, "goal").sum() == (shots["event_type"] == "GOAL").sum()
    assert _labels(frame, "on_goal").sum() == shots["event_type"].is_in(["SHOT", "GOAL"]).sum()
    assert np.isin(_labels(frame.filter(pl.col("outcome") != "goal"), "outcome"), range(5)).all()
    assert frame["first_xg"].null_count() == 0


def test_the_first_generation_is_compared_on_games_it_never_saw():
    rows = pl.DataFrame(
        {
            "game_id": [1, 1, 2, 2, 3, 3],
            "is_goal": [True, False] * 3,
            "xg": [0.6, 0.1] * 3,
            "first_xg": [0.1, 0.6] * 3,
        }
    )
    seen = _against_first_generation(rows, [])
    unseen = _against_first_generation(rows, [1])
    assert (seen["n"], seen["games"], unseen["n"], unseen["games"]) == (6, 3, 4, 2)
    # the new scores are better on every shot here, so the difference has to be negative
    assert unseen["difference"] == pytest.approx(unseen["new_logloss"] - unseen["logloss"])
    assert unseen["difference"] < 0


def test_the_standard_error_clusters_by_game():
    """Three shots of a game that move together count as one game's worth of evidence, not three."""
    rows = pl.DataFrame(
        {
            "game_id": [1, 1, 1, 2, 3],
            "is_goal": [True] * 5,
            "xg": [0.4, 0.4, 0.4, 0.2, 0.3],
            "first_xg": [0.2] * 5,
        }
    )
    gains = [3 * np.log(0.2 / 0.4), 0.0, np.log(0.2 / 0.3)]
    mean = sum(gains) / 5
    by_hand = sum((g - mean * n) ** 2 for g, n in zip(gains, (3, 1, 1))) ** 0.5 / 5
    got = _against_first_generation(rows, [])
    assert got["difference"] == pytest.approx(mean)
    assert got["se"] == pytest.approx(by_hand)


def test_a_fold_is_scored_by_a_booster_that_never_saw_its_games(monkeypatch):
    import xgboost as xgb

    pbp, players = _real_game()
    games = [2024020001 + g for g in range(12)]
    frame = _copies(training_frame(pbp, players, MODELS), games)
    # every row gets its own shot distance, so that a matrix row can be traced to its game
    frame = frame.with_columns(distance=pl.int_range(pl.len()).cast(pl.Float64))
    game_of = frame["game_id"].cast(pl.Int64).to_list()
    seen = []
    matrix, fit = xgb.QuantileDMatrix, xgb.train

    def spy_matrix(x, *args, **kwargs):
        made = matrix(x, *args, **kwargs)
        made.rows = {int(d) for d in x[:, 0]}
        return made

    def spy_fit(params, data, *args, **kwargs):
        booster = fit(params, data, *args, **kwargs)
        held = [d.rows for d, _ in kwargs.get("evals", [])]
        seen.append((data.rows, held, booster.predict(kwargs["evals"][0][0]) if held else None))
        return booster

    monkeypatch.setattr(xgb, "QuantileDMatrix", spy_matrix)
    monkeypatch.setattr(xgb, "train", spy_fit)
    _, best, oof = _train_part(frame, "goal", quick=True)
    *folds, (final, no_eval, _) = seen
    assert len(folds) == len(best) == 5 and not no_eval
    assert final == set(range(frame.height))
    scored = [row for _, (held,), _ in folds for row in held]
    assert sorted(scored) == list(range(frame.height))  # each row once
    for fitted, (held,), _ in folds:
        assert not {game_of[r] for r in fitted} & {game_of[r] for r in held}
    assert oof.shape == (frame.height,) and ((oof > 0) & (oof < 1)).all()


def test_a_whole_training_run_compares_on_unseen_games_only(tmp_path, monkeypatch):
    monkeypatch.setattr("nhl_data_build.xg_v2_train.penalty_shot_rate", lambda pbp: 0.3)  # the captured game had no penalty shot
    pbp, players = _real_game()
    split = json.loads((MODELS / "xg_model_split.json").read_text(encoding="utf-8"))
    known = {k: set(v["train_game_ids"]) for k, v in split.items() if isinstance(v, dict)}
    both = sorted(known["5v5"] & known["st"])
    early = [g for g in both if g // 1000000 == 2021][:40]
    unseen = [g for g in range(2024020001, 2024021313) if g not in known["5v5"] | known["st"]][:40]
    seasons = {2022: (_copies(pbp, early), players), 2025: (_copies(pbp, unseen), players)}
    meta = train(seasons, tmp_path / "out", model_dir=MODELS, quick=True)
    block = meta["out_of_fold"]
    assert len(early) == len(unseen) == 40  # enough that no fold is empty
    for name in ("5v5", "st"):
        first, n = block[name]["first_generation"], block[name]["new"]["n"]
        assert (first["games"], first["n"] * 2) == (40, n), name  # the games it trained on are left out
    assert block["all"]["new"]["n"] == block["5v5"]["new"]["n"] + block["st"]["new"]["n"]
    assert set(meta["files"]) == set(BOOSTERS) == {p.name for p in (tmp_path / "out").glob("*.json")} - {META_FILE}
    assert {e: v["seasons"] for e, v in meta["info"].items()} == {"early": [2022], "recent": [2025]}
