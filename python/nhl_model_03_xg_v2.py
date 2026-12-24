"""Stage 03 — second-generation shot model (expected goals, shot outcomes, shots on goal).

One stage for six boosters: they share a frame, a manifest and one set of gates. Training lives in
nhl_data_build.xg_v2_train; this file owns operability — fingerprint skip/--force, gate rc, ledger append.

It adds files (``models/xg_v2_*``) and never writes the first-generation boosters, which stay the default
everywhere until a scorer is asked for the new ones. Publishing is a separate, explicit step
(``python -m nhl_data_build.xg_publish --only xg_v2``).

Usage::

    python -m nhl_model_03_xg_v2 [--force] [--quick]
    scripts/nhl_models.sh 03
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path


def v2_gates(out_of_fold: dict) -> dict:
    """Gate verdicts from the ``out_of_fold`` block of ``xg_v2_meta.json`` (pure; re-runnable on the committed meta).

    The floors and the ceiling are the first-generation stages' own, on the same populations. The comparison with
    the first generation is on games it did not train on, and has to be won by more than two standard errors.
    """
    from nhl_model_01_xg_5v5 import _CV_AUC_FLOOR as FLOOR_5V5
    from nhl_model_02_xg_st import _CV_AUC_FLOOR as FLOOR_ST
    from nhl_model_02_xg_st import _ST_DRIFT_MAX_ABS_Z as CEILING_ST

    five, st = out_of_fold["5v5"], out_of_fold["st"]
    checks = {
        "5v5_auc": five["new"]["auc"] >= FLOOR_5V5,
        "st_auc": st["new"]["auc"] >= FLOOR_ST,
        "st_drift": st["max_abs_season_z"] <= CEILING_ST,
        **{
            f"{name}_beats_first_generation": block["first_generation"]["difference"]
            + 2 * block["first_generation"]["se"]
            < 0
            for name, block in (("5v5", five), ("st", st))
        },
    }
    return {
        "5v5": {**five["new"], "first_generation": five["first_generation"]},
        "st": {**st["new"], "first_generation": st["first_generation"]},
        "st_max_abs_season_z": st["max_abs_season_z"],
        "checks": checks,
        "gate_pass": all(checks.values()),
    }


def _sdv_py() -> str:
    """The installed sportsdataverse-py commit: the shot features and labels are its code, not this suite's.

    Only an install from git records one. Any other install gives the version, so after editing a local checkout
    retrain with ``--force``.
    """
    dist = importlib.metadata.distribution("sportsdataverse")
    vcs = json.loads(dist.read_text("direct_url.json") or "{}").get("vcs_info", {})
    return vcs.get("commit_id") or dist.version


def _first_generation(models: Path) -> str:
    """Digest of the boosters to beat and of their training split: a retrain of either calls for a new comparison."""
    names = ("xg_model_5v5.json", "xg_model_st.json", "xg_model_split.json")
    return hashlib.sha256(b"".join(hashlib.sha256((models / n).read_bytes()).digest() for n in names)).hexdigest()


def main(argv: list[str] | None = None) -> int:
    from nhl_data_build._stage import REPO_ROOT, run_stage
    from nhl_data_build.xg_v2_train import BOOSTERS, META_FILE

    ap = argparse.ArgumentParser(prog="python -m nhl_model_03_xg_v2")
    ap.add_argument("--pbp", default="nhl/pbp/parquet/*.parquet", metavar="GLOB")
    ap.add_argument("--players", default="nhl/rosters/parquet/*.parquet", metavar="GLOB")
    ap.add_argument("--out", default="models", metavar="DIR")
    ap.add_argument("--quick", action="store_true", help="40 rounds at most (smoke; gate tolerated)")
    ap.add_argument("--force", action="store_true", help="retrain even when the fingerprint is unchanged")
    args = ap.parse_args(argv)

    def train(out_dir: Path):
        from nhl_data_build.xg_v2_train import load_seasons
        from nhl_data_build.xg_v2_train import train as fit

        # the committed first-generation boosters are the ones to beat, wherever --out points
        meta = fit(load_seasons(args.pbp, args.players), out_dir, model_dir=REPO_ROOT / "models", quick=args.quick)
        return v2_gates(meta["out_of_fold"])

    return run_stage(
        name="xg_v2",
        suite="nhl_data_build",
        force=args.force,
        config={
            "model": "xg_v2", "pbp": args.pbp, "players": args.players, "quick": args.quick, "sdv_py": _sdv_py(),
            "first_generation": _first_generation(REPO_ROOT / "models"),
        },  # fmt: skip
        artifacts=[Path(args.out) / n for n in (*BOOSTERS, META_FILE)],
        train=train,
        smoke=args.quick,
    )


if __name__ == "__main__":
    raise SystemExit(main())
