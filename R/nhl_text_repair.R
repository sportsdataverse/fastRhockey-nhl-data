## Repair of double-encoded text ("MontrÃ©al" -> "Montréal") in the compiled tables.
##
## Raw finals captured before fastRhockey #118 (2026-11-30) carry some shiftcharts names encoded
## twice, and they reach shifts and the pbp built from shifts. R twin of
## python/nhl_data_build/mojibake.py; `tests/test_mojibake_r_parity.py` holds the two to the same
## answers. A correct string is left as is.

# The whole-string repair lives in fastRhockey; stop when it is missing rather than inside the
# per-dataset tryCatch, where that would skip every dataset with only a warning.
if (!exists(".fix_mojibake", envir = asNamespace("fastRhockey"), inherits = FALSE)) {
  stop("fastRhockey has no .fix_mojibake: reinstall sportsdataverse/fastRhockey (>= #118).", call. = FALSE)
}
.fix_mojibake <- utils::getFromNamespace(".fix_mojibake", "fastRhockey")

repair_text_cols <- function(df) {
  latin <- function(s) {
    cp <- utf8ToInt(s)
    isTRUE(all(cp < 128L | (cp >= 0xA0L & cp <= 0x24FL) | (cp >= 0x1E00L & cp <= 0x1EFFL) |
      (cp >= 0x2000L & cp <= 0x206FL)))
  }
  for (col in names(df)) {
    v <- df[[col]]
    if (!is.character(v)) next
    # Repair each distinct non-ASCII value once and map it back (a season of pbp has ~1M rows).
    u <- unique(v[!is.na(v) & grepl("[^\\x01-\\x7f]", v, perl = TRUE)])
    if (length(u) == 0L) next
    f <- .fix_mojibake(u)
    # text can mix a correct and a broken name ("ON: Tim St\u00fctzle; OFF: ..."): repair it word by
    # word, keeping a word's repair only when it is Latin script. The appended space keeps a trailing
    # space, which strsplit() would drop.
    mixed <- which(f == u & grepl(" ", u, fixed = TRUE))
    f[mixed] <- vapply(strsplit(paste0(u[mixed], " "), " ", fixed = TRUE), function(p) {
      r <- .fix_mojibake(p)
      keep <- vapply(r, latin, logical(1))
      paste(ifelse(keep, r, p), collapse = " ")
    }, character(1))
    i <- match(v, u)
    hit <- !is.na(i)
    v[hit] <- f[i[hit]]
    df[[col]] <- v
  }

  df
}

