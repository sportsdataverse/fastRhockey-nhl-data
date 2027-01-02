#!/usr/bin/env bash
# AHL, ECHL and SPHL transactions: save the latest rows, publish, commit.
#
# Cron (droplet, ET): 25 0,11,16,20 * * *   all year, clear of the 03:00 season build in
# this checkout. The feed keeps 50 rows per league, so a missed day can lose rows for good.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
rc=0
(cd python && ../.venv/bin/python -m nhl_data_build.minor_transactions --out-dir ../nhl --publish) || rc=1

# Commit even after a failed upload: these rows cannot be fetched again.
git add -- nhl/minor_transactions/parquet || rc=1
if ! git diff --cached --quiet -- nhl/minor_transactions; then
  git -c user.name="Github Action" -c user.email="action@github.com" \
    commit -qm "Minor-league transactions update [skip ci]" -- nhl/minor_transactions/parquet || rc=1
fi
if [ -n "$(git rev-list origin/main..HEAD 2>/dev/null)" ]; then
  git push -q origin HEAD:main || { git fetch -q origin main && git rebase -q --merge origin/main && git push -q origin HEAD:main; } || rc=1
fi
echo "=== minor-league transactions finished $(date -u +'%F %T')Z EXIT=${rc} ==="
exit "$rc"
