"""NM-0693: refresh nhl_pbp_lite's older-named files (play_by_play_YEAR_lite.*) from the corrected play_by_play_lite_YEAR.*.

csv and rds are byte copies. parquet keeps every corrected value and column, but columns the old file had keep the
whole-number and season types it had (sportsdataverse-py 0.0.53 to 0.1.4 documents them), so old filters still work.
usage: nm0693_oldnames.py SCRATCH build YEAR...   (no uploads)
       nm0693_oldnames.py SCRATCH publish YEAR... (uploads to nhl_pbp_lite, old names only)
"""
import datetime, hashlib, json, os, pathlib, shutil, subprocess, sys, time, urllib.request
from zoneinfo import ZoneInfo
import polars as pl

REPO, TAG = "sportsdataverse/sportsdataverse-data", "nhl_pbp_lite"

def gh(*a):
    return subprocess.run(["gh", *a], check=True, capture_output=True, text=True).stdout

def digests():
    rid = json.loads(gh("api", f"repos/{REPO}/releases/tags/{TAG}"))["id"]
    out, page = {}, 1
    while True:
        rows = json.loads(gh("api", f"repos/{REPO}/releases/{rid}/assets?per_page=100&page={page}"))
        out |= {r["name"]: (r["digest"] or "").removeprefix("sha256:") for r in rows}
        if len(rows) < 100:
            return out
        page += 1

def upload(p):
    for wait in (10, 60, None):
        try:
            return gh("release", "upload", TAG, str(p), "-R", REPO, "--clobber")
        except subprocess.CalledProcessError as e:
            print("upload failed:", p.name, e.stderr[-300:], flush=True)
            if wait is None:
                raise
            time.sleep(wait)

def sha(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def keep_types(new: pl.DataFrame, old_schema: dict) -> pl.DataFrame:
    casts = [pl.col(c).cast(t, strict=True) for c, t in old_schema.items()
             if c in new.columns and t == pl.Int32 and new.schema[c] in (pl.Int64, pl.String)]
    out = new.with_columns(casts)
    back = out.with_columns([pl.col(c).cast(new.schema[c]) for c in new.columns if out.schema[c] != new.schema[c]])
    assert back.equals(new), "a value changed when its type did"
    assert out.schema["season"] == pl.Int32 and out.schema["game_id"] == pl.Int32
    return out

def main():
    # downloads come from the public links and are checked against the release's own sha256
    root, mode, years = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
    assert mode in ("build", "publish") and all(2010 <= int(y) <= 2026 for y in years)
    for y in years:
        while mode == "publish" and os.getloadavg()[0] > 40:
            print("load", os.getloadavg()[0], "waiting", flush=True); time.sleep(60)
        now = datetime.datetime.now(ZoneInfo("America/New_York"))
        if mode == "publish" and now.hour * 60 + now.minute >= 125:
            print("STOP: only runs from midnight to 2:05 AM ET, not started:", y); return
        t0, d, w = time.time(), digests(), root / y
        w.mkdir(parents=True)
        src = {e: f"play_by_play_lite_{y}.{e}" for e in ("csv", "rds", "parquet")}
        dst = {e: f"play_by_play_{y}_lite.{e}" for e in ("csv", "rds", "parquet")}
        for n in [*src.values(), dst["parquet"]]:
            urllib.request.urlretrieve(f"https://github.com/{REPO}/releases/download/{TAG}/{n}", w / n)
            assert sha(w / n) == d[n], f"download differs from the release: {n}"
        old = pl.read_parquet_schema(w / dst["parquet"])
        df = keep_types(pl.read_parquet(w / src["parquet"]), old)
        assert set(df["season"].unique()) == {int(f"{int(y) - 1}{y}")}, "wrong season"
        assert not set(old) - set(df.columns), "a column would disappear"
        (w / "up").mkdir()
        for e in ("csv", "rds"):
            os.replace(w / src[e], w / "up" / dst[e])
        df.write_parquet(w / "up" / dst["parquet"])
        want = {dst[e]: sha(w / "up" / dst[e]) for e in ("csv", "rds", "parquet")}
        if mode == "publish":
            for n in want:
                if d.get(n) != want[n]:
                    upload(w / "up" / n)
            got = digests()
            bad = [n for n in want if got.get(n) != want[n]]
            moved = [n for n in d if n not in want and got.get(n) != d[n]]
            if bad or moved:
                sys.exit(f"{y} FAILED bad={bad} other_files_changed={moved}")
            shutil.rmtree(w)
        print(y, mode, "ok rows", df.height, "cols", df.width, json.dumps(want), f"{time.time() - t0:.0f}s", flush=True)

main()
