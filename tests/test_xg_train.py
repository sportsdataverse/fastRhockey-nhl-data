"""Fast hermetic check of the xG training feature recipe (full train is smoke-tested live).

``prepare_training_frame`` must emit exactly the 36 (5v5) / 38 (st) features the canonical
boosters expect, so a retrained model is drop-in for the inference path. The full
grid-search/CV training (``train_xg_models``) is validated on a live season — see the
commit message — since it needs the multi-MB pbp corpus and is slow.
"""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest
from nhl_data_build.xg_train import prepare_training_frame
from polars.testing import assert_frame_equal

FIX = Path(__file__).parent / "fixtures"
GID = 2024020001


def _pbp() -> pl.DataFrame:
    final = json.loads((FIX / f"final_{GID}.json").read_text(encoding="utf-8"))
    return pl.DataFrame(final["all_plays"], infer_schema_length=None)


def test_5v5_feature_recipe() -> None:
    f5 = prepare_training_frame(_pbp(), variant="5v5")
    feats = [c for c in f5.columns if c not in ("game_id", "goal")]
    assert len(feats) == 36, f"expected 36 5v5 features, got {len(feats)}"
    assert {"wrist_shot", "last_faceoff", "era_2025_on", "shot_distance", "empty_net"} <= set(feats)
    assert "goal" in f5.columns and f5.height > 0


def test_5v5_frame_is_the_5v5_population_the_scorers_route_to_it() -> None:
    """The 5v5 booster scores only strength_state == "5v5" shots (fastRhockey, nhl-raw,
    sportsdataverse-py), so it must be fit on exactly those: a frame that also carries power-play
    shots teaches it a blended conversion rate it then applies to 5v5 shots."""
    pbp = _pbp()
    f5 = prepare_training_frame(pbp, variant="5v5")
    unblocked = pbp.filter(
        pl.col("event_type").is_in(["SHOT", "MISSED_SHOT", "GOAL"])
        & (pl.col("period_type") != "SHOOTOUT")
        & ((pl.col("secondary_type") != "Penalty Shot") | pl.col("secondary_type").is_null())
    )
    n5 = unblocked.filter(pl.col("strength_state") == "5v5").height
    assert unblocked.height > n5 > 0, "fixture must carry both 5v5 and non-5v5 shots"
    assert f5.height <= n5, f"5v5 frame has {f5.height} rows, more than the {n5} 5v5 shots"
    assert f5.height >= 0.9 * n5


def test_st_feature_recipe() -> None:
    fst = prepare_training_frame(_pbp(), variant="st")
    feats = [c for c in fst.columns if c not in ("game_id", "goal")]
    assert len(feats) == 38, f"expected 38 st features, got {len(feats)}"
    assert {"total_skaters_on", "event_team_advantage"} <= set(feats)
    assert fst.height > 0, "ST fixture exercised no rows — recipe regressions would be invisible"


def test_load_pbp_reads_only_training_columns_without_changing_the_frames(tmp_path) -> None:
    from nhl_data_build.xg_train import TRAINING_COLUMNS, load_pbp, penalty_shot_xg

    full = _pbp()
    path = tmp_path / "play_by_play_2025.parquet"
    full.write_parquet(path)
    narrow = load_pbp(str(tmp_path / "play_by_play_*.parquet"))
    assert set(narrow.columns) <= set(TRAINING_COLUMNS) and narrow.width < full.width
    for variant in ("5v5", "st"):
        assert prepare_training_frame(narrow, variant=variant).equals(prepare_training_frame(full, variant=variant))
    assert penalty_shot_xg(narrow) == penalty_shot_xg(full)


def _rebuilt() -> pl.DataFrame:
    """The fixture game with ``game_id`` on its CHANGE rows, as published since 2026-12-23."""
    pbp = _pbp()
    changes = pbp.filter(pl.col("event_type") == "CHANGE")
    assert changes.height > 0 and changes["game_id"].null_count() == changes.height, "fixture shape changed"
    return pbp.with_columns(pl.col("game_id").fill_null(GID))


@pytest.mark.parametrize("variant", ["5v5", "st"])
def test_frame_does_not_depend_on_game_id_being_on_change_rows(variant) -> None:
    """The 2026-12-23 rebuild filled ``game_id`` on line changes. A lag that keeps them reads
    CHANGE as the last event and drops the shot, so the frame must be the same either way."""
    assert prepare_training_frame(_rebuilt(), variant=variant).equals(prepare_training_frame(_pbp(), variant=variant))


@pytest.mark.parametrize("variant", ["5v5", "st"])
def test_training_rows_and_features_are_the_scorers(variant) -> None:
    """A booster must be fit on the rows and values it is served: the training frame equals the
    sportsdataverse-py scorer's features for the same shots, lags included."""
    from sportsdataverse.nhl.nhl_xg import prepare_xg_features

    train = prepare_training_frame(_rebuilt(), variant=variant)
    feats = [c for c in train.columns if c not in ("game_id", "goal")]
    is_5v5 = pl.col("strength_state") == "5v5"
    served = prepare_xg_features(_rebuilt()).filter(is_5v5 if variant == "5v5" else ~is_5v5)
    served = served.with_columns(goal=(pl.col("event_type") == "GOAL").cast(pl.Int64))
    # The scorer fills a null feature with 0, the trainer drops the row.
    served = served.select(*feats, "goal").cast(pl.Float64).drop_nulls()
    assert train.height > 0
    assert_frame_equal(train.select(*feats, "goal").cast(pl.Float64), served)
