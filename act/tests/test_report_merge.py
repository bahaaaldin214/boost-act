"""Unit tests for multi-report boost↔lab merge (no network).

Loads comparison_utils by path so conftest's ID_COMPARISONS stub does not apply.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd

_PATH = Path(__file__).resolve().parents[1] / "utils" / "comparison_utils.py"
_SPEC = importlib.util.spec_from_file_location("comparison_utils_real", _PATH)
_MOD = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_MOD)
_merge = _MOD.ID_COMPARISONS._merge_report_frames


def test_merge_later_source_overrides_lab_conflict():
    a = pd.DataFrame(
        [
            {"boost_id": "8080", "lab_id": "9999", "_source": "obs:43327"},
            {"boost_id": "7222", "lab_id": "1417", "_source": "obs:43327"},
        ]
    )
    b = pd.DataFrame(
        [
            {"boost_id": "8080", "lab_id": "1501", "_source": "int:53846"},
        ]
    )
    merged = _merge([a, b])
    by_boost = {str(r.boost_id): str(r.lab_id) for r in merged.itertuples()}
    assert by_boost["8080"] == "1501"
    assert by_boost["7222"] == "1417"


def test_merge_skips_empty_lab():
    a = pd.DataFrame(
        [
            {"boost_id": "9002", "lab_id": "", "_source": "int:53846"},
            {"boost_id": "8078", "lab_id": "1433", "_source": "int:53846"},
        ]
    )
    merged = _merge([a])
    assert list(merged["boost_id"]) == ["8078"]


def test_normalize_id_cell_strips_float_dot_zero():
    assert _MOD._normalize_id_cell(8078.0) == "8078"
    assert _MOD._normalize_id_cell("nan") == ""
    assert _MOD._normalize_id_cell("7178, 8066") == "7178, 8066"


def test_merge_splits_combined_dual_enrollment_cell():
    """A '7178, 8066' cell plus a separate INT row for 8066 yields two clean ids."""
    obs = pd.DataFrame([{"boost_id": "7178, 8066", "lab_id": "1369", "_source": "obs:43327"}])
    intv = pd.DataFrame([{"boost_id": "8066", "lab_id": "1369", "_source": "int:53846"}])
    merged = _merge([obs, intv])
    by_boost = {str(r.boost_id): str(r.lab_id) for r in merged.itertuples()}
    assert by_boost == {"7178": "1369", "8066": "1369"}


def _return_report_with(frames):
    """Run _return_report on canned report frames (no network)."""
    comp = _MOD.ID_COMPARISONS.__new__(_MOD.ID_COMPARISONS)
    comp.report_sources = [("obs", i) for i in range(len(frames))]
    it = iter(frames)
    comp._fetch_report_csv = lambda project, report_id: next(it)
    return comp._return_report()


def test_return_report_routes_only_clean_obs_int_pairs_to_duplicates():
    """Combined cells become an OBS+INT pair; a lab shared by two INT ids is skipped."""
    obs = pd.DataFrame(
        [
            {"boost_id": "7178, 8066", "lab_id": "1369", "_source": "obs:43327"},
            {"boost_id": "7065", "lab_id": "1234", "_source": "obs:43327"},
            {"boost_id": "7222", "lab_id": "1417", "_source": "obs:43327"},
        ]
    )
    intv = pd.DataFrame(
        [
            {"boost_id": "8066", "lab_id": "1369", "_source": "int:53846"},
            {"boost_id": "8062", "lab_id": "1234", "_source": "int:53846"},
            {"boost_id": "8501", "lab_id": "1600", "_source": "int:53846"},
            {"boost_id": "8502", "lab_id": "1600", "_source": "int:53846"},
        ]
    )
    cleaned, dupes = _return_report_with([obs, intv])
    pairs = {(str(r.lab_id), str(r.boost_id)) for r in dupes.itertuples()}
    assert pairs == {("1369", "7178"), ("1369", "8066"), ("1234", "7065"), ("1234", "8062")}
    assert all(str(b).isdigit() for b in dupes["boost_id"])
    assert set(cleaned["boost_id"]) == {"7222"}


def test_rdss_recency_keeps_older_files_of_participants_with_new_ones(tmp_path):
    """A new visit pulls in that participant's older files; idle participants stay out."""
    from datetime import datetime, timedelta

    recent = (datetime.today() - timedelta(days=5)).strftime("%Y-%m-%d")
    for name in (
        "1234 (2025-01-10)RAW.csv",  # older visit of a participant with a new one
        f"1234 ({recent})RAW.csv",   # new visit
        "1300 (2025-02-01)RAW.csv",  # participant with nothing new
        "1234 (2024-01-01)RAW.csv",  # before study start: never kept
    ):
        (tmp_path / name).write_text("x")
    comp = _MOD.ID_COMPARISONS.__new__(_MOD.ID_COMPARISONS)
    comp.rdss_dir = str(tmp_path)
    out = comp._rdss_file_list(pd.DataFrame(), daysago=30)
    df = out[0] if isinstance(out, tuple) else out
    kept = sorted(df["filename"])
    assert kept == sorted(["1234 (2025-01-10)RAW.csv", f"1234 ({recent})RAW.csv"])
