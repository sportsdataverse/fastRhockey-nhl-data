"""Publish the committed xG boosters to the sportsdataverse-data ``nhl_xg_models`` release.

The release is what fastRhockey and sportsdataverse-py score with. Its
``xg_model_meta.json`` is the MANIFEST: the penalty-shot constant, a
``version`` and the sha256 of every other asset. A consumer checks its cached
copy against the manifest on first use, so a retrain reaches installed copies
without a package release, and a cached file from another training (or a
partial download) is replaced instead of scored with. Before this the hashes
were pinned in fastRhockey's source, so every retrain broke installed copies.

Assets are built from ``models/`` (the promoted champion, committed by a
merged PR) -- never from a run artifact -- and the manifest is uploaded LAST, so
a consumer that reads the new manifest finds the files it names already there.

The same release carries the sportsdataverse-py model constants fastRhockey's
R ports score with, under their own manifest ``nhl_model_constants_meta.json``
(a ``version``, the sportsdataverse-py commit and the sha256 of each file),
written from the installed sportsdataverse-py, the source of truth:

* ``nhl_in_game_wp.json`` -- the in-game win-probability model
  (``nhl_pbp_game_story()``), sportsdataverse-py's file byte for byte;
* ``nhl_prediction_constants.json`` -- ``nhl_prediction_constants.LEAGUE_CONSTANTS``
  (team ratings, market, props; the game story's home-ice prior);
* ``nhl_player_impact_constants.json`` -- ``nhl_player_impact_constants.LEAGUE_CONSTANTS``
  (``ImpactConfig``: WAR, special teams);
* ``nhl_microstat_constants.json`` -- ``nhl_microstat_constants.LEAGUE_CONSTANTS``
  (penalty, zone, faceoff values).

Each constants file is ``{"module": ..., "constants": {league: fields}}`` for
every league the module carries (nhl, pwhl). They are kept out of
``xg_model_meta.json``: fastRhockey's xG reader requires that manifest to name
exactly the four xG files. To publish newer constants than ``uv.lock`` holds, name
the sportsdataverse-py commit in the ``sdv_py`` input of ``nhl_model_release.yml``.

The second-generation shot model (``xg_v2_*.json``) has its own manifest too, ``xg_v2_meta.json``, and goes
up only when named: ``--only xg_v2``. The first-generation files stay what every consumer reads by default.

Usage::

    python -m nhl_data_build.xg_publish                             # build into dist/nhl_xg_models, no upload
    python -m nhl_data_build.xg_publish --upload                    # build, upload (--clobber), verify digests
    python -m nhl_data_build.xg_publish --only constants --upload   # the model constants alone
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib
import importlib.metadata
import importlib.resources
import json
import subprocess
from pathlib import Path

from nhl_data_build import publish

TAG = "nhl_xg_models"
REPO_ROOT = Path(__file__).resolve().parents[2]
VARIANTS = ("5v5", "st")
MANIFEST = "xg_model_meta.json"
XG_FILES = tuple(f for v in VARIANTS for f in (f"xg_model_{v}.json", f"feats_{v}.txt"))
V2_MANIFEST = "xg_v2_meta.json"
CONSTANTS_MANIFEST = "nhl_model_constants_meta.json"
WP_MODEL = "nhl_in_game_wp.json"
# asset name -> the sportsdataverse-py module whose LEAGUE_CONSTANTS it carries
CONSTANTS_MODULES = {
    "nhl_prediction_constants.json": "sportsdataverse.nhl.nhl_prediction_constants",
    "nhl_player_impact_constants.json": "sportsdataverse.nhl.nhl_player_impact_constants",
    "nhl_microstat_constants.json": "sportsdataverse.nhl.nhl_microstat_constants",
}
CONSTANTS_FILES = (WP_MODEL, *CONSTANTS_MODULES)
# the features fastRhockey's game story builds, in the model's order: a model on other features
# needs a fastRhockey release before it is published. These are the 2026-12-11 refit's
# (sportsdataverse-py #1622), which fastRhockey main reads since #124. A GitHub install from #116
# up to #124 refuses a file on other features (one message a session) and scores with the fit
# bundled in it; CRAN fastRhockey 1.0.0 / 1.1.0 never reads this file.
WP_FEATURES = (
    "score_diff",
    "score_diff_per_sqrt_time",
    "strength_diff",
    "home_goalie_pulled",
    "away_goalie_pulled",
    "pregame_logit_x_sqrt_time",
    "sqrt_time",
    "pregame_logit_x_overtime",
)


def build(models: Path, out: Path, *, source: str) -> dict:
    """Write the release assets for the champion in *models* into *out*; returns the manifest."""
    meta = json.loads((models / MANIFEST).read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    for v in VARIANTS:
        booster = (models / f"xg_model_{v}.json").read_bytes()
        names = json.loads(booster)["learner"]["feature_names"]
        if names != meta[f"xg_feature_names_{v}"]:
            raise ValueError(f"{v}: booster feature names differ from {MANIFEST} -- the sidecar is from another fit")
        (out / f"xg_model_{v}.json").write_bytes(booster)
        # one name per line, booster order: the R scorer selects columns in this order
        (out / f"feats_{v}.txt").write_bytes(("\n".join(names) + "\n").encode("utf-8"))
    # the xG files only: the directory also holds the model constants and their manifest
    files = {n: publish._sha256(out / n).removeprefix("sha256:") for n in sorted(XG_FILES)}
    trained = {v: meta[f"info_{v}"]["trained_at"] for v in VARIANTS}
    manifest = {
        "xg_model_ps": meta["xg_model_ps"],
        # ponytail: the latest training date; two promotions on one day share a version
        "version": max(trained.values())[:10],
        "trained_at": trained,
        "source": source,
        "files": files,
    }
    (out / MANIFEST).write_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return manifest


def build_v2(models: Path, out: Path, *, source: str) -> dict:
    """Write the second-generation boosters in *models* and their manifest into *out*; returns the manifest."""
    meta = json.loads((models / V2_MANIFEST).read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    for name, want in meta["files"].items():
        have = publish._sha256(models / name).removeprefix("sha256:")
        if have != want:
            raise ValueError(f"{name}: not the booster {V2_MANIFEST} describes -- the sidecar is from another fit")
        (out / name).write_bytes((models / name).read_bytes())
    keys = ("xg_model_ps", "version", "trained_at", "recent_from", "features", "outcomes", "files")
    manifest = {**{k: meta[k] for k in keys}, "source": source}
    (out / V2_MANIFEST).write_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return manifest


def build_constants(out: Path, *, files: dict[str, bytes], source: str) -> dict:
    """Write the model-constants assets (*files*, unchanged) and their manifest into *out*; returns the manifest."""
    if sorted(files) != sorted(CONSTANTS_FILES):
        raise ValueError(f"the constants set must be exactly {sorted(CONSTANTS_FILES)}, got {sorted(files)}")
    w = json.loads(files[WP_MODEL])
    if tuple(w.get("features", ())) != WP_FEATURES or len(w.get("coef", ())) != len(WP_FEATURES):
        raise ValueError(
            f"{WP_MODEL}: features {w.get('features')} are not {list(WP_FEATURES)} -- "
            "fastRhockey's game story cannot score with it; release fastRhockey first"
        )
    floor = w.get("time_floor_sec")
    # fastRhockey's loader refuses a model without a positive time floor and falls back to its bundled fit
    if isinstance(floor, bool) or not isinstance(floor, (int, float)) or not floor > 0:
        raise ValueError(f"{WP_MODEL}: time_floor_sec must be a positive number, got {floor!r}")
    nhl = json.loads(files["nhl_prediction_constants.json"])["constants"]["nhl"]
    if not nhl["margin_sd"] > 0:
        raise ValueError(f"nhl margin_sd must be positive, got {nhl['margin_sd']}")
    out.mkdir(parents=True, exist_ok=True)
    for name, raw in files.items():
        (out / name).write_bytes(raw)
    manifest = {
        # ponytail: the source commit names the set; two publishes from one commit are the same set
        "version": source.rsplit("@", 1)[-1][:12],
        "source": source,
        "files": {n: publish._sha256(out / n).removeprefix("sha256:") for n in sorted(files)},
    }
    (out / CONSTANTS_MANIFEST).write_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return manifest


def constants_json(module: str, league_constants: dict) -> bytes:
    """``{"module", "constants": {league: fields}}`` for a ``LEAGUE_CONSTANTS`` dict of dataclasses."""
    body = {"module": module, "constants": {k: dataclasses.asdict(v) for k, v in league_constants.items()}}
    # allow_nan=False: a NaN or inf constant is a bug, and R's JSON reader would not read it back
    return (json.dumps(body, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _upload_set(out: Path, files: dict, manifest_name: str, *, repo: str) -> int:
    """Upload *files*, then *manifest_name* last, stamp the timestamp sidecars, then check the digests.

    An asset already on the release with the same sha256 is not uploaded again: ``--clobber`` deletes
    before it uploads, so a needless re-upload is a window in which a reader gets a 404.
    """
    before = publish._release_digests(TAG, repo) or {}
    todo = [n for n in sorted(files) if before.get(n) != f"sha256:{files[n]}"]
    if todo or before.get(manifest_name) != publish._sha256(out / manifest_name):
        todo.append(manifest_name)  # last
    for name in todo:
        publish.publish_file(out / name, TAG, repo=repo)
    if todo:  # a stamp on a no-op publish would claim the models moved when they did not
        publish.upload_release_sidecars(TAG, runner=publish._gh, repo=repo)
    live = publish._release_digests(TAG, repo) or {}
    want = {**{n: f"sha256:{h}" for n, h in files.items()}, manifest_name: publish._sha256(out / manifest_name)}
    bad = {n: live.get(n) for n, h in want.items() if live.get(n) != h}
    if bad:
        raise RuntimeError(f"release digests do not match what was uploaded: {bad}")
    return len(todo)


def upload(out: Path, manifest: dict, *, repo: str = publish._REPO) -> int:
    """Upload the xG assets (manifest last), stamp the timestamp sidecars, then check the digests."""
    return _upload_set(out, manifest["files"], MANIFEST, repo=repo)


def upload_v2(out: Path, manifest: dict, *, repo: str = publish._REPO) -> int:
    """Upload the second-generation boosters, then their manifest, and check the digests."""
    return _upload_set(out, manifest["files"], V2_MANIFEST, repo=repo)


def upload_constants(out: Path, manifest: dict, *, repo: str = publish._REPO) -> int:
    """Upload the model constants, then their manifest, and check the digests."""
    return _upload_set(out, manifest["files"], CONSTANTS_MANIFEST, repo=repo)


def _sdv_py_constants() -> dict:
    """The installed sportsdataverse-py's model file and constants, and its ``<repo>@<commit>``."""
    from sportsdataverse.nhl.nhl_prediction_constants import get_constants

    files = {
        WP_MODEL: importlib.resources.files("sportsdataverse.nhl")
        .joinpath("models", get_constants("nhl").in_game_wp_artifact)
        .read_bytes()
    }
    for name, module in CONSTANTS_MODULES.items():
        files[name] = constants_json(module, importlib.import_module(module).LEAGUE_CONSTANTS)
    dist = importlib.metadata.distribution("sportsdataverse")
    vcs = json.loads(dist.read_text("direct_url.json") or "{}").get("vcs_info", {})
    rev = vcs.get("commit_id") or dist.version
    return {"files": files, "source": f"sportsdataverse/sportsdataverse-py@{rev}"}


