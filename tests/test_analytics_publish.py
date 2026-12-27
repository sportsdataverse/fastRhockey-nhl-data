"""The analytics releases: holds, as-of wiring, and an uploader that skips unchanged assets.

Offline: sdv-py's analytics functions and the gh chokepoint are monkeypatched. What is under test is
this module's own contract -- which seasons may publish, that each game date is priced from the
snapshot as of that date and never a later one, and that the manifest lands after the files it names.
"""

import datetime as dt
import importlib
import inspect
import json
import subprocess

import polars as pl
import pytest
from nhl_data_build import analytics_publish as ap
from nhl_data_build import publish

REAL_MIN_ROWS = dict(ap.MIN_ROWS)


@pytest.fixture(autouse=True)
def _no_row_floors(monkeypatch):
    """The fixtures here are a few rows; the completed-season floors get their own test."""
    monkeypatch.setattr(ap, "MIN_ROWS", {})


D1, D2, D3 = dt.date(2023, 10, 10), dt.date(2023, 10, 11), dt.date(2023, 10, 12)


# ----------------------------------------------------------------------------- holds and selection


def test_only_blocked_tables_and_early_seasons_are_held():
    for a in ap.ANALYTICS:
        if a.family in ap.ALL_FAMILIES:  # the published shifts name Montreal correctly in every season now
            assert [ap.hold_reason(a, s) for s in (2010, 2025, 2026, 2027)] == [None] * 4
            assert "starts in 2010" in ap.hold_reason(a, 2009)
    assert ap.hold_reason(ap.BY_TAG["nhl_faceoff_value"], 2024).startswith("blocked")
    for tag in ap.EDGE_KEYS:  # the league has no tracking before 2021-22
        assert "starts in 2022" in ap.hold_reason(ap.BY_TAG[tag], 2021)
        assert ap.hold_reason(ap.BY_TAG[tag], 2022) is None


def test_select_tags_never_selects_a_blocked_analytic():
    every = ap.select_tags("all")
    assert every == {a.tag for a in ap.ANALYTICS if not a.blocked and a.family != "edge"}
    assert ap.select_tags("edge") == set(ap.EDGE_KEYS)  # thousands of requests: only when named
    assert {"nhl_skater_rapm", "nhl_unit_ratings", "nhl_skater_war"} <= ap.select_tags("impact")
    assert ap.select_tags("pregame") == {a.tag for a in ap.ANALYTICS if a.family == "pregame"}
    assert "nhl_faceoff_value" not in every
    with pytest.raises(SystemExit):
        ap.select_tags("nhl_nope")


def test_parse_seasons():
    assert ap.parse_seasons("2024") == [2024]
    assert ap.parse_seasons("2010-2012,2024") == [2010, 2011, 2012, 2024]


# ----------------------------------------------------------------------------- as-of wiring


class _Calls(list):
    """The impact functions called, in order; ``seen`` holds what each was given."""


class _Inputs:
    """SeasonInputs stand-in: a three-date schedule and a skater box."""

    def forget(self, season):
        """Nothing is kept per season here."""

    def __init__(self):
        self.frames = {
            "schedule": pl.DataFrame(
                {
                    "game_id": [1, 2, 3, 4],
                    "game_date": [str(D1), str(D2), str(D2), str(D3)],
                    "game_type": ["R", "R", "R", "PR"],  # preseason is not priced
                    "home_team_abbr": ["AAA", "BBB", "CCC", "AAA"],
                    "away_team_abbr": ["BBB", "CCC", "AAA", "BBB"],
                }
            ),
            "skater_box": pl.DataFrame({"game_id": [1, 2]}),
            "rosters": pl.DataFrame({"r": [1]}),
            "pbp": pl.DataFrame({"x": [1]}),
        }

    def get(self, name, season):
        return self.frames[name]

    def many(self, name):
        return lambda seasons, return_as_pandas=False: self.frames[name]


