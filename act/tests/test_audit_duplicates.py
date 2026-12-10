"""Read-only duplicate-session audit (tmp_path trees only)."""
from __future__ import annotations

import json

import pytest

from act.tools import audit_duplicates as ad
from act.utils import fingerprint as fp_mod


@pytest.fixture(autouse=True)
def small_edge(monkeypatch):
    monkeypatch.setattr(fp_mod, "FINGERPRINT_EDGE_BYTES", 8)


def put(root, sub, ses, content, name=None):
    d = root / f"sub-{sub}" / "accel" / f"ses-{ses}"
    d.mkdir(parents=True, exist_ok=True)
    f = d / (name or f"sub-{sub}_ses-{ses}_accel.csv")
    f.write_text(content)
    return f


def manifest_for(sub, runs):
    return {str(sub): [{"run": r, "file_path": f"/other/mount/{r}.csv"} for r in runs]}


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "act-int-ready"
    data = "A" * 40 + "BBBB"
    put(root, 8005, 4, data)
    put(root, 8005, 5, "Z" * 30)
    for s in (6, 7, 8):
        put(root, 8005, s, data)
    return root


def by_issue(rows, issue):
    return [r for r in rows if r["issue"] == issue]


def test_size_only_groups_are_suspected(tree):
    rows = ad.audit(str(tree), manifest_for(8005, [4, 5]))
    dups = by_issue(rows, "duplicate_size_only")
    assert sorted(r["ses"] for r in dups) == [4, 6, 7, 8]
    assert {r["original_ses"] for r in dups} == {4}
    assert all("suspected_size_only" in r["note"] for r in dups)
    assert all(r["fingerprint"] == "" for r in dups)


def test_fingerprint_groups_and_original(tree):
    rows = ad.audit(str(tree), manifest_for(8005, [5, 4]), fingerprint=True)
    dups = by_issue(rows, "duplicate_content")
    assert sorted(r["ses"] for r in dups) == [4, 6, 7, 8]
    assert {r["original_ses"] for r in dups} == {4}
    assert len({r["group_id"] for r in dups}) == 1
    assert [r for r in dups if r["note"] == "original"][0]["ses"] == 4


def test_original_prefers_manifest_known(tree):
    rows = ad.audit(str(tree), manifest_for(8005, [6]), fingerprint=True)
    assert {r["original_ses"] for r in by_issue(rows, "duplicate_content")} == {6}


def test_size_equal_different_content(tmp_path):
    root = tmp_path / "r"
    put(root, 1, 1, "A" * 40)
    put(root, 1, 2, "B" * 40)
    rows = ad.audit(str(root), fingerprint=True)
    assert not by_issue(rows, "duplicate_content")
    assert len(by_issue(rows, "size_equal_content_differs")) == 2
    assert ad.main(["--root", str(root), "--fingerprint"]) == 0
    assert ad.main(["--root", str(root)]) == 1  # size-only still suspects


def test_cached_fingerprint_reused(tree, monkeypatch):
    man = manifest_for(8005, [4, 5, 6, 7, 8])
    for rec in man["8005"]:
        run = rec["run"]
        f = tree / "sub-8005" / "accel" / f"ses-{run}" / f"sub-8005_ses-{run}_accel.csv"
        rec["fingerprint"] = fp_mod.file_fingerprint(str(f))
    calls = []
    real = ad.file_fingerprint
    monkeypatch.setattr(ad, "file_fingerprint", lambda *a, **k: calls.append(a) or real(*a, **k))
    rows = ad.audit(str(tree), man, fingerprint=True)
    assert not calls
    assert len(by_issue(rows, "duplicate_content")) == 4


def test_loose_dot_and_anomalies(tmp_path):
    root = tmp_path / "r"
    put(root, 2, 1, "x" * 10)
    accel = root / "sub-2" / "accel"
    (accel / "sub-2_ses-9_accel.csv").write_text("loose")
    (accel / "ses-1" / "._sub-2_ses-1_accel.csv").write_text("meta")
    (accel / "ses-3").mkdir()
    put(root, 2, 4, "a", name="a.csv")
    (accel / "ses-4" / "b.csv").write_text("b")
    rows = ad.audit(str(root))
    assert [r["path"] for r in by_issue(rows, "loose_flat_file")] == [str(accel / "sub-2_ses-9_accel.csv")]
    assert len(by_issue(rows, "appledouble_file")) == 1
    assert [r["ses"] for r in by_issue(rows, "ses_no_csv")] == [3]
    assert [r["ses"] for r in by_issue(rows, "ses_multiple_csv")] == [4]
    # ._ file is not counted as the ses-1 csv
    assert not by_issue(rows, "ses_multiple_csv")[0]["ses"] == 1
    assert ad.main(["--root", str(root)]) == 0  # anomalies alone exit 0


def test_manifest_mismatch_both_directions(tmp_path):
    root = tmp_path / "r"
    put(root, 3, 1, "a" * 5)
    put(root, 3, 2, "b" * 7)
    rows = ad.audit(str(root), manifest_for(3, [1, 9]))
    assert [r["ses"] for r in by_issue(rows, "ses_not_in_manifest")] == [2]
    assert [r["ses"] for r in by_issue(rows, "manifest_ses_missing_on_disk")] == [9]


def test_subject_filter_and_csv_and_exit_codes(tree, tmp_path, capsys):
    put(tree, 9000, 1, "q" * 3)
    man = tmp_path / "data.json"
    man.write_text(json.dumps(manifest_for(8005, [4, 5])))
    out = tmp_path / "audit.csv"
    code = ad.main(["--root", str(tree), "--manifest", str(man), "--out", str(out),
                    "--fingerprint", "--subjects", "8005"])
    assert code == 1
    text = out.read_text()
    assert text.startswith("subject,issue,ses,path,size,fingerprint,group_id,original_ses,in_manifest,note")
    assert "9000" not in text
    assert "subjects_scanned=1" in capsys.readouterr().out
    assert ad.main(["--root", str(tree), "--subjects", "9000"]) == 0
    assert ad.main(["--root", str(tmp_path / "nope")]) == 2
    assert ad.main(["--root", str(tree), "--manifest", str(tmp_path / "missing.json")]) == 2
    assert ad.main([]) == 2


def test_audit_is_read_only(tree):
    before = sorted(p.stat().st_mtime_ns for p in tree.rglob("*"))
    files = sorted(str(p) for p in tree.rglob("*"))
    ad.audit(str(tree), fingerprint=True)
    assert sorted(str(p) for p in tree.rglob("*")) == files
    assert sorted(p.stat().st_mtime_ns for p in tree.rglob("*")) == before
