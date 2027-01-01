"""Publish mapping + dry-run (no network) — every dataset maps to an nhl_* release tag."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import polars as pl
import pytest
from nhl_data_build import publish
from nhl_data_build.config import DATASETS
from nhl_data_build.publish import _PUBLISH, publish_season


def test_publish_covers_all_datasets() -> None:
    keys = {key for _prefix, _tag, key in _PUBLISH}
    assert {k for k, _f, _p, _t, _d in DATASETS} <= keys  # every registry dataset
    assert {"pbp_lite", "player_box", "rosters"} <= keys  # + the derived ones
    assert all(tag.startswith("nhl_") for _p, tag, _k in _PUBLISH)


def test_publish_season_dry_run(tmp_path: Path) -> None:
    for prefix, key in (("skater_box", "skater_box"), ("play_by_play_lite", "pbp_lite")):
        d = tmp_path / key / "parquet"
        d.mkdir(parents=True)
        pl.DataFrame({"x": [1]}).write_parquet(d / f"{prefix}_2025.parquet")
    done = publish_season(tmp_path, 2025, dry_run=True)
    tags = {t for t, _name in done}
    assert "nhl_skater_boxscores" in tags
    assert "nhl_pbp_lite" in tags


def _digest(p: Path) -> str:
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()


def _season(tmp_path: Path, rds: bytes = b"rds") -> tuple[str, list[Path]]:
    prefix, tag, key = _PUBLISH[0]
    files = []
    for sub, data in (("parquet", b"pq"), ("rds", rds), ("csv", b"csv")):
        f = tmp_path / key / sub / f"{prefix}_2025.{sub}"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        files.append(f)
    return tag, files


def _mock_gh(monkeypatch, listing: dict[str, str] | None) -> list[list[str]]:
    """Fake gh: `api releases/tags` answers *listing* (None = 404); records every call."""
    calls: list[list[str]] = []

    def gh(args: list[str]) -> str:
        calls.append(args)
        if args[0] == "api":
            if listing is None:
                raise subprocess.CalledProcessError(1, "gh", stderr="gh: Not Found (HTTP 404)")
            return "".join(f"{n}\t{d}\n" for n, d in listing.items())
        return ""

    monkeypatch.setattr(publish, "_gh", gh)
    return calls


def _uploaded(calls: list[list[str]]) -> list[str]:
    return [Path(c[3]).name for c in calls if c[:2] == ["release", "upload"]]


def test_unchanged_parquet_skips_the_whole_dataset_even_when_rds_restamped(tmp_path, monkeypatch):
    tag, (pq, rds, csv) = _season(tmp_path)
    listing = {pq.name: _digest(pq), rds.name: "sha256:old-timestamp", csv.name: _digest(csv)}
    calls = _mock_gh(monkeypatch, listing)
    assert publish_season(tmp_path, 2025) == []
    assert [c[0] for c in calls] == ["api"]  # one listing, no upload, no stamp


def test_changed_parquet_uploads_changed_files_parquet_last_then_stamps(tmp_path, monkeypatch):
    tag, (pq, rds, csv) = _season(tmp_path)
    listing = {pq.name: "sha256:stale", rds.name: "sha256:stale", csv.name: _digest(csv)}
    calls = _mock_gh(monkeypatch, listing)
    done = publish_season(tmp_path, 2025)
    names = _uploaded(calls)
    assert names[:2] == [rds.name, pq.name]  # csv unchanged -> skipped
    assert names[2:] == ["timestamp.txt", "timestamp.json", "package_function.txt", "package_function.json"]
    assert done == [(tag, rds.name), (tag, pq.name)]


def test_missing_sibling_is_uploaded_even_when_parquet_matches(tmp_path, monkeypatch):
    _tag, (pq, rds, csv) = _season(tmp_path)
    calls = _mock_gh(monkeypatch, {pq.name: _digest(pq), csv.name: _digest(csv)})
    publish_season(tmp_path, 2025)
    assert _uploaded(calls)[:2] == [rds.name, pq.name]


def test_missing_release_is_created(tmp_path, monkeypatch):
    tag, _files = _season(tmp_path)
    calls = _mock_gh(monkeypatch, None)
    publish_season(tmp_path, 2025)
    assert ["release", "create", tag] == calls[1][:3]
    assert len(_uploaded(calls)) == 3 + 4


def test_listing_failure_other_than_404_raises(tmp_path, monkeypatch):
    _season(tmp_path)

    def gh(args: list[str]) -> str:
        raise subprocess.CalledProcessError(1, "gh", stderr="API rate limit exceeded (HTTP 403)")

    monkeypatch.setattr(publish, "_gh", gh)
    with pytest.raises(subprocess.CalledProcessError):
        publish_season(tmp_path, 2025)


def test_a_rate_limit_whose_ids_hold_404_is_not_a_missing_release(monkeypatch):
    import subprocess

    import pytest
    from nhl_data_build import publish as mod

    err = "gh: API rate limit exceeded for user ID 14043. (HTTP 403)"

    def run(args, **kwargs):
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(1, args, "", err)
        return subprocess.CompletedProcess(args, 1, "", err)

    monkeypatch.setattr(mod.subprocess, "run", run)
    with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
        mod._release_digests("t", "o/r")


_LIMIT = "HTTP 403: API rate limit exceeded for user ID 1. (https://api.github.com/repos/r/r/releases/tags/t)"


def _quota_gh(monkeypatch, *, reset_in: float, refusals: int, stderr: str = _LIMIT) -> tuple[list[list[str]], list]:
    """Fake the gh process: the first *refusals* calls fail with *stderr*, on a clock only sleep moves."""
    clock, calls, slept = [1_000_000.0], [], []

    def run(cmd: list[str], **kw):
        if cmd[:3] == ["gh", "api", "rate_limit"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{int(1_000_000 + reset_in)}\n", stderr="")
        calls.append(cmd)
        if len(calls) <= refusals:
            raise subprocess.CalledProcessError(1, cmd, stderr=stderr)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(publish.subprocess, "run", run)
    monkeypatch.setattr(publish.time, "time", lambda: clock[0])
    monkeypatch.setattr(publish.time, "sleep", sleep)
    return calls, slept


def test_gh_waits_for_the_quota_reset_and_runs_the_call_again(monkeypatch) -> None:
    monkeypatch.setenv("GH_RATE_LIMIT_WAIT_MINUTES", "65")
    calls, slept = _quota_gh(monkeypatch, reset_in=1200, refusals=1)
    assert publish._gh(["release", "upload", "t", "f"]) == "ok"
    assert calls == [["gh", "release", "upload", "t", "f"]] * 2
    assert slept == [1205]


@pytest.mark.parametrize(
    ("minutes", "reset_in", "stderr"),
    [
        (None, 1200, _LIMIT),  # off by default: the nightly job fails at once, as before
        ("10", 1200, _LIMIT),  # the reset is past what the job may wait
        ("65", 1200, "HTTP 403: Resource not accessible by personal access token"),  # not a quota refusal
    ],
)
def test_gh_fails_at_once_when_waiting_cannot_help(monkeypatch, minutes, reset_in, stderr) -> None:
    monkeypatch.delenv("GH_RATE_LIMIT_WAIT_MINUTES", raising=False)
    if minutes:
        monkeypatch.setenv("GH_RATE_LIMIT_WAIT_MINUTES", minutes)
    calls, slept = _quota_gh(monkeypatch, reset_in=reset_in, refusals=9, stderr=stderr)
    with pytest.raises(subprocess.CalledProcessError):
        publish._gh(["release", "upload", "t", "f"])
    assert (len(calls), slept) == (1, [])


def test_gh_stops_waiting_at_its_limit(monkeypatch) -> None:
    monkeypatch.setenv("GH_RATE_LIMIT_WAIT_MINUTES", "65")
    calls, slept = _quota_gh(monkeypatch, reset_in=1200, refusals=10_000)
    with pytest.raises(subprocess.CalledProcessError):
        publish._gh(["release", "upload", "t", "f"])
    assert sum(slept) <= 65 * 60


_UPLOAD = ["release", "upload", "t", "d/f.csv", "--repo", "o/r", "--clobber"]


class _GitHub:
    """Answers ``gh`` from a list of upload errors (None = it landed) and the release's assets.

    ``stuck`` holds the unfinished ones: as on GitHub, an upload of such a name is a 422.
    """

    def __init__(self, monkeypatch, errors, stuck=(), done=()):
        self.errors, self.stuck, self.done = iter(errors), dict(stuck), dict(done)
        self.asked, self.slept = [], []
        monkeypatch.setattr(publish.subprocess, "run", self.run)
        monkeypatch.setattr(publish.time, "sleep", self.slept.append)

    def run(self, cmd, **_kwargs):
        out = ""
        if cmd[1] == "release":
            self.asked.append(cmd)
            taken = Path(cmd[4]).name in self.stuck.values() and "HTTP 422: Validation Failed"
            if error := taken or next(self.errors):
                raise subprocess.CalledProcessError(1, cmd, "", error)
        elif "DELETE" in cmd:
            del self.stuck[cmd[-1].rsplit("/", 1)[1]]
        elif "--paginate" in cmd:
            out = "".join(f"{i}\tstarter\tnull\t{n}\n" for i, n in self.stuck.items())
            out += "".join(f"9\tuploaded\tsha256:{d}\t{n}\n" for n, d in self.done.items())
        else:
            out = "357060675\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")


@pytest.mark.parametrize(
    ("args", "error", "tries"),
    [
        (_UPLOAD, "HTTP 500 (https://api.github.com/repos/o/r/releases/assets/977485192)", 3),
        (_UPLOAD, "HTTP 422: Validation Failed", 1),
        (_UPLOAD, "HTTP 404: Not Found", 1),
        (["release", "create", "t", "--repo", "o/r"], "HTTP 502", 1),
    ],
)
def test_only_an_uploads_server_error_is_repeated(monkeypatch, args, error, tries) -> None:
    """--clobber deletes first: a 5xx in between leaves the file off its release."""
    gh = _GitHub(monkeypatch, [error] * 3)
    with pytest.raises(subprocess.CalledProcessError):
        publish._gh(args)
    assert gh.asked == [["gh", *args]] * tries
    assert gh.slept == list(publish._UPLOAD_RETRY_WAITS)[: tries - 1]


def test_an_upload_that_lands_on_the_second_try_counts(monkeypatch) -> None:
    gh = _GitHub(monkeypatch, ["HTTP 502", None])
    publish._gh(_UPLOAD)
    assert gh.asked == [["gh", *_UPLOAD]] * 2


@pytest.mark.parametrize("first", ["HTTP 502", "HTTP 422: Validation Failed"])
def test_a_half_uploaded_asset_is_cleared_before_the_repeat(monkeypatch, first) -> None:
    gh = _GitHub(monkeypatch, [None], stuck={"2": "g.csv"})
    answer, tries = gh.run, []

    def run(cmd, **kwargs):
        if cmd[1] == "release" and not tries.append(cmd) and len(tries) == 1:
            gh.stuck["1"] = "f.csv"  # dropped midway
            raise subprocess.CalledProcessError(1, cmd, "", first)
        return answer(cmd, **kwargs)

    monkeypatch.setattr(publish.subprocess, "run", run)
    publish._gh(_UPLOAD)
    assert gh.stuck == {"2": "g.csv"}  # another file's asset is not this upload's to delete
    assert len(tries) == 2 and gh.slept == [publish._UPLOAD_RETRY_WAITS[0]]


@pytest.mark.parametrize(("same", "tries"), [(True, 1), (False, 2)])
def test_a_file_github_took_despite_the_5xx_is_not_sent_again(monkeypatch, tmp_path, same, tries) -> None:
    f = tmp_path / "f.csv"
    f.write_text("a")
    digest = hashlib.sha256(b"a" if same else b"old").hexdigest()
    gh = _GitHub(monkeypatch, ["HTTP 502", None], done={"f.csv": digest})
    publish._gh(["release", "upload", "t", str(f), "--repo", "o/r", "--clobber"])
    assert len(gh.asked) == tries
