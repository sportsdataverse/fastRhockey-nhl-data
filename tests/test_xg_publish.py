"""The nhl_xg_models release is built from the committed champion and carries its own manifest.

Consumers (fastRhockey, sportsdataverse-py) check cached files against the
manifest's sha256s instead of hashes pinned in their source, so the manifest
must describe exactly the bytes uploaded, and it must land after them.
"""

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from nhl_data_build import publish, xg_publish

MODELS = Path(__file__).resolve().parents[1] / "models"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_manifest_describes_exactly_the_built_assets(tmp_path):
    m = xg_publish.build(MODELS, tmp_path, source="test@0")
    assert sorted(m["files"]) == ["feats_5v5.txt", "feats_st.txt", "xg_model_5v5.json", "xg_model_st.json"]
    for name, digest in m["files"].items():
        assert _sha(tmp_path / name) == digest, name
    assert _sha(tmp_path / "xg_model_5v5.json") == _sha(MODELS / "xg_model_5v5.json")
    on_disk = json.loads((tmp_path / "xg_model_meta.json").read_text(encoding="utf-8"))
    assert on_disk == m
    assert m["xg_model_ps"] == json.loads((MODELS / "xg_model_meta.json").read_text(encoding="utf-8"))["xg_model_ps"]
    assert m["version"] == max(m["trained_at"].values())[:10]
    # the R scorer selects columns in feats order: it must be the booster's own order, LF-only
    for v in ("5v5", "st"):
        raw = (tmp_path / f"feats_{v}.txt").read_bytes()
        assert b"\r" not in raw
        names = json.loads((MODELS / f"xg_model_{v}.json").read_bytes())["learner"]["feature_names"]
        assert raw.decode().splitlines() == names