def _source() -> str:
    """``<repo>@<commit>`` of the committed champion; refuses uncommitted models."""
    git = ["git", "-C", str(REPO_ROOT)]
    if subprocess.run(
        [*git, "status", "--porcelain", "--", "models"], capture_output=True, text=True, check=True
    ).stdout.strip():
        raise SystemExit("models/ has uncommitted changes -- publish only a merged champion")
    sha = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    return f"sportsdataverse/fastRhockey-nhl-data@{sha}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nhl_data_build.xg_publish")
    ap.add_argument("--models", default=str(REPO_ROOT / "models"))
    ap.add_argument("--out", default=str(REPO_ROOT / "dist" / TAG))
    ap.add_argument("--upload", action="store_true", help="upload to the release (--clobber) and verify digests")
    ap.add_argument(
        "--only",
        choices=("all", "xg", "constants", "xg_v2"),
        default="all",
        help="the xG set, the model constants, both (all), or the second-generation shot model (never in all)",
    )
    args = ap.parse_args(argv)
    if args.upload and Path(args.models).resolve() != (REPO_ROOT / "models").resolve():
        ap.error("--upload takes the committed models/ only: the manifest names this checkout's commit as their source")
    out = Path(args.out)
    sets = []
    if args.only in ("all", "xg"):
        sets.append((build(Path(args.models), out, source=_source()), upload))
    if args.only in ("all", "constants"):
        sets.append((build_constants(out, **_sdv_py_constants()), upload_constants))
    if args.only == "xg_v2":
        sets.append((build_v2(Path(args.models), out, source=_source()), upload_v2))
    for manifest, _ in sets:
        print(json.dumps(manifest, indent=2, sort_keys=True))
    if args.upload:
        for manifest, send in sets:
            sent = send(out, manifest)
            print(
                f"uploaded {sent} of {len(manifest['files']) + 1} assets to {TAG} (the rest unchanged); digests verified"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
