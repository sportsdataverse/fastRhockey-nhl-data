"""AHL / ECHL / SPHL transactions: two views joined, rows kept once they scroll off, corrections applied."""

from __future__ import annotations

from datetime import date

import polars as pl
from nhl_data_build import minor_transactions as mt

TODAY = date(2027, 1, 2)


def _full(day: str, pid: int, detail: str = "Returned on loan from Calgary (NHL)") -> dict:
    return {
        "title": "Returned on Loan",
        "ttype_text": "ADD",
        "transaction_date": day,
        "transaction_time": "08:00:00",
        "timezone": "America/Edmonton",
        "player_id": str(pid),
        "response1": "Calgary (NHL)",
        "player_name": "Brayden Pachal (D)",
        "team_id": "444",
        "team_name": "Calgary Wranglers",
        "team_code": "CGY",
        "detail": detail,
    }


def _long(day: str, pid: int, detail: str = "Returned on loan from Calgary (NHL)") -> dict:
    return {
        "prop": {"player_name": {"playerLink": str(pid)}, "team_city": {"teamLink": "444"}},
        "row": {
            "transaction_date": day,
            "player_name": "Brayden Pachal (D)",
            "transaction_type": "ADD",
            "transaction": detail,
        },
    }


def _fetch(full: list, long: list):
    def fetch(league: str, feed: str):
        if league != "ahl":
            full_, long_ = [], []
        else:
            full_, long_ = full, long
        if feed == "modulekit":
            return {"SiteKit": {"Transactions": {"transactions": full_}}}
        return [{"sections": [{"data": long_}]}]

    return fetch


def _read(out) -> pl.DataFrame:
    return pl.read_parquet(mt._path(out, 2027, "parquet"))


def test_rows_stay_after_they_scroll_off_and_a_row_of_the_long_view_is_filled_later(tmp_path) -> None:
    a, b = _full("2027-01-01", 1), _long("2026-12-30", 2)
    written, failed = mt.run(tmp_path, TODAY, _fetch([a], [_long("2027-01-01", 1), b]))
    assert (list(written), failed) == ([2027], 0)
    df = _read(tmp_path)
    assert df.schema == pl.Schema(mt.SCHEMA)
    assert df["player_id"].to_list() == [2, 1]
    assert df["transaction_type"].to_list() == [None, "Returned on Loan"]
    assert df["team_name"].to_list() == ["Calgary Wranglers"] * 2
    assert df.row(0, named=True)["position"] == "D"

    assert mt.run(tmp_path, TODAY, _fetch([a], [b])) == ({}, 0)  # nothing new, nothing written
    mt.run(tmp_path, TODAY, _fetch([_full("2027-01-02", 3), _full("2026-12-30", 2)], []))
    df = _read(tmp_path)
    assert df["player_id"].to_list() == [2, 1, 3]  # player 1 was not served and stays
    assert df["transaction_type"].null_count() == 0


def test_a_corrected_date_replaces_the_row_and_the_typo_stays_in_its_season(tmp_path) -> None:
    other = _full("2026-12-30", 2)
    mt.run(tmp_path, TODAY, _fetch([_full("2027-12-31", 1), other], []))
    assert _read(tmp_path)["transaction_date"].to_list() == [date(2026, 12, 30), date(2027, 12, 31)]
    mt.run(tmp_path, TODAY, _fetch([_full("2026-12-31", 1), other], []))
    assert _read(tmp_path)["transaction_date"].to_list() == [date(2026, 12, 30), date(2026, 12, 31)]


def test_a_failed_league_keeps_its_rows_and_a_gap_is_reported(tmp_path, capsys) -> None:
    mt.run(tmp_path, TODAY, _fetch([_full("2026-12-30", 1)], []))
    assert mt.run(tmp_path, TODAY, lambda *a: 1 / 0) == ({}, 3)
    assert _read(tmp_path).height == 1
    mt.run(tmp_path, TODAY, _fetch([_full("2027-01-02", 9)], []))
    assert "some may have been missed" in capsys.readouterr().out