def test_a_sidecar_from_another_fit_is_refused(tmp_path):
    models = tmp_path / "models"
    shutil.copytree(MODELS, models, ignore=shutil.ignore_patterns("ledger.jsonl", "*.md", "*.yaml", "*.rds"))
    meta = json.loads((models / "xg_model_meta.json").read_text(encoding="utf-8"))
    meta["xg_feature_names_st"] = list(reversed(meta["xg_feature_names_st"]))
    (models / "xg_model_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(ValueError, match="st: booster feature names differ"):
        xg_publish.build(models, tmp_path / "out", source="test@0")


def _fake_release(monkeypatch, *, corrupt: str | None = None):
    calls, store = [], {}

    def gh(args):
        calls.append(args)
        if args[:2] == ["release", "upload"]:
            p = Path(args[3])
            store[p.name] = "sha256:" + ("0" * 64 if p.name == corrupt else _sha(p))
        if args[0] == "api":
            return "".join(f"{n}\t{d}\n" for n, d in store.items())
        return ""

    monkeypatch.setattr(publish, "_gh", gh)
    return calls


def test_upload_sends_the_manifest_after_every_file_it_names(tmp_path, monkeypatch):
    m = xg_publish.build(MODELS, tmp_path, source="test@0")
    calls = _fake_release(monkeypatch)
    xg_publish.upload(tmp_path, m)
    uploaded = [Path(c[3]).name for c in calls if c[:2] == ["release", "upload"]]
    assert uploaded.index("xg_model_meta.json") > max(uploaded.index(n) for n in m["files"])
    assert all(c[2] == "nhl_xg_models" for c in calls if c[:2] == ["release", "upload"])
    assert all("--clobber" in c for c in calls if c[:2] == ["release", "upload"])


def test_upload_skips_assets_the_release_already_holds(tmp_path, monkeypatch):
    m = xg_publish.build(MODELS, tmp_path, source="test@0")
    calls = _fake_release(monkeypatch)
    xg_publish.upload(tmp_path, m)
    calls.clear()
    xg_publish.upload(tmp_path, m)  # same bytes: nothing deleted and re-uploaded
    assert [c for c in calls if c[:2] == ["release", "upload"]] == []  # not even the timestamp sidecars


def test_upload_fails_when_the_release_does_not_hold_the_uploaded_bytes(tmp_path, monkeypatch):
    m = xg_publish.build(MODELS, tmp_path, source="test@0")
    _fake_release(monkeypatch, corrupt="xg_model_st.json")
    with pytest.raises(RuntimeError, match="xg_model_st.json"):
        xg_publish.upload(tmp_path, m)


# ---- the sportsdataverse-py model constants (fastRhockey's game story and R analytics ports) ----


def _wp_model(features=xg_publish.WP_FEATURES, time_floor_sec=120) -> bytes:
    return json.dumps(
        {
            "league": "nhl",
            "features": list(features),
            "coef": [0.5] * len(features),
            "intercept": 0.1,
            "time_floor_sec": time_floor_sec,
            "trained_season": 2022,
            "trained_date": "2026-11-13",
            "n_plays": 1,
        },
        indent=2,
    ).encode("utf-8")


def _constants(margin_sd=0.51, features=xg_publish.WP_FEATURES) -> dict[str, bytes]:
    files = {
        n: json.dumps({"module": m, "constants": {"nhl": {"x": 1.0}}}).encode()
        for n, m in xg_publish.CONSTANTS_MODULES.items()
    }
    files["nhl_prediction_constants.json"] = json.dumps(
        {"module": "p", "constants": {"nhl": {"hfa": 0.03, "margin_sd": margin_sd}}}
    ).encode()
    files[xg_publish.WP_MODEL] = _wp_model(features)
    return files


def test_constants_manifest_describes_every_file_unchanged(tmp_path):
    files = _constants()
    m = xg_publish.build_constants(tmp_path, files=files, source="sdv/py@0123456789abcdef")
    assert sorted(m["files"]) == sorted(xg_publish.CONSTANTS_FILES)
    for name, raw in files.items():
        assert (tmp_path / name).read_bytes() == raw
        assert m["files"][name] == hashlib.sha256(raw).hexdigest()
    assert m["version"] == "0123456789ab"
    assert json.loads((tmp_path / "nhl_model_constants_meta.json").read_text(encoding="utf-8")) == m


def test_constants_fastrhockey_cannot_use_are_refused(tmp_path):
    with pytest.raises(ValueError, match="release fastRhockey first"):
        xg_publish.build_constants(tmp_path, files=_constants(features=("score_diff", "period")), source="s@0")
    with pytest.raises(ValueError, match="margin_sd must be positive"):
        xg_publish.build_constants(tmp_path, files=_constants(margin_sd=0.0), source="s@0")
    for bad_floor in (None, 0, -5, True, "120"):
        files = _constants()
        files["nhl_in_game_wp.json"] = _wp_model(time_floor_sec=bad_floor)
        with pytest.raises(ValueError, match="time_floor_sec must be a positive number"):
            xg_publish.build_constants(tmp_path, files=files, source="s@0")
    short = _constants()
    del short["nhl_microstat_constants.json"]
    with pytest.raises(ValueError, match="must be exactly"):
        xg_publish.build_constants(tmp_path, files=short, source="s@0")


def test_xg_manifest_never_names_the_constants(tmp_path):
    # fastRhockey's xG reader requires xg_model_meta.json to name exactly the four xG files
    xg_publish.build_constants(tmp_path, files=_constants(), source="s@0")
    m = xg_publish.build(MODELS, tmp_path, source="test@0")
    assert sorted(m["files"]) == sorted(xg_publish.XG_FILES)


def test_constants_upload_sends_the_manifest_last(tmp_path, monkeypatch):
    m = xg_publish.build_constants(tmp_path, files=_constants(), source="s@0")
    calls = _fake_release(monkeypatch)
    xg_publish.upload_constants(tmp_path, m)
    uploaded = [Path(c[3]).name for c in calls if c[:2] == ["release", "upload"]]
    assert uploaded.index("nhl_model_constants_meta.json") == len(m["files"])  # then the timestamp sidecars
    assert all(c[2] == "nhl_xg_models" for c in calls if c[:2] == ["release", "upload"])


def test_constants_json_rejects_nan():
    import dataclasses

    @dataclasses.dataclass
    class C:
        a: float

    assert json.loads(xg_publish.constants_json("m", {"nhl": C(1.5)})) == {
        "module": "m",
        "constants": {"nhl": {"a": 1.5}},
    }
    with pytest.raises(ValueError):
        xg_publish.constants_json("m", {"nhl": C(float("nan"))})


def test_the_published_constants_are_the_installed_sportsdataverse_ones(tmp_path):
    import importlib

    src = xg_publish._sdv_py_constants()
    assert src["source"].startswith("sportsdataverse/sportsdataverse-py@")
    m = xg_publish.build_constants(tmp_path, **src)
    for name, module in xg_publish.CONSTANTS_MODULES.items():
        got = json.loads((tmp_path / name).read_bytes())
        lc = importlib.import_module(module).LEAGUE_CONSTANTS
        assert got["module"] == module
        assert sorted(got["constants"]) == sorted(lc)
        assert got["constants"]["nhl"] == json.loads(json.dumps(__import__("dataclasses").asdict(lc["nhl"])))
    wp = json.loads((tmp_path / "nhl_in_game_wp.json").read_bytes())
    assert wp["features"] == list(xg_publish.WP_FEATURES)
    assert m["files"]["nhl_in_game_wp.json"] == hashlib.sha256(src["files"]["nhl_in_game_wp.json"]).hexdigest()
