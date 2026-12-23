"""Find the GGIR result files of a session.

acc_new.R passes <session>/output_<ses> to GGIR as its output folder and GGIR
adds its own output_<ses> inside it, so current results are in

    <sub>/accel/<ses>/output_<ses>/output_<ses>/results      (current)

Older runs wrote one level higher, and still older ones wrote one folder for
all sessions of a participant:

    <sub>/accel/<ses>/output_<ses>/results                   (old)
    <sub>/accel/output_accel/results                         (old, all sessions)

Old results are only used when nothing exists in the current location, and
never without a warning.
"""
from __future__ import annotations

import glob
import logging
import os
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)

PERSON_PATTERN = "part5_personsummary_MM*.csv"
DAY_PATTERN = "part5_daysummary_MM*.csv"


class SessionResults(NamedTuple):
    session: str
    results_dir: str
    person: str
    day: Optional[str]
    quality: Optional[str]
    old_location: bool


def newest_file(folder: str, pattern: str) -> Optional[str]:
    """Return the most recently written match in ``folder``, or None."""
    matches = sorted(glob.glob(os.path.join(glob.escape(folder), pattern)))
    return max(matches, key=os.path.getmtime) if matches else None


def find_session_results(session_dir: str) -> Optional[SessionResults]:
    """Return the results of one ``ses-*`` folder, or None when it has none."""
    session = os.path.basename(os.path.normpath(session_dir))
    old_root = os.path.join(session_dir, f"output_{session}")
    current_root = os.path.join(old_root, f"output_{session}")
    current_dir = os.path.join(current_root, "results")
    old_dir = os.path.join(old_root, "results")
    current = newest_file(current_dir, PERSON_PATTERN)
    old = newest_file(old_dir, PERSON_PATTERN)

    if current:
        if old and os.path.getmtime(old) > os.path.getmtime(current):
            logger.warning(
                "%s: the old results location holds a newer file; using the current location %s",
                session_dir,
                current_dir,
            )
        results_dir, person = current_dir, current
    elif old and os.path.isdir(current_root):
        # GGIR ran with the current layout but did not finish. The old files
        # would hide that.
        logger.warning(
            "%s: the latest GGIR run has no results; ignoring older results in %s",
            session_dir,
            old_dir,
        )
        return None
    elif old:
        logger.warning("%s: using OLD results from %s", session_dir, old_dir)
        results_dir, person = old_dir, old
    else:
        return None

    quality = os.path.join(results_dir, "QC", "data_quality_report.csv")
    return SessionResults(
        session=session,
        results_dir=results_dir,
        person=person,
        day=newest_file(results_dir, DAY_PATTERN),
        quality=quality if os.path.isfile(quality) else None,
        old_location=results_dir == old_dir,
    )


def session_dirs(subject_dir: str) -> list[str]:
    """Return the ``accel/ses-*`` folders of one participant, sorted by name."""
    accel = os.path.join(subject_dir, "accel")
    if not os.path.isdir(accel):
        return []
    return [
        os.path.join(accel, name)
        for name in sorted(os.listdir(accel))
        if name.startswith("ses") and os.path.isdir(os.path.join(accel, name))
    ]


def find_old_combined_results(subject_dir: str) -> tuple[Optional[str], Optional[str]]:
    """Return (person, day) from the old all-sessions folder, or (None, None)."""
    folder = os.path.join(subject_dir, "accel", "output_accel", "results")
    return newest_file(folder, PERSON_PATTERN), newest_file(folder, DAY_PATTERN)
