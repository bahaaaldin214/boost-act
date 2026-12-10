"""Duplicate-content guard, resilience, and dup-group handling (no network)."""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
import types
from pathlib import Path

import pandas as pd
import pytest

from act.utils import fingerprint as fp_mod
from act.utils.save import Save


def _make_save(roots):
    save = Save.__new__(Save)
    save.INT_DIR = os.fspath(roots["int"])
    save.OBS_DIR = os.fspath(roots["obs"])
    save.RDSS_DIR = os.fspath(roots["rdss"])
    save.manifest_path = os.fspath(roots["int"].parent / "res" / "data.json")
    save.symlink = False
    save.matches = {}
    save.dupes = []
    save.manifest = {}
    save.subject_ids = None
    save.study_filter = None
    save.logger = logging.getLogger("act.utils.save")
    return save


@pytest.fixture(autouse=True)
def small_edge(monkeypatch):
    monkeypatch.setattr(Save, "FINGERPRINT_EDGE_BYTES", 16)


def _rdss(roots, name, content):
    path = roots["rdss"] / name
    path.write_bytes(content)
    return name


def _rec(fname, lab="1101", date="2025-01-01"):
    return {"labID": lab, "date": date, "filename": fname}


BODY = b"H" * 16 + b"m" * 40 + b"T" * 16  # 72 bytes > 2 * 16


