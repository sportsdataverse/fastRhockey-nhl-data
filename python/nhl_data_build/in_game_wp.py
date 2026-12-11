"""In-game win probability columns for ``nhl_pbp_full`` and ``nhl_pbp_lite``.

Owner decision 2026-11-30: in-game WP ships as columns on the pbp releases, not as its own tag.
The values come from sportsdataverse-py's public ``nhl_in_game_win_prob``, which scores the
bundled ``nhl_in_game_wp.json``. That is the same file ``xg_publish`` puts on the ``nhl_xg_models``
release, so the R side reads the same coefficients. The pregame anchor is the game story's home-ice
prior, ``win_prob_from_margin(hfa)``, so the columns match ``nhl_game_story``'s win probability.

Two columns are appended after every existing column; rows and existing columns are unchanged:

* ``home_win_prob`` -- the home team's win probability given the game state on the row (period,
  score, time remaining, strength, pulled goalies; a tied shootout attempt scores as tied overtime);
* ``away_win_prob`` -- ``1 - home_win_prob``.

A row whose state is incomplete (a null period, score or skater count, or a null clock before overtime)
gets null, not NaN; a
null ``period_type`` scores the row as an ordinary, non-shootout play.
``nhl_pbp_lite`` is the full pbp minus CHANGE rows, so it inherits the same values.
"""

from __future__ import annotations

import polars as pl

WP_COLUMNS = ("home_win_prob", "away_win_prob")
WP_INPUTS = (
    "period",
    "period_type",
    "home_score",
    "away_score",
    "game_seconds_remaining",
    "home_skaters",
    "away_skaters",
    "home_goalie_in",
    "away_goalie_in",
)


def pregame_prior(league: str = "nhl") -> float:
    """The game story's pregame anchor: the home win probability of the league's home-ice margin."""
    from sportsdataverse.nhl.nhl_market import win_prob_from_margin
    from sportsdataverse.nhl.nhl_prediction_constants import get_constants

    return win_prob_from_margin(get_constants(league).hfa, league=league)


def add_in_game_wp(pbp: pl.DataFrame, *, league: str = "nhl") -> pl.DataFrame:
    """*pbp* with ``home_win_prob`` / ``away_win_prob`` appended (replaced if already present)."""
    from sportsdataverse.nhl.nhl_market import nhl_in_game_win_prob

    base = pbp.drop(WP_COLUMNS, strict=False)
    missing = [c for c in WP_INPUTS if c not in base.columns]
    if missing:
        raise ValueError(f"in-game WP needs {missing}; the pbp frame does not carry them")
    if base.height == 0:
        return base.with_columns(*(pl.lit(None, dtype=pl.Float64).alias(c) for c in WP_COLUMNS))
    wp = nhl_in_game_win_prob(base, pregame_prior(league), league=league)["home_win_prob"]
    if wp.len() != base.height:
        raise RuntimeError(f"nhl_in_game_win_prob returned {wp.len()} rows for {base.height} plays")
    home = wp.fill_nan(None)  # an incomplete state scores NaN; publish it as missing
    return base.with_columns(home.alias("home_win_prob"), (1.0 - home).alias("away_win_prob"))
