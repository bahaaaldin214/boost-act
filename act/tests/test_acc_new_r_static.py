"""Cheap static checks for act/core/acc_new.R (R is not available in CI/dev)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

R_FILE = Path(__file__).resolve().parents[1] / "core" / "acc_new.R"


def _strip_strings_and_comments(text: str) -> str:
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
        elif ch in "\"'`":
            quote = ch
            i += 1
            while i < n and text[i] != quote:
                i += 2 if text[i] == "\\" else 1
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def test_no_fatal_stop_on_missing_session():
    assert 'stop("No ses-' not in R_FILE.read_text()


def test_expected_features_present():
    text = R_FILE.read_text()
    for token in ("tryCatch", "GGIR_FORCE_RERUN", "force_rerun", "session_completed",
                  "try-error", "quit(save = \"no\", status = 1)", "part5_daysummary"):
        assert token in text, token


def test_brackets_balanced():
    code = _strip_strings_and_comments(R_FILE.read_text())
    for open_c, close_c in ("()", "{}", "[]"):
        assert code.count(open_c) == code.count(close_c), open_c
    depth = 0
    for ch in code:
        depth += (ch in "({[") - (ch in ")}]")
        assert depth >= 0
    assert depth == 0


def test_rscript_parses():
    rscript = shutil.which("Rscript")
    if not rscript:
        pytest.skip("Rscript not installed")
    proc = subprocess.run(
        [rscript, "-e", f'invisible(parse(file="{R_FILE.as_posix()}"))'],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