@pytest.fixture
def fake_sdv(monkeypatch):
    """Record every call into sdv-py; a snapshot's ``adj_xgf`` encodes the date it was taken as of."""
    # the modules, not the same-named functions sportsdataverse.nhl re-exports over them
    market = importlib.import_module("sportsdataverse.nhl.nhl_market")
    props = importlib.import_module("sportsdataverse.nhl.nhl_player_props")
    tr = importlib.import_module("sportsdataverse.nhl.nhl_team_ratings")

    calls = {"ratings": [], "predict": [], "props": []}

    def ratings(seasons, as_of_date=None, **_):
        calls["ratings"].append(as_of_date)
        if as_of_date <= D1:  # nothing before the first game date
            return pl.DataFrame(schema={"season": pl.Int64, "team": pl.String, "adj_xgf": pl.Float64})
        teams = ["AAA", "BBB", "CCC"]
        return pl.DataFrame({"season": [2024] * 3, "team": teams, "adj_xgf": [float(as_of_date.day)] * 3})

    def predict(games, snap, **_):
        calls["predict"].append((sorted(games["game_id"].to_list()), snap["adj_xgf"][0]))
        return games.select("game_id", "home_team", "away_team").with_columns(
            exp_total=pl.lit(snap["adj_xgf"][0]), home_win_prob=pl.lit(0.5)
        )

    def player_props(seasons, *, as_of_date, load_skater_boxscores, team_ratings, **_):
        snap = team_ratings(seasons, as_of_date=as_of_date)
        calls["props"].append((as_of_date, snap["adj_xgf"][0]))
        return pl.DataFrame(
            # the season as the skater box spells it
            {"season": [20232024] * 4, "game_id": [1, 2, 3, 4], "player_id": [9] * 4, "stat": ["shots"] * 4}
        )

    monkeypatch.setattr(tr, "nhl_team_ratings", ratings)
    monkeypatch.setattr(market, "nhl_predict_games", predict)
    monkeypatch.setattr(market, "nhl_score_distribution", lambda p, **_: p.select("game_id"))
    monkeypatch.setattr(market, "nhl_total_goals_distribution", lambda p, **_: p.select("game_id"))
    monkeypatch.setattr(props, "nhl_player_props", player_props)
    return calls


def test_each_game_date_is_priced_from_its_own_as_of_snapshot(fake_sdv):
    every = {a.tag for a in ap.ANALYTICS if a.family == "pregame"}
    out = ap.build_pregame(2024, _Inputs(), every, log=lambda *_: None)
    # one snapshot per regular-season/playoff date, each as of that date (strictly before it)
    assert fake_sdv["ratings"] == [D1, D2]
    # D1 has no prior game: no snapshot, so game 1 is not priced; game 4 is preseason
    assert fake_sdv["predict"] == [([2, 3], float(D2.day))]
    # props see the box through D2 but the D2 snapshot, never a D3 one
    assert fake_sdv["props"] == [(D2 + dt.timedelta(days=1), float(D2.day))]
    assert out["nhl_player_props"]["game_id"].to_list() == [2, 3]
    assert out["nhl_player_props"]["season"].to_list() == [2024, 2024]  # the end year, like every other table
    pred = out["nhl_game_predictions"]
    assert pred["as_of_date"].to_list() == [D2, D2] and pred["season"].to_list() == [2024, 2024]
    assert out["nhl_team_ratings"]["as_of_date"].unique().to_list() == [D2]
    assert out["nhl_score_distribution"]["season"].unique().to_list() == [2024]


def test_memoized_loaders_are_restored():
    from sportsdataverse.nhl import nhl_loaders

    before = nhl_loaders.load_nhl_pbp_full
    with ap.memoized_team_rating_loaders(_Inputs()):
        assert nhl_loaders.load_nhl_pbp_full is not before
    assert nhl_loaders.load_nhl_pbp_full is before


# ----------------------------------------------------------------------------- upload


def _built(tmp_path, tag, season, value=1.0, model="v1 A"):
    """A season's files as ``build`` writes them: an impact table names its shot model."""
    df = pl.DataFrame({"season": [season], "player_id": [7], "v": [value]})
    model = model if ap.BY_TAG[tag].family == "impact" else None
    at = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
    return ap.write_tag_season(df, tmp_path, tag, season, stamped_at=at, xg_model=model)


@pytest.fixture
def gh(monkeypatch):
    """A fake release: ``remote`` holds asset digests; every gh call is recorded in order."""
    state = {"remote": {}, "calls": [], "manifest": ""}

    def fake_gh(args):
        state["calls"].append(args[:2] + [a for a in args[2:] if not a.startswith("-")][-1:])
        if args[:2] == ["release", "download"]:
            return state["manifest"]
        return ""

    def upload(path, tag, *, repo):
        state["calls"].append(["upload", path.name])
        state["remote"][path.name] = publish._sha256(path)

    monkeypatch.setattr(publish, "_gh", fake_gh)
    monkeypatch.setattr(publish, "publish_file", upload)
    monkeypatch.setattr(publish, "_release_digests", lambda tag, repo: dict(state["remote"]))
    monkeypatch.setattr(ap, "upload_release_sidecars", lambda tag, **kw: state["calls"].append(["sidecars", tag]))
    monkeypatch.setattr(ap, "_sdv_py_source", lambda: "sportsdataverse/sportsdataverse-py@abcdef1234567890")
    monkeypatch.setattr(ap, "_producer_source", lambda: "sportsdataverse/fastRhockey-nhl-data@0")
    return state


