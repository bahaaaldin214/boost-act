"""Checks for act/core/acc_new.R.

Static checks always run (CI has no R). The behaviour checks run the R driver
in act/tests/r/check_acc_new.R with a fake GGIR and are skipped when Rscript
is not installed.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
R_FILE = TESTS_DIR.parent / "core" / "acc_new.R"
R_DRIVER = TESTS_DIR / "r" / "check_acc_new.R"
R_MAIN_DRIVER = TESTS_DIR / "r" / "run_main_fake_ggir.R"


def test_missing_session_folder_is_not_fatal():
    text = R_FILE.read_text(encoding="utf-8")
    assert 'stop("No ses-' not in text
    assert "no_session_dir" in text
    assert "WARNING: skipping" in text


def test_script_only_runs_main_when_executed():
    text = R_FILE.read_text(encoding="utf-8")
    assert "sys.nframe() == 0L" in text
    # Libraries are loaded inside main() so tests can source() the file.
    head = text.split("main <- function()")[0]
    assert "library(GGIR)" not in head
    assert "library(optparse)" not in head


def test_r_files_have_unix_line_endings():
    for path in (R_FILE, R_DRIVER, R_MAIN_DRIVER):
        assert b"\r" not in path.read_bytes(), path


def test_acc_new_r_parses():
    rscript = shutil.which("Rscript")
    if not rscript:
        pytest.skip("Rscript not installed")
    proc = subprocess.run(
        [rscript, "-e", f'invisible(parse(file="{R_FILE.as_posix()}"))'],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_acc_new_r_behaviour_with_fake_ggir(tmp_path):
    rscript = shutil.which("Rscript")
    if not rscript:
        pytest.skip("Rscript not installed")
    proc = subprocess.run(
        [rscript, str(R_DRIVER), str(R_FILE), str(tmp_path / "work")],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ALL CHECKS PASSED" in proc.stdout


@pytest.mark.parametrize(
    "names, expected",
    [
        (["FAIL_accel.csv", "FAIL_accel.csv"], 1),  # nothing succeeded
        (["FAIL_accel.csv", "ok_accel.csv"], 0),  # partial failure is only reported
        (["ok_accel.csv", "ok_accel.csv"], 0),
        ([], 0),  # nothing to do
    ],
)
def test_acc_new_r_exit_status(tmp_path, names, expected):
    rscript = shutil.which("Rscript")
    if not rscript:
        pytest.skip("Rscript not installed")
    indir = tmp_path / "in"
    indir.mkdir()
    for number, name in enumerate(names, 1):
        session = indir / f"sub-T00{number}" / "accel" / "ses-1"
        session.mkdir(parents=True)
        (session / name).write_text("x\n", encoding="utf-8")
    proc = subprocess.run(
        [rscript, str(R_MAIN_DRIVER), str(R_FILE), str(indir), str(tmp_path / "out")],
        capture_output=True,
        text=True,
    )
    assert "==== GGIR run summary ====" in proc.stdout, proc.stdout + proc.stderr
    assert proc.returncode == expected, proc.stdout + proc.stderr
