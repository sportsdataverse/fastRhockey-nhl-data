## In-game win probability columns for nhl_pbp_full / nhl_pbp_lite.
##
## R twin of python/nhl_data_build/in_game_wp.py: `home_win_prob` and
## `away_win_prob` are appended after every existing column; rows and existing
## columns are unchanged. fastRhockey's game story scores the same released
## `nhl_in_game_wp.json` (`nhl_xg_models`) that sportsdataverse-py bundles, with
## the same home-ice prior, so the two pipelines publish the same values.
## `tests/test_in_game_wp_r_parity.py` holds them to that on a real game.
## NHL_PBP_IN_GAME_WP=0 leaves the columns out, as on the Python side.

WP_COLUMNS <- c("home_win_prob", "away_win_prob")
WP_INPUTS <- c(
  "period", "period_type", "home_score", "away_score", "game_seconds_remaining",
  "home_skaters", "away_skaters", "home_goalie_in", "away_goalie_in"
)

in_game_wp_enabled <- function() !identical(Sys.getenv("NHL_PBP_IN_GAME_WP", "1"), "0")

add_in_game_wp <- function(pbp) {
  pbp <- pbp[, setdiff(names(pbp), WP_COLUMNS), drop = FALSE]
  absent <- setdiff(WP_INPUTS, names(pbp))
  if (length(absent) > 0) {
    stop("in-game WP needs ", paste(absent, collapse = ", "), "; the pbp frame does not carry them", call. = FALSE)
  }
  model <- fastRhockey:::.nhl_gs_wp()
  home <- as.double(fastRhockey:::.nhl_gs_win_prob(pbp, fastRhockey:::.nhl_gs_prior(model), model))
  if (length(home) != nrow(pbp)) stop("in-game WP: ", length(home), " values for ", nrow(pbp), " plays", call. = FALSE)
  home[is.nan(home)] <- NA_real_ # an incomplete state scores NaN; publish it as missing
  pbp$home_win_prob <- home
  pbp$away_win_prob <- 1 - home
  pbp
}
