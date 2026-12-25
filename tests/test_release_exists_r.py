"""``.release_exists`` in nhl_data_creation.R: only GitHub's 404 may read as a missing release.

At the request limit ``gh release view`` says "release not found" of a release that exists, and the
script then skipped the upload without an error. Skipped where ``Rscript`` is absent.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "R" / "nhl_data_creation.R"
RSCRIPT = shutil.which("Rscript")


@pytest.mark.skipif(RSCRIPT is None, reason="Rscript not installed")
@pytest.mark.parametrize(
    "status, printed, want",
    [
        (0, "", "TRUE"),
        (1, "gh: Not Found (HTTP 404)", "FALSE"),
        (1, "gh: API rate limit exceeded (HTTP 403)", "STOP"),
        (1, "release not found", "STOP"),
        (1, "gh: HTTP 502", "STOP"),
    ],
)
def test_release_exists(tmp_path, status, printed, want):
    text = SCRIPT.read_text(encoding="utf-8")
    code = re.search(r"^\.release_cache <- .*?(?=^\.upload_to_release <- )", text, re.M | re.S)[0]
    fake = f"system2 <- function(...) structure('{printed}', status = {status}L)\n"
    ask = "cat(tryCatch(.release_exists('t'), error = function(e) 'STOP'))\n"
    path = tmp_path / "ask.R"
    path.write_text(fake + code + ask, encoding="utf-8")
    out = subprocess.run([RSCRIPT, "--vanilla", str(path)], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == want


@pytest.mark.skipif(RSCRIPT is None, reason="Rscript not installed")
def test_an_unanswered_lookup_stops_the_run_before_any_season(tmp_path):
    text = SCRIPT.read_text(encoding="utf-8")
    code = re.search(r"^\.release_cache <- .*?(?=^\.upload_to_release <- )", text, re.M | re.S)[0]
    ahead = re.search(r"^for \(tag in unique.*?^}\n(?=\ninvisible\(purrr::map\(years_vec)", text, re.M | re.S)[0]
    path = tmp_path / "ahead.R"
    fake = "DATASETS <- list(release_tag = 'a')\nsystem2 <- function(...) structure('HTTP 502', status = 1L)\n"
    path.write_text(fake + code + ahead + "cat('season loop')\n", encoding="utf-8")
    out = subprocess.run([RSCRIPT, "--vanilla", str(path)], capture_output=True, text=True)
    assert out.returncode != 0 and "season loop" not in out.stdout and "could not check release" in out.stderr


def test_every_uploaded_tag_is_looked_up_ahead():
    text = SCRIPT.read_text(encoding="utf-8")
    ahead = re.search(r"^for \(tag in unique\((.*?)\)\) \{", text, re.M)[1]
    calls = re.findall(r"\.upload_to_release\(\s*\w+,\s*(?:glue\()?\"[^\"]+\"\)?,\s*(\S+?),", text)
    assert len(calls) >= 5
    assert [t for t in calls if t != "rtag" and t not in ahead] == []
