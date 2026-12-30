"""The one schema of ``nhl_pbp_full`` and ``nhl_pbp_lite``: column names, order and types, for every season.

Until December 2026 the seasons before 2025 came from the R build and 89 column types differed from the later
ones (issue 21). Column types are inferred from each season's values, so two harmless differences can still
come up: a column with no value all season has no type (``away_on_7`` where no seventh skater was ever on), and
the column order follows the first game that carries a column. :func:`conform_pbp` settles those two. Anything
else means the plays themselves changed, and it stops the build before a file is written.
"""

from __future__ import annotations

import polars as pl

PBP_SCHEMA: dict[str, type[pl.DataType]] = {
    "event_type": pl.String,
    "event": pl.String,
    "secondary_type": pl.String,
    "event_team_abbr": pl.String,
    "event_team_type": pl.String,
    "description": pl.String,
    "period": pl.Int64,
    "period_type": pl.String,
    "period_time": pl.String,
    "period_seconds": pl.Int64,
    "period_seconds_remaining": pl.Int64,
    "period_time_remaining": pl.String,
    "game_seconds": pl.Int64,
    "game_seconds_remaining": pl.Int64,
    "home_score": pl.Int64,
    "away_score": pl.Int64,
    "event_player_1_name": pl.String,
    "event_player_1_type": pl.String,
    "event_player_1_id": pl.Int64,
    "event_player_2_name": pl.String,
    "event_player_2_type": pl.String,
    "event_player_2_id": pl.Int64,
    "event_player_3_name": pl.String,
    "event_player_3_type": pl.String,
    "event_player_3_id": pl.Int64,
    "event_goalie_name": pl.String,
    "event_goalie_id": pl.Int64,
    "penalty_severity": pl.String,
    "penalty_minutes": pl.Int64,
    "strength_state": pl.String,
    "strength_code": pl.String,
    "strength": pl.String,
    "empty_net": pl.Boolean,
    "extra_attacker": pl.Boolean,
    "x": pl.Int64,
    "y": pl.Int64,
    "x_fixed": pl.Int64,
    "y_fixed": pl.Int64,
    "shot_distance": pl.Float64,
    "shot_angle": pl.Float64,
    "home_skaters": pl.Int64,
    "away_skaters": pl.Int64,
    "home_on_1": pl.String,
    "home_on_2": pl.String,
    "home_on_3": pl.String,
    "home_on_4": pl.String,
    "home_on_5": pl.String,
    "home_on_6": pl.String,
    "home_on_7": pl.String,
    "away_on_1": pl.String,
    "away_on_2": pl.String,
    "away_on_3": pl.String,
    "away_on_4": pl.String,
    "away_on_5": pl.String,
    "away_on_6": pl.String,
    "away_on_7": pl.String,
    "home_goalie": pl.String,
    "away_goalie": pl.String,
    "num_on": pl.Int64,
    "players_on": pl.String,
    "num_off": pl.Int64,
    "players_off": pl.String,
    "game_id": pl.Int64,
    "season": pl.String,
    "season_type": pl.String,
    "home_abbr": pl.String,
    "away_abbr": pl.String,
    "event_idx": pl.Int64,
    "event_id": pl.Int64,
    "pptReplayUrl": pl.String,
    "event_owner_team_id": pl.Int64,
    "away_goalie_in": pl.Int64,
    "home_goalie_in": pl.Int64,
    "reason": pl.String,
    "secondaryReason": pl.String,
    "ids_on": pl.String,
    "ids_off": pl.String,
    "home_on_1_id": pl.Int64,
    "away_on_1_id": pl.Int64,
    "home_on_2_id": pl.Int64,
    "away_on_2_id": pl.Int64,
    "home_on_3_id": pl.Int64,
    "away_on_3_id": pl.Int64,
    "home_on_4_id": pl.Int64,
    "away_on_4_id": pl.Int64,
    "home_on_5_id": pl.Int64,
    "away_on_5_id": pl.Int64,
    "home_on_6_id": pl.Int64,
    "away_on_6_id": pl.Int64,
    "home_on_7_id": pl.Int64,
    "away_on_7_id": pl.Int64,
    "home_goalie_id": pl.Int64,
    "away_goalie_id": pl.Int64,
    "home_team_id": pl.Int64,
    "away_team_id": pl.Int64,
    "zone_code": pl.String,
    "situation_code": pl.String,
    "home_team_defending_side": pl.String,
    "winning_player_id": pl.Int64,
    "losing_player_id": pl.Int64,
    "penalty_type_code": pl.String,
    "shot_type": pl.String,
    "sort_order": pl.Int64,
    "xg": pl.Float64,
    "game_date": pl.String,
    "home_win_prob": pl.Float64,
    "away_win_prob": pl.Float64,
}

