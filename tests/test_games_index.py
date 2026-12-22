"""The all-season schedule and games index: R's shape and rows on real seasons, refusal of a
short or wrong table, and the publish step."""

from __future__ import annotations

import gzip
import shutil
import struct
from pathlib import Path

import nhl_data_19_publish
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from nhl_data_build import games_index, publish
from nhl_data_build.games_index import INDEX, MASTER, build_master, write_games_index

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


def test_rds_carries_the_games_and_the_fastRhockey_stamp(nhl_dir) -> None:
    write_games_index(nhl_dir)
    blob = gzip.decompress((nhl_dir / f"{INDEX}.rds").read_bytes())
    for token in (b"fastRhockey_data", b"fastRhockey_timestamp", b"NHL games available in fastRhockey data repo"):
        assert token in blob
    ids = pl.read_parquet(nhl_dir / f"{INDEX}.parquet")["game_id"].to_list()
    assert struct.pack(f">{len(ids)}i", *ids) in blob  # the whole game_id column, as R integers


def test_a_new_schedule_column_is_null_in_older_seasons(nhl_dir) -> None:
    path = nhl_dir / "schedules" / "parquet" / "nhl_schedule_2027.parquet"
    t = pq.read_table(path)
    pq.write_table(t.append_column("neutral", pa.array([True] * t.num_rows)), path)
    got = build_master(nhl_dir).group_by("season").agg(pl.col("neutral").null_count()).sort("season")
    assert got.rows() == [(2026, 1394), (2027, 0)]


@pytest.mark.parametrize("problem", ["missing season", "wrong season", "duplicate game", "no files"])
def test_a_short_or_wrong_table_is_never_uploaded(nhl_dir, monkeypatch, capsys, problem) -> None:
    write_games_index(nhl_dir)  # a good earlier build is on disk, as on the droplet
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

    calls = _gh(monkeypatch)
    monkeypatch.setattr(publish, "publish_season", lambda *a, **k: [])
    assert nhl_data_19_publish.main(["-s", "2027", "--out-dir", str(nhl_dir)]) == 1
    assert "::error::NHL games index not published" in capsys.readouterr().out
    assert calls == []


def _gh(monkeypatch, listing: str = "", published: Path | None = None) -> list[list[str]]:
    """Record gh calls; the release lists *listing* and serves *published* as its index parquet."""
    calls: list[list[str]] = []

    def gh(args: list[str]) -> str:
        if args[:2] == ["release", "download"]:
            shutil.copy(published, Path(args[args.index("--dir") + 1]) / f"{INDEX}.parquet")
        elif args[0] != "api":
            calls.append(args)
        return listing if args[0] == "api" else ""

    monkeypatch.setattr(publish, "_gh", gh)
    monkeypatch.setattr(publish, "upload_release_sidecars", lambda tag, **k: calls.append(["stamp", tag]))
    return calls


def test_publish_stage_builds_and_uploads_both_files_parquet_last(nhl_dir, monkeypatch) -> None:
    calls = _gh(monkeypatch)
    monkeypatch.setattr(publish, "publish_season", lambda *a, **k: [])
    assert nhl_data_19_publish.main(["-s", "2027", "--out-dir", str(nhl_dir)]) == 0
    names = [Path(c[3]).name for c in calls if c[:2] == ["release", "upload"]]
    assert names == [f"{n}.{ext}" for n in (MASTER, INDEX) for ext in ("rds", "csv", "parquet")]
    assert {c[2] for c in calls if c[:2] == ["release", "upload"]} == {"nhl_schedules"}
    assert calls.count(["stamp", "nhl_schedules"]) == 2


def test_publish_skips_an_unchanged_index(nhl_dir, monkeypatch) -> None:
    write_games_index(nhl_dir)
    listing = "".join(
        f"{n}.{ext}\t{publish._sha256(nhl_dir / f'{n}.{ext}')}\n"
        for n in (MASTER, INDEX)
        for ext in ("rds", "csv", "parquet")
    )
    calls = _gh(monkeypatch, listing, nhl_dir / f"{INDEX}.parquet")
    assert publish.publish_games_index(nhl_dir) == []  # rebuilt: same data, new rds timestamp
    assert calls == []


def test_an_index_that_lost_published_games_is_refused(nhl_dir, monkeypatch) -> None:
    listing = f"{INDEX}.parquet\tsha256:old\n"
    # the release holds the R-written file of 2026 (its glue metadata panics polars)
    calls = _gh(monkeypatch, listing, FIX / "r_games_in_data_repo_2026.parquet")
    path = nhl_dir / "schedules" / "parquet" / "nhl_schedule_2026.parquet"
    good = pq.read_table(path)
    i = good.schema.get_field_index("PBP")
    pq.write_table(good.set_column(i, "PBP", pa.array([False] * 6 + [True] * (good.num_rows - 6))), path)
    with pytest.raises(ValueError, match="6 games on the release are missing"):
        publish.publish_games_index(nhl_dir)
    assert calls == []
    pq.write_table(good.set_column(i, "PBP", pa.array([False] * 5 + [True] * (good.num_rows - 5))), path)
    assert len(publish.publish_games_index(nhl_dir)) == 6
