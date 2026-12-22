"""``scripts/daily_nhl_python_processor.sh``: which stages run after a compile that failed or worked.

The script runs unmodified in a throwaway clone with its own bare origin; only the Python interpreter
is replaced, by a stub that records the module it was asked for.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/daily_nhl_python_processor.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not (shutil.which("bash") and shutil.which("git")), reason="needs bash and git"
)

STUB = """#!/usr/bin/env bash
echo "$2" >> "$STAGE_LOG"
[ "$2" = "$FAIL_STAGE" ] && exit 3
exit 0
"""


def _run(tmp_path: Path, fail_stage: str) -> tuple[int, list[str]]:
    repo, origin, stub, log = (tmp_path / n for n in ("repo", "origin.git", "stub", "stages"))
    for d in (repo / "scripts", repo / "python", repo / "nhl", tmp_path / "final"):
        d.mkdir(parents=True)
    shutil.copy(REPO / SCRIPT, repo / SCRIPT)
    (repo / "nhl" / "keep").write_text("x")
    stub.write_text(STUB)
    stub.chmod(0o755)
    log.touch()

    def git(*args: str) -> None:
        ident = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        subprocess.run(["git", *ident, *args], cwd=repo, check=True, capture_output=True)

    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git("init", "-q", "-b", "main")
    git("config", "commit.gpgsign", "false")
    git("add", "nhl", "scripts")
    git("commit", "-q", "-m", "init")
    git("remote", "add", "origin", str(origin))
    git("push", "-q", "-u", "origin", "main")
    env = os.environ | {
        "NHL_PYBIN": str(stub),
        "NHL_RAW_FINAL_DIR": str(tmp_path / "final"),
        "STAGE_LOG": str(log),
        "FAIL_STAGE": fail_stage,
    }
    # a season number no real run uses: the script keeps its exit codes in /tmp by season
    run = subprocess.run(["bash", SCRIPT, "-s", "1901", "-e", "1901"], cwd=repo, env=env, capture_output=True)
    return run.returncode, log.read_text().split()


COMPILE, PREGAME, PUBLISH = "nhl_data_build.season", "nhl_data_build.pregame", "nhl_data_19_publish"


def test_a_failed_compile_publishes_nothing(tmp_path):
    rc, stages = _run(tmp_path, COMPILE)
    assert rc != 0 and stages == [COMPILE]


def test_a_good_compile_runs_every_stage(tmp_path):
    rc, stages = _run(tmp_path, "none")
    assert rc == 0 and stages == [COMPILE, PREGAME, PUBLISH]


def test_a_failed_pregame_still_publishes_and_fails_the_run(tmp_path):
    rc, stages = _run(tmp_path, PREGAME)
    assert rc != 0 and stages == [COMPILE, PREGAME, PUBLISH]