def test_upload_sends_the_manifest_last_then_stamps(tmp_path, gh):
    tag = "nhl_goalie_gsax"
    _built(tmp_path, tag, 2023)
    _built(tmp_path, tag, 2024)
    sent = ap.upload_tag(tmp_path, tag, [2023, 2024])
    assert sent == [
        f"{tag}_2023.rds",
        f"{tag}_2023.csv",
        f"{tag}_2023.parquet",
        f"{tag}_2024.rds",
        f"{tag}_2024.csv",
        f"{tag}_2024.parquet",
        f"{tag}_manifest.json",
    ]
    assert gh["calls"][-1] == ["sidecars", tag]
    m = json.loads((tmp_path / tag / f"{tag}_manifest.json").read_text(encoding="utf-8"))
    assert m["version"] == "abcdef123456" and sorted(m["seasons"]) == ["2023", "2024"]
    for season, entry in m["seasons"].items():
        assert entry["rows"] == 1
        for name, digest in entry["files"].items():
            assert gh["remote"][name] == f"sha256:{digest}"


def test_an_unchanged_season_is_skipped_and_nothing_is_stamped(tmp_path, gh):
    tag = "nhl_goalie_gsax"
    _built(tmp_path, tag, 2024)
    ap.upload_tag(tmp_path, tag, [2024])
    gh["manifest"] = (tmp_path / tag / f"{tag}_manifest.json").read_text(encoding="utf-8")
    gh["calls"].clear()
    _built(tmp_path, tag, 2024)  # a rebuild: the rds write time differs, the parquet does not
    assert ap.upload_tag(tmp_path, tag, [2024]) == []
    assert [c[:2] for c in gh["calls"]] == [["release", "download"]]  # the manifest is read, nothing is sent
    # a changed season re-sends its files and a manifest that still carries the untouched season
    _built(tmp_path, tag, 2023)
    _built(tmp_path, tag, 2024, value=2.0)
    sent = ap.upload_tag(tmp_path, tag, [2023, 2024])
    assert f"{tag}_2024.parquet" in sent and sent[-1] == f"{tag}_manifest.json"


def test_held_seasons_never_upload(tmp_path, gh):
    tag = "nhl_special_teams_value"
    _built(tmp_path, tag, 2024)
    _built(tmp_path, tag, 2009)  # e.g. built by hand
    sent = ap.upload_tag(tmp_path, tag, [2009, 2024])
    assert not any("2009" in n for n in sent)
    m = json.loads((tmp_path / tag / f"{tag}_manifest.json").read_text(encoding="utf-8"))
    assert sorted(m["seasons"]) == ["2024"]


def test_dry_run_uploads_nothing(tmp_path, gh):
    tag = "nhl_team_ratings"
    _built(tmp_path, tag, 2024)
    sent = ap.upload_tag(tmp_path, tag, [2024], dry_run=True)
    assert sent[-1] == f"{tag}_manifest.json"
    assert not any(c[0] in ("upload", "sidecars") for c in gh["calls"])
    assert gh["remote"] == {}


def test_an_empty_rebuild_removes_the_stale_season(tmp_path):
    tag = "nhl_goalie_gsax"
    _built(tmp_path, tag, 2024)
    ap.write_tag_season(pl.DataFrame(), tmp_path, tag, 2024, stamped_at=dt.datetime(2026, 11, 30))
    assert not any(ap.asset_path(tmp_path, tag, 2024, f).exists() for f in ap.FORMATS)


# ----------------------------------------------------------------------------- impact builders and gate

IMPACT = ("nhl_goalie_gsax", "nhl_special_teams_value", "nhl_skater_rapm", "nhl_unit_ratings", "nhl_skater_war")


@pytest.fixture
def fake_impact(monkeypatch):
    """Each impact function returns a one-row frame naming itself, so a missing call shows as a missing tag."""
    called, seen = _Calls(), {}
    called.seen = seen
    scored = pl.DataFrame({"xg": [0.1]})

    def score(pbp, **kw):
        seen["score"] = kw
        return scored

    def stints(shifts, frame):
        seen.setdefault("stints", []).append(frame)
        return pl.DataFrame({"start_s": [0]})

    monkeypatch.setattr(importlib.import_module("sportsdataverse.nhl._impact_xg"), "score_shots", score)
    monkeypatch.setattr(importlib.import_module("sportsdataverse.nhl.nhl_rapm"), "build_stints", stints)
    for mod, fn in (
        ("nhl_gsax", "nhl_goalie_gsax"),
        ("nhl_special_teams", "nhl_special_teams_value"),
        ("nhl_rapm", "nhl_skater_rapm"),
        ("nhl_unit_ratings", "nhl_unit_ratings"),
        ("nhl_war", "nhl_skater_war"),
    ):

        def stub(pbp, shifts, _fn=fn, **kw):
            called.append(_fn)
            seen[_fn] = (pbp, kw)
            return pl.DataFrame(
                {"player_id": [1], "team": ["AAA"], "unit_ids": ["1-2-3"], "value": [0.5], "war": [0.5], "fn": [_fn]}
            )

        monkeypatch.setattr(importlib.import_module(f"sportsdataverse.nhl.{mod}"), fn, stub)
    return called


