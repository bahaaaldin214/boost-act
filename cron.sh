#!/usr/bin/env bash

# set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source /opt/anaconda3-2024.10-1/etc/profile.d/conda.sh
conda activate act

cd "${REPO_ROOT}"

SYSTEM="${BOOST_SYSTEM:-vosslnxft}"
mkdir -p "logs/${SYSTEM}"
LOCK_FILE="logs/.cron.lock"

# Say which process holds the lock and for how long. Prints process names only:
# the command line of a run contains the REDCap token.
describe_lock_holder() {
  local proc pid found=0
  for proc in /proc/[0-9]*; do
    [[ "${proc}/fd/9" -ef "${LOCK_FILE}" ]] || continue
    pid="${proc#/proc/}"
    found=1
    echo "  held by PID ${pid} ($(ps -o comm= -p "${pid}")), running for $(ps -o etime= -p "${pid}" | tr -d ' ') ([[dd-]hh:]mm:ss)"
  done
  [[ "${found}" -eq 1 ]] || echo "  holder not found in /proc"
  echo "  lock taken by: $(cat "${LOCK_FILE}")"
}

# One run at a time. GGIR can take days; a second run writing the same output
# folders caused duplicate rows before. The lock is held by this script and the
# Python process it starts, and is released when both have exited. The R
# processes Python starts do not hold it.
# A skipped run writes logs/<system>/<time>_SKIPPED.log and exits 75. The old
# run is never killed automatically.
# If flock or the lock file is unavailable the run goes ahead unlocked.
if command -v flock >/dev/null 2>&1 && { exec 9>>"${LOCK_FILE}"; } 2>/dev/null; then
  flock -n 9
  if [[ $? -eq 1 ]]; then
    exec 9>&-
    SKIP_LOG="logs/${SYSTEM}/$(date +%Y%m%d_%H%M%S)_SKIPPED.log"
    {
      echo "$(date '+%F %T') [ERROR] RUN SKIPPED: the previous boost-act run still holds the lock. Nothing was staged or processed."
      describe_lock_holder
      echo "  R does not hold the lock, so GGIR can keep running after the PIDs above are stopped."
      echo "  List it with: pgrep -af acc_new.R"
      echo "  If that run is stuck, stop those R processes as well as the PIDs above. Start cron.sh again only when pgrep prints nothing."
    } 2>&1 | tee "${SKIP_LOG}" >&2
    exit 75
  fi
  echo "PID $$ on $(hostname), started $(date '+%F %T')" > "${LOCK_FILE}"
fi

git pull --ff-only

if [[ -z "${BOOST_TOKEN:-}" ]]; then
  echo "BOOST_TOKEN is required. Aborting." >&2
  exit 1
fi

DAYS_AGO="${DAYS_AGO:-30}"

LOG_FILE="logs/${SYSTEM}/$(date +%Y%m%d_%H%M%S).log"
export LOG_FILE
python -m act.main --daysago "${DAYS_AGO}" --token "${BOOST_TOKEN}" --system "${SYSTEM}" >> "${LOG_FILE}" 2>&1

# No auto-commit: GGIR outputs are written to the LSS share (outside this repo),
# and run logs live under logs/ which is git-ignored. Auto-committing logs used
# to diverge the box from the fork and break `git pull --ff-only` on the next run.
