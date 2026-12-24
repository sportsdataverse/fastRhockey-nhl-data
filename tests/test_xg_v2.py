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
from nhl_data_build.xg_v2_train import BOOSTERS, META_FILE, _against_first_generation, _labels, training_frame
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


def test_training_rows_are_the_unblocked_shots_of_a_real_game():
    final = json.loads((FIX / "final_2024020001.json").read_text(encoding="utf-8"))
    pbp = pl.DataFrame(final["all_plays"], infer_schema_length=None)
    shots = pbp.filter(pl.col("event_type").is_in(["SHOT", "MISSED_SHOT", "GOAL"]))
    ids = shots["event_player_1_id"].drop_nulls().unique().cast(pl.Int64)
    players = pl.DataFrame({"player_id": ids}).with_columns(
        season=pl.lit("20242025"), position_code=pl.lit("C"), shoots_catches=pl.lit("L")
    )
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