def test_build_impact_builds_every_impact_tag(fake_impact):
    inputs = _Inputs()
    inputs.frames["shifts"] = pl.DataFrame({"x": [1]})
    frames = ap.build_impact(2024, inputs, set(IMPACT))
    assert sorted(fake_impact) == sorted([*IMPACT, "nhl_unit_ratings"])  # the lines, then the pairs
    for t in IMPACT:
        assert frames[t]["fn"][0] == t and frames[t]["season"][0] == 2024
        assert frames[t].height == (2 if t == "nhl_unit_ratings" else 1)
    assert frames["nhl_unit_ratings"]["unit_type"].to_list() == ["forward_line", "defense_pair"]
    assert {a.tag for a in ap.ANALYTICS if a.family == "impact" and not a.blocked} == set(IMPACT)
    with pytest.raises(ValueError, match="no impact builder"):
        ap.build_impact(2024, inputs, {"nhl_nope"})


def test_tied_skaters_keep_one_order(fake_impact, monkeypatch):
    """2013 has 33 skaters whose place among equals changed from one build to the next."""
    inputs = _Inputs()
    inputs.frames["shifts"] = pl.DataFrame({"x": [1]})
    war = pl.DataFrame({"player_id": [9, 5, 7, 3], "war": [2.0, 0.1, 0.1, 0.1]})
    module = importlib.import_module("sportsdataverse.nhl.nhl_war")
    for frame in (war, war.reverse()):
        monkeypatch.setattr(module, "nhl_skater_war", lambda *a, _f=frame, **k: _f)
        out = ap.build_impact(2024, inputs, {"nhl_skater_war"})["nhl_skater_war"]
        assert out["player_id"].to_list() == [9, 3, 5, 7]


@pytest.mark.parametrize("xg_model", ap.XG_MODELS)
def test_the_impact_tables_share_one_scoring_one_set_of_stints_and_one_rapm(fake_impact, xg_model):
    inputs = _Inputs()
    inputs.frames |= {"shifts": pl.DataFrame({"x": [1]}), "rosters": pl.DataFrame({"r": [1]})}
    ap.build_impact(2024, inputs, set(IMPACT), xg_model=xg_model)
    seen = fake_impact.seen
    assert len(seen["stints"]) == 1 and fake_impact.count("nhl_skater_rapm") == 1
    for t in IMPACT:
        pbp, kw = seen[t]
        assert pbp is seen["stints"][0] and kw["xg_scored"] is True and kw["xg_model"] == xg_model
        assert ("_stints" in kw) == (t != "nhl_goalie_gsax")
        assert ("_rapm" in kw) == (t in ("nhl_unit_ratings", "nhl_skater_war"))
    assert seen["nhl_skater_rapm"][1]["strength_states"] == ["5v5"]
    v2 = xg_model == "v2"  # v2 reads the committed boosters and the rosters; v1 the release's, and neither
    assert seen["score"]["model_dir"] == (ap.MODEL_DIR if v2 else None)
    assert (seen["score"]["players"] is inputs.frames["rosters"]) == v2
    assert seen["nhl_unit_ratings"][1]["players"] is inputs.frames["rosters"]  # real lines need the positions


def test_a_table_built_alone_asks_for_nothing_it_does_not_need(fake_impact):
    inputs = _Inputs()
    inputs.frames["shifts"] = pl.DataFrame({"x": [1]})
    assert set(ap.build_impact(2024, inputs, {"nhl_goalie_gsax"})) == {"nhl_goalie_gsax"}
    assert fake_impact == ["nhl_goalie_gsax"] and "stints" not in fake_impact.seen
    assert set(ap.build_impact(2024, inputs, {"nhl_unit_ratings"})) == {"nhl_unit_ratings"}  # RAPM is not published