#: Columns a season may lack, because the league's feed only has them from some season on. They are added empty.
OPTIONAL = frozenset({"pptReplayUrl"})

#: The league's own play id (``eventId``), a play's key within its game; ``event_id`` counts rows. Written after
#: ``event_id`` when the season's stored games carry it, which none does yet: fastRhockey-nhl-raw leaves it off until every
#: season is rebuilt. This sees one season at a time, so rebuild and release them together.
SOURCE_ID = "source_event_id"

#: Appended by ``in_game_wp.add_in_game_wp``, which ``NHL_PBP_IN_GAME_WP=0`` switches off.
IN_GAME_WP = frozenset({"home_win_prob", "away_win_prob"})


class PbpSchemaError(ValueError):
    """A season's plays don't have the columns and types of every other published season."""


def _source_id_problems(pbp: pl.DataFrame) -> list[str]:
    """A season has the league's play id on every play of every game, or on none."""
    plays = pbp.filter(pl.col("event_type").ne_missing("CHANGE"))  # the shift changes we insert have no id
    lacking = plays.filter(pl.col(SOURCE_ID).is_null())["game_id"].unique().sort()
    twice = plays.drop_nulls(SOURCE_ID).filter(pl.struct("game_id", SOURCE_ID).is_duplicated())["game_id"].unique()
    out = [f"{SOURCE_ID} is empty in {len(lacking)} games, first {lacking[0]}"] if len(lacking) else []
    return out + ([f"{SOURCE_ID} repeats in {len(twice)} games, first {twice.min()}"] if len(twice) else [])


def conform_pbp(pbp: pl.DataFrame, *, in_game_wp: bool = True) -> pl.DataFrame:
    """Return *pbp* with the columns of :data:`PBP_SCHEMA`, in its order and types.

    Args:
        pbp: One season's full plays, as compiled.
        in_game_wp: ``False`` when the win probability columns were left out on purpose; they then stay out.

    Raises:
        PbpSchemaError: A column is missing, isn't in the schema, or holds another type, or only some plays have
            the league's play id. Values are never cast.
    """
    have = pbp.schema
    want: dict[str, type[pl.DataType]] = {}
    for c, t in PBP_SCHEMA.items():
        if in_game_wp or c not in IN_GAME_WP:
            want[c] = t
        if c == "event_id" and SOURCE_ID in have:
            want[SOURCE_ID] = pl.Int64
    problems = [f"missing: {c}" for c in want if c not in have and c not in OPTIONAL]
    problems += [f"not in the schema: {c} ({t})" for c, t in have.items() if c not in want]
    problems += [f"{c} is {have[c]}, not {t()}" for c, t in want.items() if c in have and have[c] not in (t, pl.Null)]
    if SOURCE_ID in have and not problems:
        problems = _source_id_problems(pbp)
    if problems:
        raise PbpSchemaError(
            "the plays differ from the schema of the other published seasons: "
            + "; ".join(problems)
            + ". Fix the parser (or rebuild the games that lack the play id), or change PBP_SCHEMA and rebuild every season."
        )
    return pbp.select(pl.col(c).cast(t) if c in have else pl.lit(None, dtype=t).alias(c) for c, t in want.items())
