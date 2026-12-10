"""NFS/LSS copystat EPERM must not roll back a successful data copy."""
from __future__ import annotations

import logging
import shutil

from act.tests.test_content_guard import BODY, _make_save, _rdss, _rec


def _deny_copystat(*args, **kwargs):
    raise PermissionError(1, "Operation not permitted")


def test_copystat_eperm_does_not_roll_back(temp_study_roots, monkeypatch, caplog):
    save = _make_save(temp_study_roots)
    _rdss(temp_study_roots, "1101 (2025-01-01)RAW.csv", BODY)
    monkeypatch.setattr(shutil, "copystat", _deny_copystat)

    incoming = [dict(_rec("1101 (2025-01-01)RAW.csv"), study="int")]
    with caplog.at_level(logging.WARNING):
        out = save._process_subject_transaction("8001", incoming)

    dest = temp_study_roots["int"] / "sub-8001" / "accel" / "ses-1" / "sub-8001_ses-1_accel.csv"
    assert out
    assert dest.read_bytes() == BODY
    assert [r["filename"] for r in save.manifest["8001"]] == ["1101 (2025-01-01)RAW.csv"]
    assert "copystat_skipped" in caplog.text
    assert "rename_failed" not in caplog.text
