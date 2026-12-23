"""R twin parity: ``R/nhl_in_game_wp.R`` and ``nhl_data_build.in_game_wp`` on a real game's play-by-play.

Both score ``fixtures/oracle_pbp_2024020001.parquet``, plus the same plays relabelled as a shootout and
with a null score, the two states that take their own branch. Skipped where ``Rscript`` with fastRhockey and
arrow is absent.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import polars as pl
import pytest
from nhl_data_build.in_game_wp import WP_COLUMNS, add_in_game_wp

REPO = Path(__file__).resolve().parents[1]
RSCRIPT = shutil.which("Rscript")


def _r_ready() -> bool:
    if RSCRIPT is None:
        return False
    probe = (
        "quit(status = !(requireNamespace('arrow', quietly = TRUE) && requireNamespace('fastRhockey', quietly = TRUE)"
        " && exists('.nhl_gs_win_prob', asNamespace('fastRhockey'))))"
    )
    return subprocess.run([RSCRIPT, "-e", probe], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _r_ready(), reason="Rscript with fastRhockey and arrow not available")


def test_r_twin_writes_the_same_columns(tmp_path):
    game = pl.read_parquet(REPO / "tests" / "fixtures" / "oracle_pbp_2024020001.parquet").drop(WP_COLUMNS, strict=False)
    shootout = game.head(5).with_columns(pl.lit("SHOOTOUT").alias("period_type"), pl.lit(5).alias("period"))
    unknown = game.head(5).with_columns(pl.lit(None, dtype=game.schema["home_score"]).alias("home_score"))
    pbp = pl.concat([game, shootout, unknown], how="vertical_relaxed")
    src, dst = tmp_path / "in.parquet", tmp_path / "out.parquet"
    pbp.write_parquet(src)
    code = (
        "source('R/nhl_in_game_wp.R'); a <- commandArgs(TRUE); "
        "arrow::write_parquet(add_in_game_wp(as.data.frame(arrow::read_parquet(a[1]))), a[2])"
    )
    run = subprocess.run([RSCRIPT, "-e", code, str(src), str(dst)], cwd=REPO, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    got, want = pl.read_parquet(dst), add_in_game_wp(pbp)
    assert got.columns == want.columns and got.height == want.height
    for col in WP_COLUMNS:
        assert got[col].is_null().to_list() == want[col].is_null().to_list()
        assert (got[col] - want[col]).abs().max() < 1e-12
    assert got["home_win_prob"].null_count() == 5
