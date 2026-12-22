"""Static checks for cron.sh (it only runs on the lab Linux machine)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

CRON_SH = Path(__file__).resolve().parents[2] / "cron.sh"


def test_cron_sh_has_unix_line_endings():
    assert b"\r" not in CRON_SH.read_bytes()


def test_cron_sh_takes_the_run_lock_before_pulling():
    text = CRON_SH.read_text(encoding="utf-8")
    assert "flock -n 9" in text
    assert text.index("flock -n 9") < text.index("git pull --ff-only")
    # A missing flock binary must not block the run.
    assert "command -v flock" in text


def test_cron_sh_syntax():
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not installed")
    proc = subprocess.run([bash, "-n", str(CRON_SH)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
