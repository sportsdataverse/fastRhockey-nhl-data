"""R twin parity: ``R/nhl_text_repair.R`` and ``nhl_data_build.mojibake`` repair the same strings.

Both run on ``fixtures/mojibake_strings.json`` (real shiftcharts strings, see ``fixtures/MOJIBAKE.md``) and
on the edge cases of ``test_mojibake.py``. A second test holds the R build to one repair per saved table.
Skipped where ``Rscript`` with fastRhockey and arrow is absent.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import polars as pl
import pytest
from nhl_data_build.mojibake import fix_mojibake_frame

REPO = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((REPO / "tests" / "fixtures" / "mojibake_strings.json").read_text(encoding="utf-8"))
RSCRIPT = shutil.which("Rscript")

# The branches the captured strings do not reach: cp1252 bytes, triple encoding, a round trip to another
# script, curly punctuation, trailing and repeated spaces, empty and missing.
EDGE = [
    "PastrÅˆÃ¡k",
    "KuÄ\x8dera",
    "Montréal".encode().decode("latin-1").encode().decode("latin-1"),
    "CAFÉ’S",
    "PEÑ’S Montréal",
    "O’Reilly".encode().decode("cp1252"),
    "Tim Stützle " + "O’Reilly".encode().decode("cp1252"),
    "Tim Stützle ",
    "Tim  Stützle  MerilÃ¤inen ",
    "Zibanejad",
    "",
    None,
]


def _r_ready() -> bool:
    if RSCRIPT is None:
        return False
    probe = (
        "quit(status = !(requireNamespace('arrow', quietly = TRUE) && requireNamespace('glue', quietly = TRUE)"
        " && requireNamespace('jsonlite', quietly = TRUE) && requireNamespace('fastRhockey', quietly = TRUE)"
        " && exists('.fix_mojibake', asNamespace('fastRhockey'))))"
    )
    return subprocess.run([RSCRIPT, "-e", probe], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _r_ready(), reason="Rscript with fastRhockey and arrow not available")


def _frame() -> pl.DataFrame:
    broken, correct = FIXTURE["broken"], FIXTURE["correct"]
    # a compiled pbp line-change description, whose cells mix correct and broken names
    change = [f"ON: {correct[i % len(correct)]}; OFF: {b}" for i, b in enumerate(broken)]
    text = [*broken, *correct, *change, *EDGE]
    return pl.DataFrame({"text": text, "row": range(len(text))})


def _rscript(tmp_path: Path, code: str, *args: Path) -> str:
    script = tmp_path / "run.R"
    script.write_text(code, encoding="utf-8")
    run = subprocess.run([RSCRIPT, str(script), *map(str, args)], cwd=REPO, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return run.stdout


def test_r_twin_repairs_the_same_strings(tmp_path):
    df = _frame()
    src, dst = tmp_path / "in.parquet", tmp_path / "out.parquet"
    df.write_parquet(src)
    _rscript(
        tmp_path,
        "source('R/nhl_text_repair.R'); a <- commandArgs(TRUE)\n"
        "arrow::write_parquet(repair_text_cols(as.data.frame(arrow::read_parquet(a[1]))), a[2])\n",
        src,
        dst,
    )
    got, want = pl.read_parquet(dst), fix_mojibake_frame(df)
    differ = got["text"].ne_missing(want["text"])
    assert not differ.any(), list(zip(df.filter(differ)["text"], got.filter(differ)["text"]))[:5]
    assert got["row"].to_list() == df["row"].to_list()
    n = len(FIXTURE["broken"])
    assert (got["text"][:n] != df["text"][:n]).all()
    assert got["text"][n : n + len(FIXTURE["correct"])].to_list() == FIXTURE["correct"]
    assert fix_mojibake_frame(want).equals(want)  # one pass is enough


def test_r_build_repairs_a_saved_table_once(tmp_path):
    src, out = tmp_path / "in.parquet", tmp_path / "out"
    _frame().write_parquet(src)
    # nhl_data_creation.R publishes when run, so evaluate only the two functions under test
    calls = _rscript(
        tmp_path,
        "library(glue); source('R/nhl_text_repair.R'); a <- commandArgs(TRUE)\n"
        "for (e in parse('R/nhl_data_creation.R', encoding = 'UTF-8')) {\n"
        "  if (is.call(e) && identical(e[[1]], as.name('<-')) &&\n"
        "    as.character(e[[2]])[1] %in% c('.save_dataset', '.flatten_struct_cols')) eval(e)\n"
        "}\n"
        "calls <- 0L; once <- repair_text_cols\n"
        "repair_text_cols <- function(df) { calls <<- calls + 1L; once(df) }\n"
        "flat <- .flatten_struct_cols(as.data.frame(arrow::read_parquet(a[1])))\n"
        ".save_dataset(flat, a[2], 'pbp', 2025)\n"
        "rds <- readRDS(file.path(a[2], 'rds', 'pbp_2025.rds'))\n"
        "pq <- as.data.frame(arrow::read_parquet(file.path(a[2], 'parquet', 'pbp_2025.parquet')))\n"
        "stopifnot(identical(rds$text, pq$text), identical(rds$text, flat$text))\n"
        "cat(calls)\n",
        src,
        out,
    )
    assert calls == "1"
    got = pl.read_parquet(out / "parquet" / "pbp_2025.parquet")
    assert got["text"].to_list() == fix_mojibake_frame(_frame())["text"].to_list()
