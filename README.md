# **fastRhockey-nhl-data** <a href='https://fastRhockey.sportsdataverse.org/'><img alt="fastRhockey hex logo" src='https://raw.githubusercontent.com/sportsdataverse/fastRhockey/main/logo.png' align="right" width="20%" min-width="100px"/></a>

**Season-level NHL data (play-by-play, box scores, shifts, rosters and more), rebuilt daily in season and read by the `fastRhockey` R package and `sportsdataverse` for Python.**

<!-- badges: start -->

[![daily build](https://img.shields.io/github/actions/workflow/status/sportsdataverse/fastRhockey-nhl-data/daily_nhl_python.yml?branch=main&label=daily%20build&logo=github&style=for-the-badge)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/daily_nhl_python.yml?query=branch%3Amain)
[![tests](https://img.shields.io/github/actions/workflow/status/sportsdataverse/fastRhockey-nhl-data/tests.yml?branch=main&label=tests&logo=github&style=for-the-badge)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/tests.yml?query=branch%3Amain)
[![orphan scripts](https://img.shields.io/github/actions/workflow/status/sportsdataverse/fastRhockey-nhl-data/orphan_scripts.yml?branch=main&label=orphan%20scripts&logo=github&style=for-the-badge)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/orphan_scripts.yml?query=branch%3Amain)
[![License: CC BY 4.0](https://img.shields.io/badge/License-CC%20BY%204.0-blue.svg?style=for-the-badge)](https://github.com/sportsdataverse/fastRhockey-nhl-data/blob/main/LICENSE)
[![Contributors](https://img.shields.io/github/contributors/sportsdataverse/fastRhockey-nhl-data?style=for-the-badge)](https://github.com/sportsdataverse/fastRhockey-nhl-data/graphs/contributors)
[![GitHub stars](https://img.shields.io/github/stars/sportsdataverse/fastRhockey-nhl-data?logo=github&style=for-the-badge)](https://github.com/sportsdataverse/fastRhockey-nhl-data)
[![X Follow](https://img.shields.io/twitter/follow/SportsDataverse?color=blue&label=%40SportsDataverse&logo=x&style=for-the-badge)](https://x.com/SportsDataverse)

<!-- badges: end -->

## **fastRhockey NHL workflow diagram**

[`fastRhockey-nhl-raw`](https://github.com/sportsdataverse/fastRhockey-nhl-raw) stores one JSON file per game. This repository compiles those files into
one table per season and publishes them as GitHub releases on
[`sportsdataverse-data`](https://github.com/sportsdataverse/sportsdataverse-data/releases).

```mermaid
flowchart TB;
    subgraph A[fastRhockey-nhl-raw];
        direction TB;
        A1[scripts/daily_nhl_scraper.sh]-->A2[R/scrape_nhl_raw.R];
    end;

    subgraph B[fastRhockey-nhl-data];
        direction TB;
        B1[scripts/daily_nhl_python_processor.sh]-->B2[python -m nhl_data_build.season];
        B3[scripts/daily_nhl_R_processor.sh]-.unscheduled twin.->B4[R/nhl_data_creation.R];
    end;

    subgraph C[sportsdataverse Releases];
        direction TB;
        C1[nhl_pbp_full];
        C2[nhl_pbp_lite];
        C3[nhl_team_boxscores];
        C4[nhl_player_boxscores];
        C5[nhl_rosters];
        C6[nhl_schedules];
    end;

    A-->B;
    B-->C1;
    B-->C2;
    B-->C3;
    B-->C4;
    B-->C5;
    B-->C6;

    click C1 "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pbp_full" _blank;
    click C2 "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pbp_lite" _blank;
    click C3 "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_team_boxscores" _blank;
    click C4 "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_player_boxscores" _blank;
    click C5 "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_rosters" _blank;
    click C6 "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_schedules" _blank;

```

## **What it produces**

Each release holds its season files as `parquet`, `rds` and `csv`. A season is the year it ends in: 2027 is 2026-27. The
`parquet` files of the season tables are also committed here under `nhl/`. The pregame snapshots are `parquet` only, and
the EDGE tables are in their releases only.

| Release tag | What it holds | Seasons | R | Python |
|---|---|---|---|---|
| [`nhl_pbp_full`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pbp_full) | Every play, line changes included, with expected goals and win probability | 2010 to current | `load_nhl_pbp()` | `load_nhl_pbp()`, `load_nhl_pbp_full()` |
| [`nhl_pbp_lite`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pbp_lite) | The same plays without line changes | 2010 to current | `load_nhl_pbp_lite()` | `load_nhl_pbp_lite()` |
| [`nhl_schedules`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_schedules) | One row per game | 2010 to current | `load_nhl_schedule()` | `load_nhl_schedule()`, `load_nhl_schedules()` |
| [`nhl_team_boxscores`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_team_boxscores) | One row per team per game | 2010 to current | `load_nhl_team_box()` | `load_nhl_team_boxscore()`, `load_nhl_team_boxscores()` |
| [`nhl_player_boxscores`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_player_boxscores) | One row per player per game | 2010 to current | `load_nhl_player_box()` | `load_nhl_player_boxscore()`, `load_nhl_player_boxscores()` |
| [`nhl_skater_boxscores`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_skater_boxscores) | One row per skater per game | 2010 to current | `load_nhl_skater_box()` | `load_nhl_skater_boxscores()` |
| [`nhl_goalie_boxscores`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_goalie_boxscores) | One row per goalie per game | 2010 to current | `load_nhl_goalie_box()` | `load_nhl_goalie_boxscores()` |
| [`nhl_rosters`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_rosters) | Team rosters | 2010 to current | `load_nhl_rosters()` | `load_nhl_rosters()` |
| [`nhl_game_rosters`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_game_rosters) | Who dressed for each game | 2010 to current | `load_nhl_game_rosters()` | `load_nhl_game_rosters()` |
| [`nhl_shifts`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_shifts) | Every shift | 2010 to current | `load_nhl_shifts()` | `load_nhl_shifts()` |
| [`nhl_scoring`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_scoring) | Goals and assists | 2010 to current | `load_nhl_scoring()` | `load_nhl_scoring()` |
| [`nhl_penalties`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_penalties) | Penalties | 2010 to current | `load_nhl_penalties()` | `load_nhl_penalties()` |
| [`nhl_shootout`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_shootout) | Shootout attempts | 2010 to current | `load_nhl_shootout()` | `load_nhl_shootout()` |
| [`nhl_shots_by_period`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_shots_by_period) | Shots by period | 2010 to current | `load_nhl_shots_by_period()` | `load_nhl_shots_by_period()` |
| [`nhl_linescore`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_linescore) | Goals by period | 2010 to current | `load_nhl_linescore()` | `load_nhl_linescore()` |
| [`nhl_three_stars`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_three_stars) | The three stars of each game | 2010 to current | `load_nhl_three_stars()` | `load_nhl_three_stars()` |
| [`nhl_officials`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_officials) | Referees and linesmen | 2010 to current | `load_nhl_officials()` | `load_nhl_officials()` |
| [`nhl_scratches`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_scratches) | Players scratched from each game | 2010 to current | `load_nhl_scratches()` | `load_nhl_scratches()` |
| [`nhl_game_info`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_game_info) | Venue, attendance and other game details | 2010 to current | `load_nhl_game_info()` | `load_nhl_game_info()` |
| [`nhl_pregame_snapshots`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pregame_snapshots) | Probable goalies and injuries before each game | 2027 to current | — | `load_nhl_pregame_snapshots()` |
| [`minor_hockey_transactions`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/minor_hockey_transactions) | AHL, ECHL and SPHL recalls, loans, reassignments, signings, releases and injured reserve | 2027 to current | — | `load_minor_hockey_transactions()` |
| [`nhl_edge_team_season`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_edge_team_season) | NHL EDGE season numbers by team | 2022 to current | — | — |
| [`nhl_edge_skater_season`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_edge_skater_season) | NHL EDGE season numbers by skater | 2022 to current | — | — |
| [`nhl_edge_goalie_season`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_edge_goalie_season) | NHL EDGE season numbers by goalie | 2022 to current | — | — |
| [`nhl_edge_skating_value`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_edge_skating_value) | A skating rating built from NHL EDGE numbers | 2022 to current | — | — |

### **Minor-league transactions**

`bash scripts/minor_transactions.sh` saves the latest AHL, ECHL and SPHL transactions to
`nhl/minor_transactions/` and publishes them to `minor_hockey_transactions`. The leagues serve only their
latest 50 rows, so the history starts on 2026-12-26 and a row nobody saw in time cannot be fetched later; a cron
on the droplet runs it four times a day, all year. `transaction_type`, the time and `other_team` are
empty on a row that was only ever seen in the feed's short form; `description` is always there.

### **Pregame snapshots**

`python -m nhl_data_build.pregame` compiles fastRhockey-nhl-raw's `nhl/pregame/{END_YEAR}/*.json`
(probes every 30 minutes on game days, only state changes kept) into
`nhl/pregame_snapshots/parquet/nhl_pregame_snapshots_{END_YEAR}.parquet`, one row per state interval,
and both daily call sites publish it to `nhl_pregame_snapshots`. Capture started 2026-11-25; there is
no earlier history and none can be backfilled.

Read it as of a decision time `t`, never past it: a state is known iff
`valid_from <= t < valid_to` (null `valid_to` = still current).
`sportsdataverse.espn_snapshots.pregame_state_as_of(df, pl.col("start_time_utc") - pl.duration(hours=3))`
applies that rule per game. The compile prints the coverage numbers each run (ESPN events bridged,
games with both goalies known at puck drop minus 3 h, rows without an NHL player id, longest gap
between probes). `R/nhl_pregame_snapshots.R` is the R twin of the compile; a parity test requires both to
write the same table on a real captured day.

| Column | Type | Meaning |
|---|---|---|
| `season` | Int32 | END year (2027 = 2026-27) |
| `game_date` | Utf8 | ET game date |
| `game_id` | Int64 | NHL game id, bridged from the ESPN event by ET date + both team abbreviations; null when the bridge fails |
| `espn_event_id` | Int64 | ESPN event id |
| `start_time_utc` | Datetime(UTC) | scheduled puck drop (ESPN) |
| `team_id`, `team_abbr` | Int64, Utf8 | NHL team |
| `kind` | Utf8 | `probable_goalie` or `injury` |
| `player_id` | Int64 | NHL player id by folded name against the season roster (then the last three seasons' rosters, when the name is unique league-wide); null when ambiguous or unknown |
| `espn_athlete_id`, `player_name` | Int64, Utf8 | ESPN's id and name, always present |
| `status` | Utf8 | goalie: `Expected` / `Confirmed`; injury: `Out`, `Day-To-Day`, `Injured Reserve`, ... |
| `valid_from` | Datetime(UTC) | first capture that showed this state |
| `valid_to` | Datetime(UTC) | first capture that no longer showed it; null while current |
| `source` | Utf8 | `espn_scoreboard` / `espn_injuries` |

## **Usage**

### **Load the data**

In R:

```r
library(fastRhockey)

pbp <- load_nhl_pbp(seasons = 2027)
player_box <- load_nhl_player_box(seasons = 2025:2027)
```

In Python:

```python
from sportsdataverse.nhl import load_nhl_pbp

pbp = load_nhl_pbp(seasons=[2027])
```

### **Rebuild it**

| Command | What it does |
|---|---|
| `bash scripts/daily_nhl_python_processor.sh -s 2027 -e 2027` | Builds the season tables for the range, **publishes the releases** and commits the files |
| `uv run python -m nhl_data_build.season -s 2027 -e 2027 --final-dir <raw>/nhl/json/final --out-dir <folder>` (from `python/`) | Builds a season locally and publishes nothing |
| `NHL_DATA_ARGS="-s 2027 --final-dir <raw>/nhl/json/final" bash scripts/nhl_data.sh 02 05` | Runs the numbered stages you name. Always name them: stages take different arguments, and stage 19 **publishes** |

- **The processor needs a local copy of `fastRhockey-nhl-raw`.** Set `NHL_RAW_FINAL_DIR` to its `nhl/json/final` folder and `NHL_RAW_PREGAME_DIR` to its `nhl/pregame` folder.
- **Reprocess or recreate:** a build always starts from the stored JSON in `fastRhockey-nhl-raw` and never calls the NHL API. To fetch a game again, run the scraper there.
- **Python builds the data.** `scripts/daily_nhl_R_processor.sh` runs the older R build as a fallback.
- **Two places run the daily build:** that script and `daily_nhl_python.yml`. Change both together.

## **Repository layout**

<!-- BEGIN GENERATED: layout -->

```
fastRhockey-nhl-data/
├── R/   # R pipeline stages and publish toolchain
│   ├── 0000_create_fastRhockey_releases_init.R
│   ├── build_xg_model.R
│   ├── compress_pbp_data.R
│   ├── nhl_data_creation.R
│   └── run_summary.R
├── README_files/
│   └── figure-gfm/
├── data/   # committed datasets
├── docs/   # explainers, model reports and dataset docs
│   └── models/
├── figures/   # generated figures
├── hockeyR/
│   ├── R/
│   ├── data/
│   ├── inst/
│   ├── man/
│   ├── pkgdown/
│   └── vignettes/
├── logs/   # per-run logs (gitignored where large)
├── models/   # model artifacts, cards and the registry
├── nhl/
│   ├── game_info/
│   ├── game_rosters/
│   ├── goalie_box/
│   ├── linescore/
│   ├── officials/
│   ├── pbp/
│   ├── pbp_lite/
│   ├── penalties/
│   └── … 11 more
├── python/   # Python pipeline stages, numbered in build order
│   ├── nhl_data_build/
│   ├── nhl_data_01_fetch.py
│   ├── nhl_data_02_pbp_creation.py
│   ├── nhl_data_03_skater_box_creation.py
│   ├── nhl_data_04_goalie_box_creation.py
│   ├── nhl_data_05_team_box_creation.py
│   ├── nhl_data_06_game_info_creation.py
│   ├── nhl_data_07_game_rosters_creation.py
│   ├── nhl_data_08_shifts_creation.py
│   ├── nhl_data_09_scoring_creation.py
│   ├── nhl_data_10_penalties_creation.py
│   ├── nhl_data_11_scratches_creation.py
│   ├── nhl_data_12_linescore_creation.py
│   ├── nhl_data_13_three_stars_creation.py
│   ├── nhl_data_14_officials_creation.py
│   ├── nhl_data_15_shots_by_period_creation.py
│   └── … 6 more
├── scripts/   # bash drivers (the daily/weekly entry points)
│   ├── daily_nhl_R_processor.sh
│   ├── daily_nhl_python_processor.sh
│   ├── nhl_data.sh
│   ├── nhl_models.sh
│   └── render_model_docs.sh
└── tests/   # test suite
    ├── fixtures/
    ├── test_extract_parity.py
    ├── test_fetch.py
    ├── test_model_manifest.py
    ├── test_model_registry.py
    ├── test_publish.py
    ├── test_r_python_parity.py
    ├── test_season.py
    ├── test_xg_report.py
    ├── test_xg_train.py
    └── test_xg_variant_merge.py
```

<!-- END GENERATED: layout -->

## **Reports & explainers**

<!-- BEGIN GENERATED: reports -->

| Report | What it is | Last updated |
|---|---|---|
| [Model registry](models/REGISTRY.md) | model | artifact | gates | retrain, one row per published model | 2026-09-01 |
| [Model reports & cards](docs/models/) | 1 files, one per item | uncommitted |

<!-- END GENERATED: reports -->

## **Automation & status**

<!-- BEGIN GENERATED: status -->

| workflow | schedule | last run |
|---|---|---|
| [![daily_nhl.yml](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/daily_nhl.yml/badge.svg)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/daily_nhl.yml) | on dispatch | 2026-07-22 |
| [![daily_nhl_python.yml](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/daily_nhl_python.yml/badge.svg)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/daily_nhl_python.yml) | daily 09:00 UTC in Oct-Dec; daily 09:00 UTC in Jan-Apr; daily 09:00 UTC in May-Jun | 2026-07-22 |
| [![orphan_scripts.yml](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/orphan_scripts.yml/badge.svg)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/orphan_scripts.yml) | on push / PR / dispatch | 2026-08-27 |
| [![tests.yml](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/tests.yml/badge.svg)](https://github.com/sportsdataverse/fastRhockey-nhl-data/actions/workflows/tests.yml) | on push / PR / dispatch | 2026-08-27 |

| release tag | assets | size | last publish |
|---|---:|---:|---|
| [`nhl_pbp_full`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pbp_full) | 55 | 8,990.2 MB | 2026-07-23 |
| [`nhl_pbp_lite`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_pbp_lite) | 64 | 4,945.3 MB | 2026-07-23 |
| [`nhl_team_boxscores`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_team_boxscores) | 55 | 4.3 MB | 2026-07-23 |
| [`nhl_player_boxscores`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_player_boxscores) | 55 | 93.8 MB | 2026-07-23 |
| [`nhl_rosters`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_rosters) | 55 | 14.7 MB | 2026-07-22 |
| [`nhl_schedules`](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nhl_schedules) | 61 | 21.4 MB | 2026-07-22 |

<!-- END GENERATED: status -->

## **Consumers**

The packages that read what this repo produces:

- **R:** [fastRhockey](https://fastRhockey.sportsdataverse.org): docs at <https://fastRhockey.sportsdataverse.org>
- **Python:** [`sportsdataverse.nhl`](https://github.com/sportsdataverse/sportsdataverse-py): docs at <https://py.sportsdataverse.org>

Related repositories:

- [fastRhockey-nhl-raw data repository (source: NHL API)](https://github.com/sportsdataverse/fastRhockey-nhl-raw)
- [fastRhockey-pwhl-raw data repository (source: HockeyTech API)](https://github.com/sportsdataverse/fastRhockey-pwhl-raw)
- [fastRhockey-pwhl-data repository (source: HockeyTech API)](https://github.com/sportsdataverse/fastRhockey-pwhl-data)
- [fastRhockey-data legacy repository (archived; sources: NHL Stats API + PHF)](https://github.com/sportsdataverse/fastRhockey-data)

## **Stage inventory**

Every numbered pipeline stage in `python/` (auto-listed; run subsets with the `scripts/*.sh` drivers by number or name):

- `python/nhl_data_01_fetch.py`
- `python/nhl_data_02_pbp_creation.py`
- `python/nhl_data_03_skater_box_creation.py`
- `python/nhl_data_04_goalie_box_creation.py`
- `python/nhl_data_05_team_box_creation.py`
- `python/nhl_data_06_game_info_creation.py`
- `python/nhl_data_07_game_rosters_creation.py`
- `python/nhl_data_08_shifts_creation.py`
- `python/nhl_data_09_scoring_creation.py`
- `python/nhl_data_10_penalties_creation.py`
- `python/nhl_data_11_scratches_creation.py`
- `python/nhl_data_12_linescore_creation.py`
- `python/nhl_data_13_three_stars_creation.py`
- `python/nhl_data_14_officials_creation.py`
- `python/nhl_data_15_shots_by_period_creation.py`
- `python/nhl_data_16_shootout_creation.py`
- `python/nhl_data_17_pbp_lite_creation.py`
- `python/nhl_data_18_player_box_creation.py`
- `python/nhl_data_19_publish.py`
- `python/nhl_model_01_xg_5v5.py`
- `python/nhl_model_02_xg_st.py`
- `python/nhl_model_03_xg_v2.py`

## **Maintainer setup**

- **Python 3 with [uv](https://docs.astral.sh/uv/).** These are the checks `tests.yml` runs:

  ```sh
  uv sync --frozen --dev
  uv run --no-sync pytest -q
  uv run --no-sync ruff check python tests
  (for f in scripts/*.sh; do bash -n "$f" || exit 1; done)
  ```

- **Secrets (names only):** `SDV_GH_TOKEN` uploads to `sportsdataverse-data`; the built-in `GITHUB_TOKEN` commits to this repository.
- **The model registry** is [`models/REGISTRY.md`](models/REGISTRY.md). `scripts/nhl_models.sh` runs the expected-goals stages.
- **The expected-goals model's write-up** is [XG_MODEL.md](XG_MODEL.md), rendered from `XG_MODEL.Rmd`. Notes on retraining the bundled hockeyR models are in [hockeyR/RETRAIN.md](hockeyR/RETRAIN.md).
- Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) has the commit and pull request rules; run the checks above instead of its R package steps.

## **The SportsDataverse**

`fastRhockey-nhl-data` is part of the [SportsDataverse](https://sportsdataverse.org/), a set of
open-source packages for sports data. It builds the NHL data that `fastRhockey` and the Python package load.

| Package | Sport / Scope |
|---|---|
| [**cfbfastR**](https://cfbfastR.sportsdataverse.org/) | College football |
| [**hoopR**](https://hoopR.sportsdataverse.org/) | Men's basketball (NBA and NCAA) |
| [**wehoop**](https://wehoop.sportsdataverse.org/) | Women's basketball (WNBA and NCAA) |
| [**fastRhockey**](https://fastRhockey.sportsdataverse.org/) | Hockey (NHL and PWHL) |
| [**baseballr**](https://billpetti.github.io/baseballr/) | Baseball (MLB, MiLB, NCAA) |
| [**softballR**](https://github.com/sportsdataverse/softballR) | College softball |
| [**oddsapiR**](https://oddsapiR.sportsdataverse.org/) | Sports betting odds |
| [**recruitR**](https://recruitR.sportsdataverse.org/) | College football recruiting |
| [**usfootballR**](https://usfootballR.sportsdataverse.org/) | US soccer |
| [**cfbseedR**](https://cfbseedR.sportsdataverse.org/) · [**cfb4th**](https://cfb4th.sportsdataverse.org/) | CFB playoff simulation · fourth-down decisions |
| [**cfbplotR**](https://cfbplotR.sportsdataverse.org/) · [**sdvplotR**](https://sdvplotR.sportsdataverse.org/) · [**sportyR**](https://sportyR.sportsdataverse.org/) | Logos, colors, tables · playing surfaces |
| [**sportsdataverse-R**](https://r.sportsdataverse.org/) | Umbrella R metapackage |
| [**sportsdataverse-py**](https://py.sportsdataverse.org/) · [**sportsdataverse.js**](https://js.sportsdataverse.org/) | Python and Node.js |

See the full ecosystem at [sportsdataverse.org](https://sportsdataverse.org/).

## **Follow the [SportsDataverse](https://x.com/SportsDataverse) on X and star this repo**

[![X Follow](https://img.shields.io/twitter/follow/SportsDataverse?color=blue&label=%40SportsDataverse&logo=x&style=for-the-badge)](https://x.com/SportsDataverse)

[![GitHub stars](https://img.shields.io/github/stars/sportsdataverse/fastRhockey-nhl-data.svg?color=eee&logo=github&style=for-the-badge&label=Star%20fastRhockey--nhl--data&maxAge=2592000)](https://github.com/sportsdataverse/fastRhockey-nhl-data)

## **Our Authors**

- [Ben Howell](https://x.com/BenHowell71)
  <a href="https://x.com/BenHowell71" target="blank"><img src="https://img.shields.io/twitter/follow/BenHowell71?color=blue&label=%40BenHowell71&logo=x&style=for-the-badge" alt="@BenHowell71" /></a>
  <a href="https://github.com/BenHowell71" target="blank"><img src="https://img.shields.io/github/followers/BenHowell71?color=eee&logo=Github&style=for-the-badge" alt="@BenHowell71" /></a>

- [Saiem Gilani](https://x.com/saiemgilani)
  <a href="https://x.com/saiemgilani" target="blank"><img src="https://img.shields.io/twitter/follow/saiemgilani?color=blue&label=%40saiemgilani&logo=x&style=for-the-badge" alt="@saiemgilani" /></a>
  <a href="https://github.com/saiemgilani" target="blank"><img src="https://img.shields.io/github/followers/saiemgilani?color=eee&logo=Github&style=for-the-badge" alt="@saiemgilani" /></a>

Contributor: [Alyssa Longmuir](https://x.com/alyssastweeting).

## **Code of Conduct**

This project has a [Code of Conduct](CODE_OF_CONDUCT.md). By contributing, you agree to follow it.

## **Citations**

To cite this data in publications, please use:

```bibtex
@misc{fastRhockey_nhl_data,
  author = {Howell, Ben and Gilani, Saiem},
  title = {fastRhockey-nhl-data: NHL data for the SportsDataverse},
  url = {https://github.com/sportsdataverse/fastRhockey-nhl-data},
  year = {2026}
}
```

## **License**

The data in this repository and its releases is licensed under the [Creative Commons Attribution 4.0 International license (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/); see [LICENSE](LICENSE). You may share and adapt SportsDataverse's part of it for any purpose, including commercially, as long as you give credit. Suggested credit: "Data: SportsDataverse (sportsdataverse.org), CC BY 4.0."

The license covers SportsDataverse's rights in the data: how it was collected, cleaned, joined and modeled. It doesn't grant rights a source holds itself, such as league or team names and logos or a provider's own terms, and it doesn't cover betting lines or odds that appear in the data.

How this applies to private research, commercial use and upstream providers' terms: see [DATA-USE.md](https://github.com/sportsdataverse/sportsdataverse-data/blob/main/DATA-USE.md).
