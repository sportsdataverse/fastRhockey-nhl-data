"""NM-0693: publish the corrected NHL play-by-play seasons from sdv-data. Uploads to nhl_pbp_full and nhl_pbp_lite only.
Run from fastRhockey-nhl-data/python with its .venv:  python nm0693_server.py --out SCRATCH [--make-only] YEAR...
Each season's parquet comes from its commit on origin/main (git show; the checkout is never touched), csv and rds are written from it
with the repo's own writers, both csv hashes must match the ones recorded below or in that commit, then publish.py uploads (parquet last).
Seasons not yet on main are waited for. Stops at the first problem, and starts nothing after 2:05 AM ET."""
import argparse, os, re, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

KEYS = {"pbp": "play_by_play", "pbp_lite": "play_by_play_lite"}
TAGS = {"nhl_pbp_full", "nhl_pbp_lite"}
CSV = {
    2011: ["cd1f52d20753cdf6b9c68ed45e0f72b285048596c7da64adf315296b764408ea", "71061887d13a604cbe31235decfb293df86375168ade7d9051f07843d364e385"],
    2012: ["4f695474e78cb6bbe70d7587a5971593fa461657215626554b2f30f081123fbf", "e2c7417f32f8563086723ccd93b4321b5b97245d16e6d5ada23c49fee3b902e2"],
    2013: ["8c04d84dff8294caece880e15a27a78104f1bad4103e1aa62e8b7d3c7d1768e4", "2b83b10a509878d32a5f060ebcbb1f0e7658540640115e708c9c07442dc91d2b"],
    2014: ["a984ea5dfde9cf6cef61a0b7fce3b9037e57223c09d52a2985d3e45365662101", "514bb18f3ea0a55049a3d58139bb0390c41bc37f392038c054fdc74c74c001fd"],
}


def git(*a, **k):
    return subprocess.run(["git", "-C", "..", *a], check=True, capture_output=True, **k).stdout


def say(*a):
    print(datetime.now(ZoneInfo("America/New_York")).strftime("%H:%M:%S"), *a, flush=True)


def closed():
    n = datetime.now(ZoneInfo("America/New_York"))
    return (2, 5) <= (n.hour, n.minute) and n.hour < 12


def commit_of(year):
    """The season's commit on origin/main, or None while the published version is still the old one."""
    path = f"nhl/pbp/parquet/play_by_play_{year}.parquet"
    sha, subject = git("log", "-1", "--format=%H%x09%s", "origin/main", "--", path, text=True).strip().split("\t")
    return sha if subject.startswith(f"fix(nhl): {year} play-by-play with corrected play text") else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("years", nargs="+", type=int)
    ap.add_argument("--out", required=True)
    ap.add_argument("--make-only", action="store_true")
    a = ap.parse_args()
    sys.path.insert(0, str(Path.cwd()))
    from nhl_data_build import publish as P
    from nhl_data_build.season import RDS_CLASS, TYPES
    from sportsdataverse._rds import write_rds

    P._PUBLISH = [t for t in P._PUBLISH if t[1] in TAGS]
    assert sorted((p, k) for p, _, k in P._PUBLISH) == sorted((p, k) for k, p in KEYS.items()), P._PUBLISH
    for y in a.years:
        t0 = time.time()
        while True:
            if closed():
                say(f"past 2:05 AM ET, stopped before {y}"); return 3
            git("fetch", "-q", "origin", "main")
            if c := commit_of(y):
                break
            if time.time() - t0 > 45 * 60:
                say(f"{y} not on main after 45 minutes, stopped"); return 4
            time.sleep(60)
        while os.getloadavg()[0] > 40:
            say("load over 40, waiting"); time.sleep(60)
        out, files, now = Path(a.out) / str(y), [], datetime.now(timezone.utc)
        want = CSV.get(y) or re.findall(r"^csv sha256 ([0-9a-f]{64})$", git("log", "-1", "--format=%b", c, text=True), re.M)
        assert len(want) == 2, f"{y}: no csv hashes"
        for (key, prefix), h in zip(KEYS.items(), want):
            stem = f"{prefix}_{y}"
            pq, csv, rds = (out / key / s / f"{stem}.{s}" for s in ("parquet", "csv", "rds"))
            for f in (pq, csv, rds):
                f.parent.mkdir(parents=True, exist_ok=True)
            pq.write_bytes(git("show", f"{c}:nhl/{key}/parquet/{stem}.parquet"))
            df = pl.read_parquet(pq)
            df.write_csv(csv)
            write_rds(df, rds, cls=RDS_CLASS, attributes={"fastRhockey_timestamp": now, "fastRhockey_type": TYPES.get(key, key)})
            files += [pq, csv, rds]
            if P._sha256(csv) != "sha256:" + h:
                say(f"{y}: {csv.name} differs from the checked file, nothing uploaded"); return 1
        if a.make_only:
            say(f"{y} made, both csv match the checked files"); continue
        done = P.publish_season(out, y)
        remote = {n: d for tag in sorted(TAGS) for n, d in (P._release_digests(tag, P._REPO) or {}).items()}
        sent = {n for _, n in done}  # an rds holds its build time, so compare it only when this run sent it
        if bad := [f.name for f in files if (f.suffix != ".rds" or f.name in sent) and remote.get(f.name) != P._sha256(f)]:
            say(f"{y}: public copy differs: {bad}"); return 1
        say(f"{y} published {len(done)} files from {c[:9]} in {time.time() - t0:.0f} s, public hashes match")
        for f in files:  # this run's own scratch copies
            f.unlink()
    say("all done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
