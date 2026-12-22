#!/usr/bin/env bash

# set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source /opt/anaconda3-2024.10-1/etc/profile.d/conda.sh
conda activate act

cd "${REPO_ROOT}"

# One run at a time. GGIR can take days; a second run writing the same output
# folders caused duplicate rows before. The lock is released when this script
# and everything it started have exited.
# If flock or the lock file is unavailable the run goes ahead unlocked.
mkdir -p logs
if command -v flock >/dev/null 2>&1 && { exec 9>"logs/.cron.lock"; } 2>/dev/null; then
  flock -n 9
  if [[ $? -eq 1 ]]; then
    echo "$(date '+%F %T') boost-act cron.sh: previous run still going; skipping this run." >&2
    exit 0
  fi
fi

git pull --ff-only

if [[ -z "${BOOST_TOKEN:-}" ]]; then
  echo "BOOST_TOKEN is required. Aborting." >&2
  exit 1
fi

SYSTEM="${BOOST_SYSTEM:-vosslnxft}"
DAYS_AGO="${DAYS_AGO:-30}"

mkdir -p "logs/${SYSTEM}"
LOG_FILE="logs/${SYSTEM}/$(date +%Y%m%d_%H%M%S).log"
export LOG_FILE
python -m act.main --daysago "${DAYS_AGO}" --token "${BOOST_TOKEN}" --system "${SYSTEM}" >> "${LOG_FILE}" 2>&1

# No auto-commit: GGIR outputs are written to the LSS share (outside this repo),
# and run logs live under logs/ which is git-ignored. Auto-committing logs used
# to diverge the box from the fork and break `git pull --ff-only` on the next run.
