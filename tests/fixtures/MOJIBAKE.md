# mojibake_strings.json

Real strings for `tests/test_mojibake_r_parity.py`, read on 2026-12-22 from the raw NHL captures
(`nhl/json/raw/{game_id}.json`) of fastRhockey-nhl-raw at `45313bb`.

- Games read: 1,266. The 952 of the 2020-21 season, 144 spread over 2009-10 to 2026-27, and 170 drawn at
  random from the regular seasons 2023-24 to 2026-27.
- Distinct strings with a non-ASCII character: 4,479.
- `broken`: all 405 that the repair changes (double-encoded shiftcharts names and lists of them). Two hold a
  correct and a broken name in the same cell.
- `correct`: 150 of the other 4,074, chosen at random, plus 10 more so that every accented letter seen is present.
