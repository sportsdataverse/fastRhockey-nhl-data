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


def test_repairs_through_the_cp1252_table():
    # U+02C6 maps back to byte 0x88 (cp1252); 0x8D is undefined in cp1252 and kept as the latin-1 byte
    assert fix_mojibake_str("PastrÅˆÃ¡k") == "Pastrňák"
    assert fix_mojibake_str("KuÄ\x8dera") == "Kučera"


def test_leaves_correct_and_ascii_strings_alone():
    # "CAFÉ’S" round-trips to bytes that decode as UTF-8 but to IPA, so the plausibility rule keeps it;
    # a trailing space survives the word-by-word pass
    for ok in ("Montréal Canadiens", "Slafkovský", "Sam Montembeault", "Zibanejad", "", None, "CAFÉ’S", "Tim Stützle "):
        assert fix_mojibake_str(ok) == ok


def test_repairs_a_mixed_player_list_name_by_name():
    # shifts_2025: a correct name and a broken one in the same players_on cell
    mixed = "Claude Giroux, Tim Stützle, Leevi MerilÃ¤inen"
    assert fix_mojibake_str(mixed) == "Claude Giroux, Tim Stützle, Leevi Meriläinen"
    # play_by_play_2025 description
    desc = "ON: Tim Stützle; OFF: Leevi MerilÃ¤inen"
    assert fix_mojibake_str(desc) == "ON: Tim Stützle; OFF: Leevi Meriläinen"


def test_word_pass_keeps_only_latin_repairs():
    # alone, "PEÑ’S" would round-trip to Cyrillic "PEђS" (fastRhockey's wider whole-string table allows
    # it); the word-by-word pass accepts Latin script only, so this correct text stays as it is
    assert fix_mojibake_str("PEÑ’S Montréal") == "PEÑ’S Montréal"


def test_word_pass_repairs_curly_punctuation():
    # "O’Reilly" double-encoded: the apostrophe is General Punctuation, still a Latin-name repair.
    broken = "O’Reilly".encode("utf-8").decode("cp1252")
    assert fix_mojibake_str(broken) == "O’Reilly"
    assert fix_mojibake_str(f"Tim Stützle {broken}") == "Tim Stützle O’Reilly"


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
