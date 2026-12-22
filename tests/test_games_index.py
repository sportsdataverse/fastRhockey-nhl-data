"""The all-season schedule and games index: R's shape and rows on real seasons, refusal of a
short or wrong table, and the publish step."""

from __future__ import annotations

import shutil
from pathlib import Path

import nhl_data_19_publish
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from nhl_data_build import games_index, publish, season
from nhl_data_build.games_index import INDEX, MASTER, build_master, refresh_games_index, write_games_index

FIX = Path(__file__).parent / "fixtures" / "games_index"


@pytest.fixture
def nhl_dir(tmp_path, monkeypatch) -> Path:
    """A committed tree of the two real seasons (the full run starts at 2010)."""
    monkeypatch.setattr(games_index, "FIRST_SEASON", 2026)
    (d := tmp_path / "nhl" / "schedules" / "parquet").mkdir(parents=True)
    for year in (2026, 2027):
        shutil.copy(FIX / f"nhl_schedule_{year}.parquet", d)
    return tmp_path / "nhl"


def test_index_matches_the_r_build(nhl_dir) -> None:
    assert write_games_index(nhl_dir) == {MASTER: 1394 + 1344, INDEX: 1394 + 584}

    r = pq.read_table(FIX / "r_games_in_data_repo_2026.parquet")
    got = pq.read_table(nhl_dir / f"{INDEX}.parquet")
    assert [(f.name, f.type) for f in got.schema] == [(f.name, f.type) for f in r.schema]
    mine = [row for row in got.to_pylist() if row["season"] == 2026]
    assert sorted(mine, key=lambda x: x["game_id"]) == sorted(r.to_pylist(), key=lambda x: x["game_id"])


def test_files_read_back_in_order_and_agree(nhl_dir) -> None:
    write_games_index(nhl_dir)
    for name in (MASTER, INDEX):
        df = pl.read_parquet(nhl_dir / f"{name}.parquet")  # the R-written file panics polars here
        keys = df.select("game_date", "game_id").rows()
        assert keys == sorted(sorted(keys, key=lambda k: k[1]), key=lambda k: k[0], reverse=True)
        assert pl.read_csv(nhl_dir / f"{name}.csv")["game_id"].to_list() == df["game_id"].to_list()
    index = pl.read_parquet(nhl_dir / f"{INDEX}.parquet")
    assert index["PBP"].all() and index["season"].max() == 2027


def test_rds_reads_back_with_its_type(nhl_dir) -> None:
    pyreadr = pytest.importorskip("pyreadr")
    write_games_index(nhl_dir)
    df = pyreadr.read_r(str(nhl_dir / f"{INDEX}.rds"))[None]
    assert len(df) == 1394 + 584 and df["game_id"].is_unique


@pytest.mark.parametrize("problem", ["missing season", "wrong season", "duplicate game", "no files"])
def test_a_short_or_wrong_table_is_never_written(nhl_dir, monkeypatch, capsys, problem) -> None:
    write_games_index(nhl_dir)
    before = (nhl_dir / f"{INDEX}.parquet").read_bytes()
    d = nhl_dir / "schedules" / "parquet"
    if problem == "missing season":
        monkeypatch.setattr(games_index, "FIRST_SEASON", 2025)
    elif problem == "wrong season":  # the R build's 2015 file held 2015-16
        (d / "nhl_schedule_2027.parquet").rename(d / "nhl_schedule_2026.parquet")
    elif problem == "duplicate game":
        t = pq.read_table(d / "nhl_schedule_2026.parquet")
        pq.write_table(pa.concat_tables([t, t.slice(0, 1)]), d / "nhl_schedule_2026.parquet")
    else:
        for f in d.iterdir():
            f.unlink()

    with pytest.raises((FileNotFoundError, ValueError)):
        build_master(nhl_dir)
    assert refresh_games_index(nhl_dir) is False
    assert "::error::NHL games index not rebuilt" in capsys.readouterr().out
    assert (nhl_dir / f"{INDEX}.parquet").read_bytes() == before


def test_the_season_compile_rebuilds_the_index_but_a_families_run_does_not(tmp_path, monkeypatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(season, "build_season_from_dir", lambda *a, **k: {})
    monkeypatch.setattr(games_index, "refresh_games_index", lambda d: seen.append(d) or True)
    monkeypatch.setattr("nhl_data_build.schedule.build_and_write_schedule", lambda *a, **k: 0)
    args = ["-s", "2026", "-e", "2027", "--final-dir", str(tmp_path), "--out-dir", str(tmp_path / "o")]
    assert season.main([*args, "--families", "scoring"]) == 0
    assert seen == []
    assert season.main(args) == 0
    assert seen == [str(tmp_path / "o")]  # once, after the last season


def _gh(monkeypatch, listing: str) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(publish, "_gh", lambda args: calls.append(args) or (listing if args[0] == "api" else ""))
    monkeypatch.setattr(publish, "upload_release_sidecars", lambda tag, **k: calls.append(["stamp", tag]))
    return calls


def test_publish_stage_uploads_both_files_parquet_last(nhl_dir, monkeypatch) -> None:
    write_games_index(nhl_dir)
    calls = _gh(monkeypatch, "")
    monkeypatch.setattr(publish, "publish_season", lambda *a, **k: [])
    assert nhl_data_19_publish.main(["-s", "2027", "--out-dir", str(nhl_dir)]) == 0
    names = [Path(c[3]).name for c in calls if c[:2] == ["release", "upload"]]
    assert names == [f"{n}.{ext}" for n in (MASTER, INDEX) for ext in ("rds", "csv", "parquet")]
    assert {c[2] for c in calls if c[:2] == ["release", "upload"]} == {"nhl_schedules"}
    assert calls.count(["stamp", "nhl_schedules"]) == 2


def test_publish_skips_an_unchanged_or_unbuilt_index(nhl_dir, monkeypatch) -> None:
    write_games_index(nhl_dir)
    listing = "".join(
        f"{n}.{ext}\tsha256:{publish._sha256(nhl_dir / f'{n}.{ext}').removeprefix('sha256:')}\n"
        for n in (MASTER, INDEX)
        for ext in ("rds", "csv", "parquet")
    )
    calls = _gh(monkeypatch, listing)
    write_games_index(nhl_dir)  # same data, new rds timestamp
    assert publish.publish_games_index(nhl_dir) == []
    for f in nhl_dir.glob(f"{INDEX}.[rc]*"):  # a lone parquet is a leftover, not a build
        f.unlink()
    _gh(monkeypatch, "")
    assert {n for _t, n in publish.publish_games_index(nhl_dir)} == {f"{MASTER}.{e}" for e in ("rds", "csv", "parquet")}
    assert not [c for c in calls if c[0] != "api"]
