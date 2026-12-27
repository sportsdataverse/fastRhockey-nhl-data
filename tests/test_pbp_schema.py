"""Every season of ``nhl_pbp_full`` and ``nhl_pbp_lite`` is written with one schema (issue 21).

``fixtures/final_{game_id}_plays.json.gz`` are the plays and game info of two real games, taken 2026-12-27 from
fastRhockey-nhl-raw's ``nhl/json/final``: the first game of 2009-10, where whole columns are empty and the feed had
no ``pptReplayUrl``, and one of 2026-27 that went to a shootout.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import polars as pl
import pytest
from nhl_data_build import season as season_module
from nhl_data_build.in_game_wp import WP_COLUMNS
from nhl_data_build.pbp_schema import IN_GAME_WP, OPTIONAL, PBP_SCHEMA, PbpSchemaError, conform_pbp
from nhl_data_build.season import build_season_from_dir, main

FIX = Path(__file__).parent / "fixtures"
GAMES = {2010: 2009020001, 2027: 2026020611}
FULL = "pbp/parquet/play_by_play_{}.parquet"
LITE = "pbp_lite/parquet/play_by_play_lite_{}.parquet"


@pytest.fixture(scope="module")
def finals(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("final")
    for gid in GAMES.values():
        (d / f"{gid}.json").write_bytes(gzip.decompress((FIX / f"final_{gid}_plays.json.gz").read_bytes()))
    return d


def _build(finals: Path, out: Path, year: int) -> None:
    assert main(["-s", str(year), "--final-dir", str(finals), "--out-dir", str(out), "--families", "pbp"]) == 0


def test_two_seasons_17_years_apart_are_written_with_one_schema(finals: Path, tmp_path: Path) -> None:
    raw = {y: build_season_from_dir(finals, season_end_year=y)["pbp"] for y in GAMES}
    assert raw[2010].schema != raw[2027].schema  # what the check settles: untyped columns, no pptReplayUrl
    assert "pptReplayUrl" not in raw[2010].columns and pl.Null in raw[2010].dtypes
    for year in GAMES:
        _build(finals, tmp_path, year)
        for path in (FULL, LITE):
            written = pl.read_parquet(tmp_path / path.format(year))
            assert list(written.schema.items()) == [(c, t()) for c, t in PBP_SCHEMA.items()]
        assert pl.read_parquet(tmp_path / FULL.format(year)).height == raw[year].height
    stacked = pl.concat([pl.read_parquet(tmp_path / FULL.format(y)) for y in GAMES])  # strict: no coercion
    assert stacked["game_id"].unique().sort().to_list() == list(GAMES.values())


def test_no_value_changes(finals: Path) -> None:
    pbp = build_season_from_dir(finals, season_end_year=2010)["pbp"]
    out = conform_pbp(pbp, in_game_wp=False)
    for col in pbp.columns:
        assert out[col].to_list() == pbp[col].to_list(), col
    assert out["pptReplayUrl"].null_count() == out.height


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda df: df.with_columns(newField=pl.lit("x")), r"not in the schema: newField \(String\)"),
        (lambda df: df.drop("xg"), "missing: xg"),
        (lambda df: df.with_columns(pl.col("game_id").cast(pl.Int32)), "game_id is Int32, not Int64"),
        (lambda df: df.with_columns(pl.col("season").cast(pl.Int64)), "season is Int64, not String"),
    ],
)
def test_any_other_difference_stops_the_build_before_a_file_is_written(
    finals: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change, message: str
) -> None:
    def drifted(*args, **kwargs):
        season = build_season_from_dir(*args, **kwargs)
        return season | {"pbp": change(season["pbp"])}

    monkeypatch.setattr(season_module, "build_season_from_dir", drifted)
    monkeypatch.setenv("NHL_PBP_IN_GAME_WP", "0")
    with pytest.raises(PbpSchemaError, match=message):
        _build(finals, tmp_path, 2027)
    assert not list(tmp_path.rglob("*.*"))


def test_win_probability_columns_may_only_be_left_out_on_purpose(finals: Path, tmp_path: Path, monkeypatch) -> None:
    pbp = build_season_from_dir(finals, season_end_year=2027)["pbp"]
    with pytest.raises(PbpSchemaError, match="missing: home_win_prob; missing: away_win_prob"):
        conform_pbp(pbp)
    monkeypatch.setenv("NHL_PBP_IN_GAME_WP", "0")
    _build(finals, tmp_path, 2027)
    assert pl.read_parquet(tmp_path / FULL.format(2027)).columns == [c for c in PBP_SCHEMA if c not in IN_GAME_WP]


def test_exempt_columns_are_real() -> None:
    assert IN_GAME_WP == set(WP_COLUMNS) and OPTIONAL < set(PBP_SCHEMA)