def test_the_shot_model_is_named_from_its_own_manifest(monkeypatch):
    meta = json.loads((ap.MODEL_DIR / "xg_v2_meta.json").read_text(encoding="utf-8"))
    assert ap.shot_model_files("v2") == (ap.MODEL_DIR, f"v2 {meta['version']}")
    # the committed v1 file names none, so a build that reads it says so instead of publishing unlabeled
    monkeypatch.setattr(importlib.import_module("sportsdataverse.nhl.nhl_xg"), "ensure_xg_models", lambda d: d)
    with pytest.raises(ValueError, match="names no version"):
        ap.shot_model_files("v1", ap.MODEL_DIR)


def test_v2_is_the_default_shot_model():
    defaults = [inspect.signature(f).parameters["xg_model"].default for f in (ap.build, ap.build_impact)]
    workflow = (ap.REPO_ROOT / ".github" / "workflows" / "nhl_analytics.yml").read_text(encoding="utf-8")
    assert defaults == ["v2", "v2"] and "default: 'v2'" in workflow and "inputs.xg_model || 'v2'" in workflow


def test_every_season_scores_with_the_files_the_label_was_read_from(fake_impact, tmp_path, monkeypatch):
    """The release can change during a long build, so it is asked once and not for each season."""
    files, asked = tmp_path / "models", []
    files.mkdir()
    (files / "xg_model_meta.json").write_text('{"version": "A"}', encoding="utf-8")
    monkeypatch.setattr(
        importlib.import_module("sportsdataverse.nhl.nhl_xg"), "ensure_xg_models", lambda d: asked.append(d) or files
    )
    monkeypatch.setattr(ap, "check_sdv_py_pin", lambda: None)
    monkeypatch.setattr(ap, "check_frame", lambda *a, **k: None)
    inputs, used = _Inputs(), []
    inputs.frames["shifts"] = pl.DataFrame({"x": [1]})
    build_impact = ap.build_impact
    monkeypatch.setattr(ap, "build_impact", lambda *a, **k: used.append(k["model_dir"]) or build_impact(*a, **k))
    ap.build([2023, 2024], {"nhl_goalie_gsax"}, tmp_path, inputs=inputs, xg_model="v1", log=lambda *_: None)
    assert asked == [None] and used == [files, files]
    built = pl.read_parquet_metadata(ap.asset_path(tmp_path, "nhl_goalie_gsax", 2024, "parquet"))
    assert built["xg_model"] == "v1 A"


def test_an_upload_of_an_earlier_build_needs_the_package_it_was_built_with(tmp_path, monkeypatch):
    tag, uploaded = "nhl_team_ratings", []
    monkeypatch.setattr(ap, "upload_tag", lambda out, tag, *a, **k: uploaded.append(tag))
    argv = ["--seasons", "2024", "--only", tag, "--out", str(tmp_path), "--no-build", "--upload"]
    manifest = tmp_path / tag / ap.manifest_name(tag)
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"source": "sportsdataverse/sportsdataverse-py@other"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="built with sportsdataverse/sportsdataverse-py@other"):
        ap.main(argv)
    assert uploaded == []
    manifest.write_text(json.dumps({"source": ap._sdv_py_source()}), encoding="utf-8")
    assert ap.main(argv) == 0 and uploaded == [tag]


def _manifest(tmp_path, tag):
    return (tmp_path / tag / f"{tag}_manifest.json").read_text(encoding="utf-8")


def test_a_season_with_no_recorded_model_is_refused_like_a_second_model(tmp_path, gh):
    """It could be either model. The other seasons must be uploaded with it, all built with one."""
    tag = "nhl_skater_rapm"
    _built(tmp_path, tag, 2023)
    ap.upload_tag(tmp_path, tag, [2023])
    old = json.loads(_manifest(tmp_path, tag))
    del old["seasons"]["2023"]["xg_model"]  # written before the files named their model
    gh["manifest"] = json.dumps(old)
    before = dict(gh["remote"])
    _built(tmp_path, tag, 2024, model="v2 B")
    with pytest.raises(RuntimeError, match=r"no shot model is recorded for \['2023'\]"):
        ap.upload_tag(tmp_path, tag, [2024])
    gh["manifest"] = json.dumps({"seasons": {}})  # on the release and in no manifest
    with pytest.raises(RuntimeError, match=r"no shot model is recorded for \['2023'\]"):
        ap.upload_tag(tmp_path, tag, [2024])
    _built(tmp_path, tag, 2024, model=None)  # an unlabeled file coming in
    gh["manifest"] = json.dumps(old | {"seasons": {"2023": old["seasons"]["2023"] | {"xg_model": "v1 A"}}})
    with pytest.raises(RuntimeError, match=r"no shot model is recorded for \['2024'\]"):
        ap.upload_tag(tmp_path, tag, [2024])
    assert gh["remote"] == before
    _built(tmp_path, tag, 2023, model="v2 B")
    _built(tmp_path, tag, 2024, model="v2 B")
    assert ap.upload_tag(tmp_path, tag, [2023, 2024])[-1] == f"{tag}_manifest.json"