# ---------------------------------------------------------------- fingerprint
def test_fingerprint_equal_identical_files(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_bytes(BODY)
    b.write_bytes(BODY)
    assert fp_mod.file_fingerprint(a, 16) == fp_mod.file_fingerprint(b, 16)
    fp = fp_mod.file_fingerprint(a, 16)
    assert fp["size"] == len(BODY)
    assert fp["algo"] == "size+sha256(head2MiB+tail2MiB)"


def test_fingerprint_differs_on_size_head_tail(tmp_path):
    base = tmp_path / "base.csv"
    base.write_bytes(BODY)
    ref = fp_mod.file_fingerprint(base, 16)
    variants = {
        "size": BODY + b"x",
        "head": b"X" + BODY[1:],
        "tail": BODY[:-1] + b"X",
    }
    for name, data in variants.items():
        path = tmp_path / f"{name}.csv"
        path.write_bytes(data)
        assert fp_mod.file_fingerprint(path, 16) != ref, name


def test_fingerprint_middle_change_not_detected_known_limitation(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_bytes(BODY)
    b.write_bytes(BODY[:30] + b"Z" + BODY[31:])
    assert fp_mod.file_fingerprint(a, 16) == fp_mod.file_fingerprint(b, 16)


def test_fingerprint_small_file_hashes_whole_file(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_bytes(b"abcdefghij")
    b.write_bytes(b"abcdefghiX")
    assert fp_mod.file_fingerprint(a, 16) != fp_mod.file_fingerprint(b, 16)


# ---------------------------------------------------------------- guard
def _stage_existing(save, roots, subject, content, fname, with_fp=False):
    path = roots["int"] / f"sub-{subject}" / "accel" / "ses-1" / f"sub-{subject}_ses-1_accel.csv"
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    record = {**_rec(fname), "run": 1, "study": "int", "subject_id": subject,
              "file_path": os.fspath(path)}
    if with_fp:
        record["fingerprint"] = save._file_fingerprint(path)
    save.manifest[subject] = [record]
    return path


def test_guard_skips_incoming_identical_to_existing_session(temp_study_roots, caplog):
    save = _make_save(temp_study_roots)
    _stage_existing(save, temp_study_roots, "8001", BODY, "1101 (2025-01-01)RAW.csv")
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", BODY)
    before = [r["filename"] for r in save.manifest["8001"]]

    incoming = [dict(_rec("1101 (2025-02-01)RAW.csv", date="2025-02-01"), study="int")]
    with caplog.at_level(logging.WARNING):
        out = save._process_subject_transaction("8001", incoming)

    assert out == []
    assert "skip_duplicate_content subject=8001" in caplog.text
    assert [r["filename"] for r in save.manifest["8001"]] == before
    accel = temp_study_roots["int"] / "sub-8001" / "accel"
    assert sorted(p.name for p in accel.iterdir()) == ["ses-1"]


def test_guard_skips_second_identical_incoming_in_same_run(temp_study_roots, caplog):
    save = _make_save(temp_study_roots)
    _rdss(temp_study_roots, "1101 (2025-01-01)RAW.csv", BODY)
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", BODY)
    incoming = [
        dict(_rec("1101 (2025-01-01)RAW.csv"), study="int"),
        dict(_rec("1101 (2025-02-01)RAW.csv", date="2025-02-01"), study="int"),
    ]
    with caplog.at_level(logging.WARNING):
        save._process_subject_transaction("8001", incoming)

    assert [r["filename"] for r in save.manifest["8001"]] == ["1101 (2025-01-01)RAW.csv"]
    assert "skip_duplicate_content" in caplog.text
    accel = temp_study_roots["int"] / "sub-8001" / "accel"
    assert sorted(p.name for p in accel.iterdir()) == ["ses-1"]


def test_guard_copies_non_duplicate_with_correct_session(temp_study_roots):
    save = _make_save(temp_study_roots)
    _stage_existing(save, temp_study_roots, "8001", BODY, "1101 (2025-01-01)RAW.csv")
    other = b"H" * 16 + b"m" * 40 + b"Q" * 16
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", other)

    incoming = [dict(_rec("1101 (2025-02-01)RAW.csv", date="2025-02-01"), study="int")]
    save._process_subject_transaction("8001", incoming)

    runs = {r["filename"]: r["run"] for r in save.manifest["8001"]}
    assert runs == {"1101 (2025-01-01)RAW.csv": 1, "1101 (2025-02-01)RAW.csv": 2}
    copied = temp_study_roots["int"] / "sub-8001" / "accel" / "ses-2" / "sub-8001_ses-2_accel.csv"
    assert copied.read_bytes() == other
    new_rec = [r for r in save.manifest["8001"] if r["run"] == 2][0]
    assert new_rec["fingerprint"] == save._file_fingerprint(copied)


def test_guard_blocks_ondisk_session_not_in_manifest(temp_study_roots, caplog):
    save = _make_save(temp_study_roots)
    stray = (temp_study_roots["int"] / "sub-8001" / "accel" / "ses-3"
             / "sub-8001_ses-3_accel.csv")
    stray.parent.mkdir(parents=True)
    stray.write_bytes(BODY)
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", BODY)

    incoming = [dict(_rec("1101 (2025-02-01)RAW.csv", date="2025-02-01"), study="int")]
    with caplog.at_level(logging.WARNING):
        save._process_subject_transaction("8001", incoming)

    assert "matches=disk:" in caplog.text
    assert not save.manifest.get("8001")
    accel = temp_study_roots["int"] / "sub-8001" / "accel"
    assert sorted(p.name for p in accel.iterdir()) == ["ses-3"]


def test_fingerprint_cached_and_not_recomputed(temp_study_roots, monkeypatch):
    save = _make_save(temp_study_roots)
    _stage_existing(save, temp_study_roots, "8001", BODY, "1101 (2025-01-01)RAW.csv")
    _rdss(temp_study_roots, "1101 (2025-01-01)RAW.csv", BODY)
    other = b"H" * 16 + b"m" * 40 + b"Q" * 16
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", other)

    calls = []
    real = Save._file_fingerprint

    def spy(self, path):
        calls.append(os.fspath(path))
        return real(self, path)

    monkeypatch.setattr(Save, "_file_fingerprint", spy)
    incoming = [dict(_rec("1101 (2025-02-01)RAW.csv", date="2025-02-01"), study="int")]
    save._process_subject_transaction("8001", incoming)

    # First run: existing staged file (cache fill) + the new source.
    assert len(calls) == 2
    assert all("fingerprint" in r for r in save.manifest["8001"])

    calls.clear()
    save._process_subject_transaction("8001", incoming)  # rerun, nothing new
    assert calls == []


def test_missing_staged_file_is_skipped_without_crash(temp_study_roots):
    save = _make_save(temp_study_roots)
    path = _stage_existing(save, temp_study_roots, "8001", BODY, "1101 (2025-01-01)RAW.csv")
    path.unlink()
    other = b"H" * 16 + b"m" * 40 + b"Q" * 16
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", other)
    incoming = [dict(_rec("1101 (2025-02-01)RAW.csv", date="2025-02-01"), study="int")]
    kept = save._drop_duplicate_content("8001", incoming)
    assert len(kept) == 1


def test_stale_cached_fingerprint_is_recomputed(temp_study_roots):
    save = _make_save(temp_study_roots)
    path = _stage_existing(save, temp_study_roots, "8001", BODY, "f.csv", with_fp=True)
    path.write_bytes(BODY + b"more")
    rec = save.manifest["8001"][0]
    assert save._record_fingerprint(rec)["size"] == len(BODY) + 4


def test_determine_run_drops_duplicate_content_before_numbering(temp_study_roots):
    save = _make_save(temp_study_roots)
    _rdss(temp_study_roots, "1101 (2025-01-01)RAW.csv", BODY)
    _rdss(temp_study_roots, "1101 (2025-02-01)RAW.csv", BODY)
    matches = {"8001": [_rec("1101 (2025-01-01)RAW.csv"),
                        _rec("1101 (2025-02-01)RAW.csv", date="2025-02-01")]}
    out = save._determine_run(matches)
    assert [(r["filename"], r["run"]) for r in out["8001"]] == [
        ("1101 (2025-01-01)RAW.csv", 1)
    ]


# ---------------------------------------------------------------- 1a / 1c
def _dup(lab, boost, fname="1369 (2025-06-26)RAW.csv", date="2025-06-26"):
    return {"lab_id": lab, "boost_id": boost, "filenames": [fname], "dates": [date]}


def test_existing_obs_ses1_sends_all_files_to_int(temp_study_roots):
    save = _make_save(temp_study_roots)
    obs = temp_study_roots["obs"] / "sub-7178" / "accel" / "ses-1" / "sub-7178_ses-1_accel.csv"
    obs.parent.mkdir(parents=True)
    obs.write_bytes(b"x")
    out = save._handle_and_merge_duplicates([_dup("1369", "7178"), _dup("1369", "8066")])
    assert "7178" not in out
    assert {r["study"] for r in out["8066"]} == {"int"}


def test_bad_dup_groups_skipped_not_raised(temp_study_roots, caplog):
    save = _make_save(temp_study_roots)
    dupes = [
        _dup("1369", "7178, 8066"),            # reached un-split
        _dup("1400", "7001"), _dup("1400", "7002"), _dup("1400", "8003"),  # 3 ids
        _dup("1500", "abc"), _dup("1500", "8010"),
        _dup("1600", "7600"), _dup("1600", "8600"),  # good
        _dup("1700", "8700"),                  # missing OBS
    ]
    with caplog.at_level(logging.WARNING):
        out = save._handle_and_merge_duplicates(dupes)
    assert set(out) == {"7600", "8600"}
    for lab in ("1369", "1400", "1500", "1700"):
        assert f"skip_dup_group lab_id={lab} reason=" in caplog.text


# ---------------------------------------------------------------- resilience
def test_save_continues_after_one_subject_fails(temp_study_roots, monkeypatch, caplog):
    save = _make_save(temp_study_roots)
    save.matches = {
        "8001": [_rec("a.csv")],
        "8002": [_rec("b.csv", lab="1102")],
        "bad": [_rec("c.csv", lab="1103")],
    }
    seen = []

    def fake_tx(self, subject_id, records):
        seen.append(subject_id)
        if subject_id == "8001":
            raise RuntimeError("boom")
        self.manifest[subject_id] = []

    monkeypatch.setattr(Save, "_process_subject_transaction", fake_tx)
    monkeypatch.setattr(Save, "_determine_run", lambda self, matches: matches)
    with caplog.at_level(logging.ERROR):
        save.save()
    assert seen == ["8001", "8002"]  # 'bad' dropped by _determine_study
    assert "subject=8001" in caplog.text and "subject=bad" in caplog.text


# ---------------------------------------------------------------- compare_ids
def test_compare_ids_dedupes_repeated_report_rows():
    path = Path(__file__).resolve().parents[1] / "utils" / "comparison_utils.py"
    spec = importlib.util.spec_from_file_location("comparison_utils_real2", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    comp = mod.ID_COMPARISONS(rdss_dir="/nonexistent", token="t")
    report = pd.DataFrame(
        [{"boost_id": "8001", "lab_id": "1101"}] * 3
        + [{"boost_id": "8002", "lab_id": "1102"}]
    )
    rdss = pd.DataFrame(
        [{"ID": "1101", "Date": "2025-01-01", "filename": "1101 (2025-01-01)RAW.csv"}]
    )
    comp._return_report = lambda: (report, pd.DataFrame())
    comp._rdss_file_list = lambda dups, daysago=None: (rdss, pd.DataFrame())
    result = comp.compare_ids()
    assert [m["filename"] for m in result["matches"]["8001"]] == [
        "1101 (2025-01-01)RAW.csv"
    ]
    assert "8002" not in result["matches"]


# ---------------------------------------------------------------- pipe
def _load_pipe(monkeypatch, fake_save, fake_gg):
    for name in ("act.utils.save", "act.core.gg"):
        mod = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, mod)
    sys.modules["act.utils.save"].Save = fake_save
    sys.modules["act.core.gg"].GG = fake_gg
    import act.utils.pipe as pipe_mod
    return importlib.reload(pipe_mod)


def test_run_pipe_save_failure_runs_ggir_then_reraises(tmp_path, monkeypatch):
    gg_calls = []

    class FakeSave:
        def __init__(self, **kw):
            pass

        def save(self):
            raise RuntimeError("save exploded")

        @staticmethod
        def remove_symlink_directories(dirs):
            pass

    class FakeGG:
        def __init__(self, **kw):
            gg_calls.append(kw)

        def run_gg(self):
            gg_calls.append("ran")

    pipe_mod = _load_pipe(monkeypatch, FakeSave, FakeGG)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "res").mkdir()
    (tmp_path / "res" / "data.json").write_text('{"keep": 1}')
    pipe_mod.Pipe._SYSTEM_PATHS["local"] = {
        "INT_DIR": str(tmp_path / "int"),
        "OBS_DIR": str(tmp_path / "obs"),
        "RDSS_DIR": str(tmp_path / "rdss"),
    }
    with pytest.raises(RuntimeError, match="save exploded"):
        pipe_mod.Pipe(token="t", daysago=1, system="local").run_pipe()

    assert gg_calls[0]["matched"] == {}
    assert gg_calls[0]["intdir"] == str(tmp_path / "int")
    assert gg_calls[1] == "ran"
    assert (tmp_path / "res" / "data.json").read_text() == '{"keep": 1}'
