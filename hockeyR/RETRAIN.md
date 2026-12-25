# Retraining the bundled hockeyR models

This folder is a copy of the [hockeyR](https://github.com/danmorse314/hockeyR) package with its own expected-goals models,
retrained here in the current xgboost format because the original files can no longer be loaded. The fastRhockey model is
separate: see [XG_MODEL.md](../XG_MODEL.md).

`hockeyR/retrain_xg_models.R` retrains the vendored hockeyR 5v5 and
special-teams xgboost boosters on 14 seasons of hockeyR PBP data
(2010-11 through 2023-24), re-saves them as portable JSON, and rebuilds
`hockeyR/R/sysdata.rda` (boosters + feature-name vectors + penalty-shot
constant + `team_abbr_yearly` lookup).

Inputs:

- `../hockeyR-data/pbp_data/*.rds` — season PBP files from a checkout
  of [hockeyR-data](https://github.com/danmorse314/hockeyR-data) placed
  as a sibling of the `hockeyR/` directory (`_lite` files and
  2024-25 / 2025-26 seasons are excluded).
- `hockeyR/R/team_abbr_yearly.rds` — required; produced by
  `hockeyR/extract_team_abbr.R` (kept in the repo for that reason).
- `hockeyR/R/xg_model_ps.rds` — optional; falls back to the hardcoded
  constant extracted from the original `sysdata.rda`.

Outputs:

- `hockeyR/inst/extdata/xg_model_5v5.json`
- `hockeyR/inst/extdata/xg_model_st.json`
- `hockeyR/R/sysdata.rda`

**Prerequisites** (this is a LOCAL runbook, not a CI workflow — the training
input is a separate repo that is not checked out on a runner):

- R packages: `dplyr`, `purrr`, `tidyr`, `janitor`, `xgboost`.
- The `sportsdataverse/hockeyR-data` checkout as a **sibling of this repo**, so
  `../hockeyR-data/pbp_data/*.rds` resolves. Elsewhere? Set `HOCKEYR_PBP_DIR`.
  The script fails fast with that instruction if the directory is missing.
- Paths are relative to `hockeyR/`, so run it from there.

The script no longer carries a machine-specific `.libPaths(...)` line (it
hardcoded another machine's Windows library path, which made the retrain recipe
for a shipped model family unrunnable anywhere else). Set `HOCKEYR_LIB_PATH`
only if you need a non-default library.

```sh
cd hockeyR
Rscript retrain_xg_models.R

# input checkout elsewhere:
HOCKEYR_PBP_DIR=/path/to/hockeyR-data/pbp_data Rscript retrain_xg_models.R
```
