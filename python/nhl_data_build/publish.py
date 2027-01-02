"""Publish season dataset parquets to the ``sportsdataverse-data`` ``nhl_*`` releases.

Port of ``nhl_data_creation.R``'s ``.upload_to_release`` — a thin ``gh release upload``
wrapper (Python's equivalent of ``sportsdataversedata::sportsdataverse_save``). Each
dataset's ``{prefix}_{season}.parquet`` is uploaded (``--clobber``) to its release tag;
the release must already exist on ``sportsdataverse-data`` (created once, like the R side).
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import polars as pl
import pyarrow.parquet as pq
from sportsdataverse.release import upload_release_sidecars

from nhl_data_build.config import DATASETS

_REPO = "sportsdataverse/sportsdataverse-data"

# (file_prefix, release_tag, dataset_key) for every published dataset incl. the derived ones.
_PUBLISH: list[tuple[str, str, str]] = [(prefix, tag, key) for key, _field, prefix, tag, _desc in DATASETS]
_PUBLISH += [
    ("play_by_play_lite", "nhl_pbp_lite", "pbp_lite"),
    ("player_box", "nhl_player_boxscores", "player_box"),
    ("rosters", "nhl_rosters", "rosters"),  # R STEP 4; dropped by the Python port until 2026-11-13
    ("nhl_schedule", "nhl_schedules", "schedules"),
    # not a final.json block: compiled from nhl-raw's nhl/pregame captures (nhl_data_build.pregame)
    ("nhl_pregame_snapshots", "nhl_pregame_snapshots", "pregame_snapshots"),
]


#: Release sidecar metadata. Every published tag carries package_function.txt/.json
#: naming the loader a consumer reads it through -- the half of R's
#: sportsdataverse_save() this module's port dropped. Each value is the exact
#: string the R producer already published to that tag (read back off the
#: release assets), so re-stamping from Python does not change what a consumer
#: sees. Spelled out rather than derived from the tag: these are consumer-facing
#: strings, and a future tag whose loader breaks the naming pattern would
#: otherwise ship a name that does not resolve.
PKG_FUNCTION: dict[str, str] = {
    "nhl_game_info": "fastRhockey::load_nhl_game_info()",
    "nhl_game_rosters": "fastRhockey::load_nhl_game_rosters()",
    "nhl_goalie_boxscores": "fastRhockey::load_nhl_goalie_boxscores()",
    "nhl_linescore": "fastRhockey::load_nhl_linescore()",
    "nhl_officials": "fastRhockey::load_nhl_officials()",
    "nhl_pbp_full": "fastRhockey::load_nhl_pbp_full()",
    "nhl_pbp_lite": "fastRhockey::load_nhl_pbp_lite()",
    "nhl_penalties": "fastRhockey::load_nhl_penalties()",
    "nhl_player_boxscores": "fastRhockey::load_nhl_player_boxscores()",
    "nhl_rosters": "fastRhockey::load_nhl_rosters()",
    "nhl_schedules": "fastRhockey::load_nhl_schedule()",
    "nhl_scoring": "fastRhockey::load_nhl_scoring()",
    "nhl_scratches": "fastRhockey::load_nhl_scratches()",
    "nhl_shifts": "fastRhockey::load_nhl_shifts()",
    "nhl_shootout": "fastRhockey::load_nhl_shootout()",
    "nhl_shots_by_period": "fastRhockey::load_nhl_shots_by_period()",
    "nhl_skater_boxscores": "fastRhockey::load_nhl_skater_boxscores()",
    "nhl_team_boxscores": "fastRhockey::load_nhl_team_boxscores()",
    "nhl_three_stars": "fastRhockey::load_nhl_three_stars()",
    # Published from the Python build only (the R twin compiles it but does not upload; no fastRhockey loader yet)
    "nhl_pregame_snapshots": "sportsdataverse.nhl.load_nhl_pregame_snapshots()",
    # AHL, ECHL, SPHL: nhl_data_build.minor_transactions, run by scripts/minor_transactions.sh
    "minor_hockey_transactions": "sportsdataverse.hockey.load_minor_hockey_transactions()",
}


def _rate_limit_wait(deadline: float) -> float | None:
    """Seconds until the token's hourly quota resets; ``None`` when that is past *deadline* or unknown.

    ``GET /rate_limit`` does not count against the quota, and answers while it is used up.
    """
    probe = subprocess.run(
        ["gh", "api", "rate_limit", "--jq", ".resources.core.reset"], capture_output=True, text=True, timeout=60
    )
    if probe.returncode or not probe.stdout.strip().isdigit():
        return None
    wait = max(int(probe.stdout) - time.time(), 0) + 5
    return wait if time.time() + wait <= deadline else None


#: Waits (seconds) before each repeat of a ``gh release upload`` that GitHub answered with a 5xx.
_UPLOAD_RETRY_WAITS = (5, 20)


def _after_failed_upload(tag: str, repo: str, path: Path) -> str:
    """What a failed upload of *path* left on *tag*: ``landed``, ``cleared`` or nothing (``""``).

    GitHub can answer a 5xx for a file it did take; the asset's digest then is this file's. An upload
    dropped midway leaves an asset in state ``starter``, which is deleted here: it downloads as a 404,
    the release object (and so ``--clobber``) does not list it, and every later upload of that name
    fails. Only the assets listing shows it. Each release has one publisher at a time (the workflows'
    concurrency groups), so the unfinished asset is this upload's.
    """

    def api(*args: str) -> str:
        return subprocess.run(
            ["gh", "api", *args], check=True, capture_output=True, text=True, timeout=120
        ).stdout

    unfinished = []
    try:
        rid = api(f"repos/{repo}/releases/tags/{tag}", "--jq", ".id").strip()
        listing = api(
            "--paginate",
            f"repos/{repo}/releases/{rid}/assets?per_page=100",
            "--jq",
            r'.[] | "\(.id)\t\(.state)\t\(.digest)\t\(.name)"',
        )
        for asset_id, state, digest, name in (ln.split("\t") for ln in listing.splitlines()):
            if name != path.name:
                continue
            if state != "uploaded":
                unfinished.append(asset_id)
            elif digest.removeprefix("sha256:") == _sha256(path).removeprefix("sha256:"):
                return "landed"
        for asset_id in unfinished:
            api("-X", "DELETE", f"repos/{repo}/releases/assets/{asset_id}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"WARNING: could not check {path.name}: {exc.stderr or exc}", file=sys.stderr)
        return ""
    return "cleared" if unfinished else ""


def _gh(args: list[str]) -> str:
    """Single ``gh`` chokepoint -- tests monkeypatch this to stay offline. Returns stdout.

    With ``GH_RATE_LIMIT_WAIT_MINUTES`` set, a call refused because the shared hourly quota is used up
    waits for the reset and runs again, for at most that long. Unset, it fails at once.

    A failed ``release upload`` runs up to three times: ``--clobber`` deletes the old asset first, so a
    failure in between leaves the file missing for users. It is repeated after a 5xx, or once a
    half-uploaded copy is cleared; any other error is final.
    """
    waits = list(_UPLOAD_RETRY_WAITS) if args[:2] == ["release", "upload"] else []
    deadline = time.time() + 60 * float(os.environ.get("GH_RATE_LIMIT_WAIT_MINUTES") or 0)
    while True:
        try:
            return subprocess.run(
                ["gh", *args],
                check=True,
                capture_output=True,
                text=True,
                timeout=600,  # fail fast instead of hanging the daily workflow on a stuck upload/auth prompt
            ).stdout
        except subprocess.CalledProcessError as exc:
            sys.stderr.write(exc.stderr or "")
            code = re.search(r"HTTP (5\d\d|422)", exc.stderr or "")  # 422: the name is taken
            if waits and code:
                left = _after_failed_upload(args[2], args[args.index("--repo") + 1], Path(args[3]))
                if left == "landed":
                    return ""
                if code[1] == "422" and left != "cleared":
                    raise
                time.sleep(waits.pop(0))
                continue
            if "API rate limit exceeded" not in (exc.stderr or "") or time.time() >= deadline:
                raise
            if (wait := _rate_limit_wait(deadline)) is None:
                raise
            print(f"GitHub request quota used up; waiting {wait / 60:.0f} min for the reset", flush=True)
            time.sleep(wait)


def _release_digests(tag: str, repo: str) -> dict[str, str] | None:
    """``{asset name: "sha256:<hex>"}`` for *tag* in ONE API call; ``None`` = no release.

    The release object embeds every asset with a GitHub-computed ``digest``, so one
    listing per tag replaces a per-file probe. The droplet shares one 5,000/h quota
    and the old upload-everything run cost ~500 requests per season.
    """
    try:
        out = _gh(["api", f"repos/{repo}/releases/tags/{tag}", "--jq", r'.assets[] | "\(.name)\t\(.digest)"'])
    except subprocess.CalledProcessError as exc:
        if "HTTP 404" in (exc.stderr or ""):
            return None  # first publish of this tag
        raise  # auth / rate limit must surface
    return dict(ln.split("\t", 1) for ln in (out or "").splitlines() if "\t" in ln)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()  # not hashlib.file_digest: requires-python is >=3.10
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def publish_file(path: Path, release_tag: str, *, repo: str = _REPO) -> None:
    """Upload one file to a release tag (``gh release upload --clobber``)."""
    _gh(["release", "upload", release_tag, str(path), "--repo", repo, "--clobber"])


def _publish_dataset(paths: list[Path], tag: str, *, repo: str, dry_run: bool) -> list[tuple[str, str]]:
    """Upload one dataset's changed files, *paths* ordered parquet last; see :func:`publish_season`."""
    if dry_run:
        for path in paths:
            print(f"[dry-run] {path.name} -> {repo}@{tag}")
        return [(tag, path.name) for path in paths]
    remote = _release_digests(tag, repo)
    if remote is None:
        _gh(["release", "create", tag, "--repo", repo, "--title", tag, "--notes", f"{tag} (fastRhockey-nhl-data)"])
        remote = {}
    parquet = paths[-1] if paths[-1].suffix == ".parquet" else None
    if parquet is not None and remote.get(parquet.name) == _sha256(parquet) and all(p.name in remote for p in paths):
        return []  # unchanged dataset: rds/csv are derived from this parquet
    done: list[tuple[str, str]] = []
    for path in paths:
        if path is not parquet and remote.get(path.name) == _sha256(path):
            continue
        publish_file(path, tag, repo=repo)
        done.append((tag, path.name))
    # stamp LAST so the timestamp describes a finished upload, and only when
    # something actually uploaded -- a stamp on a no-op run would claim data
    # moved when it did not
    if done:
        upload_release_sidecars(tag, runner=_gh, pkg_function=PKG_FUNCTION.get(tag), repo=repo)
    return done