def test_a_switch_of_model_that_stopped_halfway_can_be_finished(tmp_path, gh, monkeypatch):
    """The files that went up are not sent again, and the manifest still has to say what they are."""
    tag = "nhl_skater_rapm"
    for season in (2023, 2024):
        _built(tmp_path, tag, season)
    ap.upload_tag(tmp_path, tag, [2023, 2024])
    gh["manifest"] = _manifest(tmp_path, tag)
    for season in (2023, 2024):
        _built(tmp_path, tag, season, value=2.0, model="v2 B")
    upload = publish.publish_file

    def stops(name):
        def send(path, tag, *, repo):
            if path.name == name:
                raise OSError("the run was cut")
            upload(path, tag, repo=repo)

        return send

    monkeypatch.setattr(publish, "publish_file", stops(f"{tag}_2024.rds"))  # 2023 is up
    with pytest.raises(OSError, match="cut"):
        ap.upload_tag(tmp_path, tag, [2023, 2024])
    monkeypatch.setattr(publish, "publish_file", stops(f"{tag}_manifest.json"))  # everything but the manifest is up
    with pytest.raises(OSError, match="cut"):
        ap.upload_tag(tmp_path, tag, [2023, 2024])
    monkeypatch.setattr(publish, "publish_file", upload)
    _built(tmp_path, tag, 2023, value=2.0, model="v2 B")  # rebuilt: another rds, the same parquet
    assert ap.upload_tag(tmp_path, tag, [2023, 2024]) == [f"{tag}_manifest.json"]
    seasons = json.loads(_manifest(tmp_path, tag))["seasons"]
    assert {e["xg_model"] for e in seasons.values()} == {"v2 B"}
    for entry in seasons.values():
        assert all(gh["remote"][name] == f"sha256:{digest}" for name, digest in entry["files"].items())
    gh["manifest"] = _manifest(tmp_path, tag)
    assert ap.upload_tag(tmp_path, tag, [2023, 2024]) == []


def test_a_manifest_that_cannot_be_read_stops_the_upload(tmp_path, gh, monkeypatch):
    """Read as "no manifest", it would lose the other seasons and let two shot models onto one release."""
    tag = "nhl_team_ratings"
    _built(tmp_path, tag, 2023)
    ap.upload_tag(tmp_path, tag, [2023])
    _built(tmp_path, tag, 2024)
    before, fake = dict(gh["remote"]), publish._gh

    def down(args):
        if args[:2] == ["release", "download"]:
            raise subprocess.CalledProcessError(1, args)
        return fake(args)

    monkeypatch.setattr(publish, "_gh", down)
    with pytest.raises(subprocess.CalledProcessError):
        ap.upload_tag(tmp_path, tag, [2024])
    assert gh["remote"] == before
    # files and no manifest: a run that stopped before its last upload can be finished
    del gh["remote"][f"{tag}_manifest.json"]
    assert ap.upload_tag(tmp_path, tag, [2024])[-1] == f"{tag}_manifest.json"


def test_the_manifest_names_each_seasons_shot_model_and_refuses_two(tmp_path):
    ok, tag = pl.DataFrame({"player_id": [1], "xg_rapm": [0.1]}), "nhl_skater_rapm"
    ap.write_tag_season(ok, tmp_path, tag, 2024, stamped_at=dt.datetime(2026, 12, 13), xg_model="v2 B")
    seasons = json.loads(ap.write_manifest(tmp_path, tag, [2024], {}, source="s", producer="p").read_text())["seasons"]
    assert seasons["2024"]["xg_model"] == "v2 B"
    old = {"seasons": {"2023": {"rows": 1, "source": "s", "xg_model": "v1 A"}}}
    with pytest.raises(RuntimeError, match="mix shot models"):
        ap.write_manifest(tmp_path, tag, [2024], old, source="s", producer="p")


