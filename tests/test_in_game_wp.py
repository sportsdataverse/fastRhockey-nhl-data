"""In-game WP columns on nhl_pbp_full / nhl_pbp_lite: appended, rows and existing columns unchanged.

The values are sportsdataverse-py's own (``nhl_in_game_win_prob`` with the game story's home-ice
prior); this checks the producer's contract around them, not the model.
"""

import polars as pl
import pytest
from nhl_data_build.build import pbp_lite
from nhl_data_build.in_game_wp import WP_COLUMNS, add_in_game_wp, pregame_prior
from polars.testing import assert_frame_equal


def _pbp() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "game_id": [1, 1, 1, 1, 1],
            "period": [1, 1, 2, 2, 3],
            "period_type": ["REGULAR"] * 5,
            "event_type": ["FACEOFF", "CHANGE", "GOAL", "SHOT", "GAME_END"],
            "home_score": [0, 0, 1, 1, 1],
            "away_score": [0, 0, 0, 0, 0],
            "game_seconds_remaining": [3600.0, 3500.0, 1800.0, None, 0.0],
            "home_skaters": [5, 5, 5, 5, 5],
            "away_skaters": [5, 5, 4, 5, 5],
            "home_goalie_in": [1, 1, 1, 1, 1],
            "away_goalie_in": [1, 1, 1, None, 1],
            "event_team_abbr": ["TOR", None, "TOR", "MTL", None],
        }
    )


def test_columns_are_appended_and_nothing_else_changes():
    pbp = _pbp()
    out = add_in_game_wp(pbp)
    assert out.columns == [*pbp.columns, *WP_COLUMNS]
    assert_frame_equal(out.select(pbp.columns), pbp)
    assert out.schema["home_win_prob"] == pl.Float64


def test_values_are_sdv_py_nhl_in_game_win_prob_with_the_game_story_prior():
    from sportsdataverse.nhl.nhl_market import nhl_in_game_win_prob

    pbp = _pbp()
    out = add_in_game_wp(pbp)
    want = nhl_in_game_win_prob(pbp, pregame_prior())["home_win_prob"].fill_nan(None)
    assert out["home_win_prob"].to_list() == want.to_list()
    # an incomplete state (null clock) is null, never NaN
    assert out["home_win_prob"][3] is None and out["home_win_prob"].is_nan().sum() == 0
    assert out["home_win_prob"][0] == pytest.approx(pregame_prior(), abs=0.05)  # opening faceoff ~ the prior
    assert out["home_win_prob"][4] > out["home_win_prob"][0]  # a home lead raises it (sdv-py model values)
    ok = out.drop_nulls("home_win_prob")
    assert ((ok["home_win_prob"] + ok["away_win_prob"]) - 1.0).abs().max() < 1e-12


def test_rerun_replaces_rather_than_duplicates():
    once = add_in_game_wp(_pbp())
    assert_frame_equal(add_in_game_wp(once), once)


def test_lite_inherits_the_full_values():
    full = add_in_game_wp(_pbp())
    lite = pbp_lite(full)
    assert lite.columns[-2:] == list(WP_COLUMNS)
    assert_frame_equal(lite, full.filter(pl.col("event_type") != "CHANGE"))


def test_missing_inputs_fail_loudly():
    with pytest.raises(ValueError, match="home_skaters"):
        add_in_game_wp(_pbp().drop("home_skaters"))


@pytest.mark.parametrize("col", ["period", "period_type"])
def test_the_refit_inputs_are_required(col):
    # the 2026-12-11 refit reads period (its overtime term) and period_type (shootout attempts)
    with pytest.raises(ValueError, match=rf"in-game WP needs \['{col}'\]"):
        add_in_game_wp(_pbp().drop(col))


def test_a_shootout_attempt_scores_as_tied_overtime():
    # sdv-py's scorer behavior through the pin: fails if the pinned sportsdataverse-py predates the refit
    tied_ot = {
        "home_score": [2],
        "away_score": [2],
        "game_seconds_remaining": [0.0],
        "home_goalie_in": [1],
        "away_goalie_in": [1],
        "event_type": ["SHOT"],
        "event_team_abbr": ["TOR"],
        "game_id": [1],
    }
    ot = pl.DataFrame({**tied_ot, "period": [4], "period_type": ["OVERTIME"], "home_skaters": [3], "away_skaters": [3]})
    # the pbp marks a shootout attempt 1-v-0 with the shooter's own goalie out (here the home shooter)
    so = pl.DataFrame(
        {
            **tied_ot,
            "period": [5],
            "period_type": ["SHOOTOUT"],
            "home_skaters": [1],
            "away_skaters": [0],
            "home_goalie_in": [0],
        }
    )
    assert add_in_game_wp(so)["home_win_prob"][0] == pytest.approx(add_in_game_wp(ot)["home_win_prob"][0], abs=1e-12)


def test_empty_season_gets_typed_null_columns():
    out = add_in_game_wp(_pbp().head(0))
    assert out.height == 0 and out.schema["away_win_prob"] == pl.Float64


def test_the_compile_adds_wp_only_when_switched_on(monkeypatch):
    from nhl_data_build.season import in_game_wp_enabled

    monkeypatch.delenv("NHL_PBP_IN_GAME_WP", raising=False)
    assert not in_game_wp_enabled()  # a daily run must not republish one season with WP ahead of the rebuild
    monkeypatch.setenv("NHL_PBP_IN_GAME_WP", "1")
    assert in_game_wp_enabled()
