"""Undo double-encoded text in compiled string columns — port of fastRhockey ``.fix_mojibake``.

Canonical R source: fastRhockey ``R/nhl_game_shifts.R`` (``.fix_mojibake``, #118); this repo's R build applies
it through ``R/nhl_text_repair.R``, held to this module by ``tests/test_mojibake_r_parity.py``. The NHL
shiftcharts endpoint serves some names double-encoded (UTF-8 read as latin-1 / cp1252 and
encoded again): ``Montréal Canadiens`` arrives as ``MontrÃ©al Canadiens`` and ``Slafkovský``
as ``SlafkovskÃ½``. fastRhockey repairs them at fetch time since 2026-11-30, but the raw finals
captured before that keep them, and they reach shifts and the pbp built from shifts
(``event_team``, ``players_on``/``players_off``, ``description``). A join on the team name then
drops every Montreal shift.

A non-ASCII string is repaired only when each character maps back to one byte (latin-1, or
cp1252 for 0x80-0x9F) and those bytes are valid UTF-8, and the result's non-ASCII characters
are Latin/Greek/Cyrillic letters or common punctuation. A correctly accented string fails the
round trip and is returned unchanged. Up to three layers are unwound. Text that fails as a whole (a
shift's ``players_on`` or a pbp ``description`` mixing correct and broken names) is repaired
word by word.
"""

from __future__ import annotations

import polars as pl

# Unicode blocks a repaired string may produce (R `.mojibake_ok`).
_OK = (
    (0x00A0, 0x024F),
    (0x0370, 0x03FF),
    (0x0400, 0x04FF),
    (0x1E00, 0x1EFF),
    (0x2000, 0x206F),
    (0x20A0, 0x20CF),
    (0x2100, 0x214F),
)


def _undo(v: str) -> str | None:
    if v.isascii():
        return None
    out = bytearray()
    for ch in v:
        cp = ord(ch)
        if cp < 256:
            b = cp
        else:
            try:
                enc = ch.encode("cp1252")
            except UnicodeEncodeError:
                return None
            b = enc[0]
        if b == 0:  # R strings cannot hold NUL, so R never reaches this; Python can
            return None
        out.append(b)
    try:
        return bytes(out).decode("utf-8")
    except UnicodeDecodeError:
        return None


def _plausible(v: str) -> bool:
    hi = [ord(c) for c in v if ord(c) >= 128]
    return bool(hi) and all(any(lo <= cp <= up for lo, up in _OK) for cp in hi)


# Blocks a word-by-word repair may produce: Latin only (NHL names are Latin script). The whole-string
# rule keeps fastRhockey's wider table; the word pass must not add Greek/Cyrillic false positives.
# Latin-1 Supplement, Latin Extended-A/B, Latin Extended Additional, General Punctuation (’ –).
_LATIN = ((0x00A0, 0x024F), (0x1E00, 0x1EFF), (0x2000, 0x206F))


def _latin(v: str) -> bool:
    return all(any(lo <= ord(c) <= up for lo, up in _LATIN) for c in v if ord(c) >= 128)


def _fix_whole(v: str) -> str:
    best = v
    cur: str | None = v
    for _ in range(3):
        cur = _undo(cur)
        if cur is None:
            break
        if _plausible(cur):
            best = cur
    return best


def fix_mojibake_str(v: str | None) -> str | None:
    """Repair one double-encoded string; anything that does not round-trip comes back as is."""
    if v is None:
        return None
    best = _fix_whole(v)
    if best == v and " " in v:
        # text can mix a correct name with a broken one ("ON: Tim Stützle; OFF: Leevi MerilÃ¤inen"):
        # repair it word by word, keeping a word's repair only when it is Latin script
        return " ".join(f if _latin(f := _fix_whole(w)) else w for w in v.split(" "))
    return best


def fix_mojibake_frame(df: pl.DataFrame) -> pl.DataFrame:
    """Repair every String column; only the distinct non-ASCII values are examined."""
    fixes = []
    for c, t in df.schema.items():
        if t != pl.String:
            continue
        vals = df.get_column(c).drop_nulls().unique()
        vals = vals.filter(~vals.str.contains(r"^[\x00-\x7f]*$"))
        mapping = {v: f for v in vals.to_list() if (f := fix_mojibake_str(v)) != v}
        if mapping:
            fixes.append(pl.col(c).replace(mapping))
    return df.with_columns(fixes) if fixes else df
