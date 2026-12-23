"""Checks for cron.sh.

The behaviour tests run a copy of cron.sh in a temporary folder with stand-ins
for git and python, and with the conda lines removed, so nothing real is
pulled, staged or processed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

CRON_SH = Path(__file__).resolve().parents[2] / "cron.sh"
TOKEN = "not-a-real-token"

needs_lock_tools = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("flock") and Path("/proc/self/fd").is_dir()),
    reason="needs bash, flock and /proc",
)


def _wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def sandbox(tmp_path):
    repo = tmp_path / "repo"
    bindir = tmp_path / "bin"
    repo.mkdir()
    bindir.mkdir()

    kept = []
    for line in CRON_SH.read_text(encoding="utf-8").splitlines(keepends=True):
        if not line.startswith(("source ", "conda ")):
            kept.append(line)
    (repo / "cron.sh").write_text("".join(kept), encoding="utf-8")

    # The fake pipeline records its PID and runs until the "block" file is gone.
    stubs = {
        "git": 'echo pulled >> "${SANDBOX}/git_calls"\n',
        "python": 'echo $$ >> "${SANDBOX}/python_pids"\n'
        'while [[ -e "${SANDBOX}/block" ]]; do sleep 0.05; done\n',
    }
    for name, body in stubs.items():
        stub = bindir / name
        stub.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        stub.chmod(0o755)

    env = dict(os.environ)
    env.pop("BOOST_SYSTEM", None)
    env.update(
        PATH=f"{bindir}{os.pathsep}{env['PATH']}",
        SANDBOX=str(tmp_path),
        BOOST_TOKEN=TOKEN,
    )
    return tmp_path, ["bash", str(repo / "cron.sh")], env


def _lines(path):
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _run(command, env):
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)


def test_cron_sh_has_unix_line_endings():
    assert b"\r" not in CRON_SH.read_bytes()


def test_cron_sh_syntax():
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not installed")
    proc = subprocess.run([bash, "-n", str(CRON_SH)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@needs_lock_tools
def test_run_goes_ahead_when_the_lock_is_free(sandbox):
    root, command, env = sandbox
    for expected_runs in (1, 2):  # the lock is released after each run
        proc = _run(command, env)
        assert proc.returncode == 0, proc.stderr
        assert len(_lines(root / "python_pids")) == expected_runs
    assert not list((root / "repo" / "logs" / "vosslnxft").glob("*_SKIPPED.log"))


@needs_lock_tools
def test_overlapping_run_is_skipped_loudly(sandbox):
    root, command, env = sandbox
    (root / "block").touch()
    first = subprocess.Popen(
        command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        assert _wait_for(lambda: _lines(root / "python_pids"))
        second = _run(command, env)
        assert first.poll() is None, "the old run must not be killed"
    finally:
        (root / "block").unlink()
        first.wait(timeout=30)

    assert second.returncode == 75
    assert len(_lines(root / "python_pids")) == 1
    assert len(_lines(root / "git_calls")) == 1

    logs = list((root / "repo" / "logs" / "vosslnxft").glob("*_SKIPPED.log"))
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8")
    assert "RUN SKIPPED" in text
    assert f"held by PID {first.pid} (" in text
    assert "running for " in text
    assert f"lock taken by: PID {first.pid} on " in text
    assert "pgrep -af acc_new.R" in text
    assert "RUN SKIPPED" in second.stderr
    assert TOKEN not in text + second.stderr


@needs_lock_tools
def test_leftover_pipeline_process_is_named_as_holder(sandbox):
    root, command, env = sandbox
    (root / "block").touch()
    first = subprocess.Popen(
        command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        assert _wait_for(lambda: _lines(root / "python_pids"))
        first.kill()  # only cron.sh dies; the pipeline it started keeps going
        first.wait(timeout=30)
        second = _run(command, env)
    finally:
        (root / "block").unlink()

    assert second.returncode == 75
    pipeline_pid = _lines(root / "python_pids")[0]
    assert f"held by PID {pipeline_pid} (" in second.stderr
    assert f"held by PID {first.pid} (" not in second.stderr


@needs_lock_tools
def test_unusable_lock_file_does_not_block_the_run(sandbox):
    root, command, env = sandbox
    (root / "repo" / "logs" / ".cron.lock").mkdir(parents=True)
    proc = _run(command, env)
    assert proc.returncode == 0, proc.stderr
    assert len(_lines(root / "python_pids")) == 1
