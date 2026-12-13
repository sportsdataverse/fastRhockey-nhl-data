"""Double-encoded shiftcharts text is repaired at compile time (nhl_data_build.mojibake)."""

import polars as pl
from nhl_data_build.flatten import prepare_for_parquet
from nhl_data_build.mojibake import fix_mojibake_frame, fix_mojibake_str

# Real values from fastRhockey-nhl-raw final/2024020006.json (captured before fastRhockey #118).
BROKEN = {
    "MontrÃ©al Canadiens": "Montréal Canadiens",
    "Mike Matheson, Sam Montembeault, Nick Suzuki, Cole Caufield, Kaiden Guhle, Juraj SlafkovskÃ½": (
        "Mike Matheson, Sam Montembeault, Nick Suzuki, Cole Caufield, Kaiden Guhle, Juraj Slafkovský"
    ),
}


def test_repairs_double_encoded_strings():
    for broken, fixed in BROKEN.items():
        assert fix_mojibake_str(broken) == fixed


def test_leaves_correct_and_ascii_strings_alone():
    for ok in ("Montréal Canadiens", "Slafkovský", "Sam Montembeault", "Zibanejad", "", None):
        assert fix_mojibake_str(ok) == ok


def test_repairs_a_mixed_player_list_name_by_name():
    # shifts_2025: a correct name and a broken one in the same players_on cell
    mixed = "Claude Giroux, Tim Stützle, Leevi MerilÃ¤inen"
    assert fix_mojibake_str(mixed) == "Claude Giroux, Tim Stützle, Leevi Meriläinen"
    # play_by_play_2025 description
    desc = "ON: Tim Stützle; OFF: Leevi MerilÃ¤inen"
    assert fix_mojibake_str(desc) == "ON: Tim Stützle; OFF: Leevi Meriläinen"


def test_repairs_triple_encoding():
    once = "Montréal".encode("utf-8").decode("latin-1")
    twice = once.encode("utf-8").decode("latin-1")
    assert fix_mojibake_str(twice) == "Montréal"


def test_frame_repairs_only_string_columns_and_keeps_good_rows():
    df = pl.DataFrame(
        {
            "event_team": ["MontrÃ©al Canadiens", "Montréal Canadiens", "Boston Bruins", None],
            "game_id": [2024020006, 2024021236, 2024020006, 2024020006],
        }
    )
    out = fix_mojibake_frame(df)
    assert out["event_team"].to_list() == ["Montréal Canadiens", "Montréal Canadiens", "Boston Bruins", None]
    assert out["game_id"].to_list() == df["game_id"].to_list()
    assert out.schema == df.schema


def test_prepare_for_parquet_applies_the_repair():
    df = pl.DataFrame({"event_team": ["MontrÃ©al Canadiens"], "players_on": ["Juraj SlafkovskÃ½"]})
    out = prepare_for_parquet(df, "shifts")
    assert out.row(0) == ("Montréal Canadiens", "Juraj Slafkovský")