def test_check_frame_refuses_empty_nonfinite_and_duplicate_tables():
    ok = pl.DataFrame({"player_id": [1, 2], "xg_rapm": [0.1, -0.1]})
    ap.check_frame(ok, "nhl_skater_rapm", 2024)
    ap.check_frame(pl.DataFrame(), "nhl_team_ratings", 2024)  # a pregame table may be empty (no game dates)
    with pytest.raises(ValueError, match="0 rows"):
        ap.check_frame(pl.DataFrame(), "nhl_skater_rapm", 2024)
    with pytest.raises(ValueError, match="NaN/inf"):
        ap.check_frame(ok.with_columns(xg_rapm=pl.Series([0.1, float("nan")])), "nhl_skater_rapm", 2024)
    with pytest.raises(ValueError, match="NaN/inf"):
        ap.check_frame(ok.with_columns(xg_rapm=pl.Series([float("inf"), 0.0])), "nhl_team_ratings", 2024)
    with pytest.raises(ValueError, match="duplicate"):
        ap.check_frame(ok.with_columns(player_id=pl.lit(1)), "nhl_skater_rapm", 2024)
    two = ok.with_columns(war=pl.Series([1.0, float("nan")]))  # NaN in the second float column only
    with pytest.raises(ValueError, match="1 NaN/inf"):
        ap.check_frame(two, "nhl_skater_war", 2024)
    for tag in ("nhl_skater_war", "nhl_goalie_gsax", "nhl_special_teams_value"):
        with pytest.raises(ValueError, match="duplicate"):
            ap.check_frame(ok.with_columns(player_id=pl.lit(1)), tag, 2024)
    units = pl.DataFrame({"team": ["AAA", "BBB"], "unit_ids": ["1-2-3", "1-2-3"], "unit_value": [1.0, 2.0]})
    ap.check_frame(units, "nhl_unit_ratings", 2024)  # the same trio on two teams is two units
    with pytest.raises(ValueError, match="duplicate"):
        ap.check_frame(units.with_columns(team=pl.lit("AAA")), "nhl_unit_ratings", 2024)


def test_completed_season_row_floors(monkeypatch):
    monkeypatch.setattr(ap, "MIN_ROWS", REAL_MIN_ROWS)
    floor = REAL_MIN_ROWS["nhl_skater_rapm"]
    over = pl.DataFrame({"player_id": range(floor), "xg_rapm": [0.0] * floor})
    under = over.head(floor - 1)
    done, live = dt.date(2025, 7, 1), dt.date(2025, 6, 30)
    ap.check_frame(over, "nhl_skater_rapm", 2025, today=done)
    with pytest.raises(ValueError, match="completed-season floor"):
        ap.check_frame(under, "nhl_skater_rapm", 2025, today=done)
    ap.check_frame(under, "nhl_skater_rapm", 2025, today=live)  # a season still in play is not floored
    ap.check_frame(under.head(1), "nhl_team_ratings", 2024, today=done)  # pregame: no floor
    assert set(REAL_MIN_ROWS) == set(ap.ROW_KEYS)  # every impact and EDGE table has a floor


# ----------------------------------------------------------------------------- EDGE


@pytest.fixture
def fake_edge(monkeypatch):
    """``nhl_edge_season`` stand-in: two ids in the regular season, one of them in the playoffs."""
    calls = []

    def season_table(season, kind="skater", *, game_type=2):
        calls.append((season, kind, game_type))
        ids = [1, 2] if game_type == 2 else [2]
        key = "team_id" if kind == "team" else "player_id"
        n = len(ids)
        return pl.DataFrame(
            {
                "season": [season] * n,
                "game_type": [game_type] * n,
                key: ids,
                "top_speed": [35.0, 36.0][-n:],
                "distance_km": [300.0, 400.0][-n:],
                "speed_bursts_20": [10, 20][-n:],
                "oz_time_pct": [0.4, 0.5][-n:],
            }
        )

    monkeypatch.setattr(importlib.import_module("sportsdataverse.nhl.nhl_edge_season"), "nhl_edge_season", season_table)
    return calls


def test_edge_tables_hold_both_game_types_and_the_value_only_the_regular_season(tmp_path, fake_edge):
    report = ap.build([2021, 2024], set(ap.EDGE_KEYS), tmp_path, inputs=_Inputs(), log=lambda *_: None)
    assert fake_edge == [(2024, k, g) for k in ("skater", "goalie", "team") for g in (2, 3)]  # each page read once
    assert {t: r[2024] for t, r in report.items()} == {
        "nhl_edge_skater_season": 3,
        "nhl_edge_goalie_season": 3,
        "nhl_edge_team_season": 3,
        "nhl_edge_skating_value": 2,
    }
    assert all("starts in 2022" in r[2021] for r in report.values())
    skaters = pl.read_parquet(ap.asset_path(tmp_path, "nhl_edge_skater_season", 2024, "parquet"))
    assert skaters.select("player_id", "game_type").rows() == [(1, 2), (2, 2), (2, 3)]
    value = pl.read_parquet(ap.asset_path(tmp_path, "nhl_edge_skating_value", 2024, "parquet"))
    assert dict(value.select("player_id", "skating_value_rank").iter_rows()) == {1: 2, 2: 1}


