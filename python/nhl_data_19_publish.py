"""Stage 19 — publish compiled season assets to the nhl_* release tags.

Numbered CLI over ``nhl_data_build.publish.publish_season``, which was
previously reachable only as inline ``python -c`` snippets in the workflow
and the droplet processor — un-enumerable and un-runnable by hand. Uploads
are idempotent (``--clobber`` under the hood, and assets whose sha256 already
matches the release are skipped), so a partial season still ships the
datasets that built. Single home: models/manifest.yaml.

Usage::

    python -m nhl_data_19_publish -s 2026 [--out-dir nhl] [--dry-run]
    scripts/nhl_data.sh 19
"""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    from nhl_data_build.publish import publish_games_index, publish_season

    ap = argparse.ArgumentParser(prog="python -m nhl_data_19_publish")
    ap.add_argument("-s", "--start", type=int, required=True, help="start season end-year")
    ap.add_argument("-e", "--end", type=int, help="end season end-year (default: --start)")
    ap.add_argument("--out-dir", default="nhl", help="compiled tree (nhl_data_02_season --out-dir)")
    ap.add_argument("--repo", default="sportsdataverse/sportsdataverse-data")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    end = a.end if a.end is not None else a.start
    for season in range(a.start, end + 1):
        done = publish_season(a.out_dir, season, repo=a.repo, dry_run=a.dry_run)
        print(f"{season}: {len(done)} assets uploaded")
    # after the seasons, so a refused index costs no dataset its upload; exit 1 makes the run red
    try:
        done = publish_games_index(a.out_dir, repo=a.repo, dry_run=a.dry_run)
    except Exception as exc:  # noqa: BLE001
        print(f"::error::NHL games index not published ({type(exc).__name__}: {exc})")
        return 1
    print(f"games index: {len(done)} assets uploaded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