def publish_season(
    out_dir: str | Path, season_year: int, *, repo: str = _REPO, dry_run: bool = False
) -> list[tuple[str, str]]:
    """Upload every changed ``{prefix}_{season_year}.{parquet,rds,csv}`` to its ``nhl_*`` release.

    All three released formats ship to the tag -- the release is the distribution
    channel (rds/csv are build artifacts, not committed to this repo). Returns the
    ``(tag, asset)`` pairs uploaded (all present files on a dry run).

    One release listing per tag; a file whose sha256 matches its asset is skipped.
    The rds embeds a write timestamp so it never matches itself: when the parquet
    matches and the rds/csv are already on the release, the whole dataset is
    skipped. The parquet uploads LAST, so a matching parquet means the previous
    upload of its siblings completed.
    """
    out = Path(out_dir)
    done: list[tuple[str, str]] = []
    for prefix, tag, key in _PUBLISH:
        paths = [
            p
            for sub in ("rds", "csv", "parquet")  # parquet last
            if (p := out / key / sub / f"{prefix}_{season_year}.{sub}").exists()
        ]
        if paths:
            done += _publish_dataset(paths, tag, repo=repo, dry_run=dry_run)
    return done


def _published_game_ids(name: str, repo: str) -> set[int]:
    """``game_id`` of *name*'s parquet on ``nhl_schedules``; empty when it was never published."""
    if f"{name}.parquet" not in (_release_digests("nhl_schedules", repo) or {}):
        return set()
    with tempfile.TemporaryDirectory() as tmp:
        _gh(["release", "download", "nhl_schedules", "--repo", repo, "--pattern", f"{name}.parquet", "--dir", tmp])
        # pyarrow: polars panics on the glue metadata of an R-written copy
        return set(pq.read_table(Path(tmp) / f"{name}.parquet", columns=["game_id"])["game_id"].to_pylist())


def publish_games_index(out_dir: str | Path, *, repo: str = _REPO, dry_run: bool = False) -> list[tuple[str, str]]:
    """Rebuild the all-season schedule and games index (:mod:`nhl_data_build.games_index`) and
    upload them to ``nhl_schedules``, by the same rules as :func:`publish_season`.

    Built here, not in the compile, so only a complete build of this run is ever uploaded.
    Raises, with nothing uploaded, when the build is refused or would drop published games.
    """
    from nhl_data_build.games_index import INDEX, MASTER, check_against_published, write_games_index

    out = Path(out_dir)
    write_games_index(out)
    if not dry_run:
        check_against_published(pl.read_parquet(out / f"{INDEX}.parquet"), _published_game_ids(INDEX, repo))
    done: list[tuple[str, str]] = []
    for name in (MASTER, INDEX):
        paths = [out / f"{name}.{ext}" for ext in ("rds", "csv", "parquet")]  # parquet last
        done += _publish_dataset(paths, "nhl_schedules", repo=repo, dry_run=dry_run)
    return done