def test_the_skating_value_alone_reads_only_the_regular_season(fake_edge):
    assert set(ap.build_edge(2024, {"nhl_edge_skating_value"})) == {"nhl_edge_skating_value"}
    assert fake_edge == [(2024, "skater", 2)]
    with pytest.raises(ValueError, match="no EDGE builder"):
        ap.build_edge(2024, {"nhl_nope"})


def test_an_edge_table_is_keyed_by_game_type_and_never_empty():
    row = pl.DataFrame({"team_id": [10, 10], "game_type": [2, 3]})
    ap.check_frame(row, "nhl_edge_team_season", 2024)
    with pytest.raises(ValueError, match="duplicate"):
        ap.check_frame(row.with_columns(game_type=pl.lit(2)), "nhl_edge_team_season", 2024)
    with pytest.raises(ValueError, match="0 rows"):
        ap.check_frame(row.clear(), "nhl_edge_team_season", 2024)


def test_build_stops_before_writing_a_bad_table(tmp_path, fake_impact, monkeypatch):
    inputs = _Inputs()
    inputs.frames["shifts"] = pl.DataFrame({"x": [1]})
    monkeypatch.setattr(ap, "check_sdv_py_pin", lambda: None)
    monkeypatch.setattr(ap, "shot_model_files", lambda *_: (tmp_path, "v1 A"))  # the release is not asked in a test
    rapm = importlib.import_module("sportsdataverse.nhl.nhl_rapm")
    monkeypatch.setattr(
        rapm, "nhl_skater_rapm", lambda pbp, shifts, **_: pl.DataFrame({"player_id": [1], "v": [float("nan")]})
    )
    with pytest.raises(ValueError, match="NaN/inf"):
        ap.build([2024], {"nhl_skater_rapm"}, tmp_path, inputs=inputs, log=lambda *_: None)
    assert not list(tmp_path.rglob("*.parquet"))


def test_with_season_refuses_another_season():
    assert ap._with_season(pl.DataFrame({"x": [1]}), 2024)["season"].to_list() == [2024]
    assert ap._with_season(pl.DataFrame({"season": ["2024"]}), 2024)["season"].to_list() == [2024]
    with pytest.raises(ValueError, match="is not 2024"):
        ap._with_season(pl.DataFrame({"season": [20232024]}), 2024)


def test_rapm_builds_only_from_the_locked_sdv_py(tmp_path, monkeypatch):
    sha = "a" * 40
    lock = tmp_path / "uv.lock"
    lock.write_text(f'source = {{ git = "https://github.com/sportsdataverse/sportsdataverse-py?branch=main#{sha}" }}\n')
    monkeypatch.setattr(ap, "_sdv_py_source", lambda: f"sportsdataverse/sportsdataverse-py@{sha}")
    ap.check_sdv_py_pin(lock)
    monkeypatch.setattr(ap, "_sdv_py_source", lambda: "sportsdataverse/sportsdataverse-py@" + "b" * 40)
    with pytest.raises(SystemExit, match="uv sync --frozen"):
        ap.check_sdv_py_pin(lock)
    with pytest.raises(SystemExit):  # build() runs the check before any input is loaded
        ap.build([2024], {"nhl_unit_ratings"}, tmp_path, inputs=object(), log=lambda *_: None)


def test_upload_plan_gates_a_file_from_an_earlier_build(tmp_path):
    bad = pl.DataFrame({"player_id": [1, 1], "xg_rapm": [0.1, 0.2]})
    ap.write_tag_season(bad, tmp_path, "nhl_skater_rapm", 2024, stamped_at=dt.datetime(2026, 12, 13))
    with pytest.raises(ValueError, match="duplicate"):
        ap.plan_upload(tmp_path, "nhl_skater_rapm", [2024], {})


def test_manifest_records_the_source_per_season(tmp_path):
    ok = pl.DataFrame({"player_id": [1], "xg_rapm": [0.1]})
    ap.write_tag_season(ok, tmp_path, "nhl_skater_rapm", 2024, stamped_at=dt.datetime(2026, 12, 13), xg_model="v1 A")
    prev = {"seasons": {"2023": {"rows": 1, "source": "old@1", "xg_model": "v1 A"}}}
    path = ap.write_manifest(tmp_path, "nhl_skater_rapm", [2024], prev, source="new@2", producer="p@0")
    seasons = json.loads(path.read_text())["seasons"]
    assert seasons["2024"]["source"] == "new@2" and seasons["2023"]["source"] == "old@1"
