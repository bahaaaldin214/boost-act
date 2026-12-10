"""Quarantine planner (tmp_path trees only)."""
from __future__ import annotations

import csv
import datetime

import pytest

from act.tools import plan_dup_cleanup as pl
from act.utils import fingerprint as fp_mod

DATA = "A" * 40 + "BBBB"
TODAY = datetime.date(2026, 12, 9)


@pytest.fixture(autouse=True)
def small_edge(monkeypatch):
    monkeypatch.setattr(fp_mod, "FINGERPRINT_EDGE_BYTES", 8)
    monkeypatch.setattr(pl.datetime, "date", type("D", (datetime.date,), {"today": staticmethod(lambda: TODAY)}))


def put(root, sub, ses, content):
    d = root / f"sub-{sub}" / "accel" / f"ses-{ses}"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"sub-{sub}_ses-{ses}_accel.csv").write_text(content)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "study" / "act-int-ready"
    put(root, 8005, 4, DATA)
    put(root, 8005, 5, "Z" * 30)
    for s in (6, 7):
        put(root, 8005, s, DATA)
    put(root, 8010, 1, "A" * 20)
    put(root, 8010, 2, "B" * 20)
    put(root, 8020, 1, "only")
    (root / "sub-8005" / "accel" / "sub-8005_ses-9_accel.csv").write_text("loose")
    (root / "sub-8005" / "accel" / "ses-4" / "._x.csv").write_text("m")
    deriv = tmp_path / "out" / "derivatives" / "GGIR-3.2.6"
    for s in (4, 6, 7):
        (deriv / "sub-8005" / "accel" / f"ses-{s}" / f"output_ses-{s}").mkdir(parents=True)
        (deriv / "sub-8005" / "accel" / f"ses-{s}" / f"output_ses-{s}" / "r.csv").write_text("d")
    return root, deriv


def count(path):
    return sum(1 for p in path.rglob("*") if p.is_file())


def read(path):
    with open(path, newline="") as h:
        return list(csv.DictReader(h))


def rows_for(plan, **kw):
    return [p for p in plan if all(p[k] == v for k, v in kw.items())]


MAN = {"8005": [{"run": 4}, {"run": 5}]}


def test_plan_actions(tree):
    root, deriv = tree
    plan = pl.build_plan(str(root), MAN, derivatives_root=str(deriv))
    assert rows_for(plan, subject="8005", ses=4)[0]["action"] == "keep"
    for s in (6, 7):
        r = rows_for(plan, subject="8005", ses=s)[0]
        assert r["action"] == "quarantine" and r["keep_ses"] == 4
        assert r["derivative_paths"].endswith(f"ses-{s}")
    assert rows_for(plan, subject="8005", ses=5)[0]["reason"] == "only_copy"
    assert rows_for(plan, subject="8020", ses=1)[0]["action"] == "keep"
    for s in (1, 2):
        r = rows_for(plan, subject="8010", ses=s)[0]
        assert r["action"] == "keep" and r["reason"] == "size_equal_content_differs"
    review = [p for p in plan if p["action"] == "review"]
    assert [p["reason"] for p in review] == ["loose_unique_content_possible_unstaged_recording"]
    dots = rows_for(plan, reason="appledouble")
    assert len(dots) == 1 and dots[0]["action"] == "quarantine"


def test_no_manifest_member_note(tree):
    root, _ = tree
    plan = pl.build_plan(str(root), {"8005": []})
    keeper = rows_for(plan, subject="8005", ses=4)[0]
    assert "no_manifest_member" in keeper["reason"]


def test_dry_run_moves_nothing(tree, tmp_path):
    root, deriv = tree
    before = count(tmp_path)
    out = tmp_path / "plan.csv"
    assert pl.main(["--root", str(root), "--plan-out", str(out), "--derivatives-root", str(deriv)]) == 0
    assert out.exists() and count(tmp_path) == before + 2
    assert not (tmp_path / "study" / "_quarantine_dupes_2026-12-09").exists()


def test_apply_without_approval_refuses(tree, tmp_path):
    root, _ = tree
    before = count(tmp_path)
    assert pl.main(["--root", str(root), "--plan-out", str(tmp_path / "p.csv"), "--apply"]) == 2
    assert count(tmp_path) == before
    assert (root / "sub-8005" / "accel" / "ses-6").exists()


def test_apply_moves_preserving_structure(tree, tmp_path):
    root, deriv = tree
    before = count(tmp_path)
    out = tmp_path / "plan.csv"
    code = pl.main(["--root", str(root), "--plan-out", str(out), "--apply", "--i-have-lab-approval",
                    "--derivatives-root", str(deriv)])
    assert code == 0
    q = tmp_path / "study" / "_quarantine_dupes_2026-12-09" / "act-int-ready"
    for s in (6, 7):
        assert (q / "sub-8005" / "accel" / f"ses-{s}" / f"sub-8005_ses-{s}_accel.csv").exists()
        assert not (root / "sub-8005" / "accel" / f"ses-{s}").exists()
        assert (deriv / "sub-8005" / "accel" / f"ses-{s}").exists()  # derivs untouched
    for s in (4, 5):
        assert (root / "sub-8005" / "accel" / f"ses-{s}").exists()
    assert (root / "sub-8010" / "accel" / "ses-2").exists()
    assert (root / "sub-8005" / "accel" / "sub-8005_ses-9_accel.csv").exists()
    assert count(tmp_path) == before + 3  # plan + done + applied log; nothing deleted
    assert (q / "sub-8005" / "accel" / "ses-4" / "._x.csv").exists()
    log = read(tmp_path / "plan.applied.csv")
    assert [r["status"] for r in log] == ["moved", "moved", "moved"]


def test_apply_include_derivatives(tree, tmp_path):
    root, deriv = tree
    before = count(tmp_path)
    code = pl.main(["--root", str(root), "--plan-out", str(tmp_path / "plan.csv"), "--apply",
                    "--i-have-lab-approval", "--include-derivatives", "--derivatives-root", str(deriv)])
    assert code == 0
    qd = tmp_path / "study" / "_quarantine_dupes_2026-12-09" / "derivatives" / "GGIR-3.2.6"
    for s in (6, 7):
        assert (qd / "sub-8005" / "accel" / f"ses-{s}" / f"output_ses-{s}" / "r.csv").exists()
        assert not (deriv / "sub-8005" / "accel" / f"ses-{s}").exists()
    assert (deriv / "sub-8005" / "accel" / "ses-4").exists()
    assert count(tmp_path) == before + 3


def test_destination_exists_refuses_everything(tree, tmp_path):
    root, _ = tree
    dest = tmp_path / "study" / "_quarantine_dupes_2026-12-09" / "act-int-ready" / "sub-8005" / "accel" / "ses-7"
    dest.mkdir(parents=True)
    before = count(tmp_path)
    code = pl.main(["--root", str(root), "--plan-out", str(tmp_path / "p.csv"), "--apply", "--i-have-lab-approval"])
    assert code == 2
    assert (root / "sub-8005" / "accel" / "ses-6").exists()
    assert (root / "sub-8005" / "accel" / "ses-7").exists()
    assert count(tmp_path) == before + 3
    assert "refused_dest_exists" in (tmp_path / "p.applied.csv").read_text()


def test_fingerprint_reverified_before_move(tree, tmp_path):
    root, _ = tree
    plan = pl.build_plan(str(root))
    (root / "sub-8005" / "accel" / "ses-6" / "sub-8005_ses-6_accel.csv").write_text("C" * 44)
    log, ok = pl.apply_plan(str(root), plan, today=TODAY)
    assert not ok
    status = {r["ses"]: r["status"] for r in log}
    assert status[6] == "skipped_fingerprint_mismatch" and status[7] == "moved"
    assert (root / "sub-8005" / "accel" / "ses-6").exists()


def test_usage_errors(tree, tmp_path):
    root, _ = tree
    assert pl.main(["--root", str(tmp_path / "nope"), "--plan-out", str(tmp_path / "p.csv")]) == 2
    assert pl.main(["--root", str(root)]) == 2
    assert pl.main(["--root", str(root), "--plan-out", str(tmp_path / "p.csv"), "--include-derivatives"]) == 2


def test_derivative_not_moved_when_session_skipped(tree, tmp_path):
    root, deriv = tree
    plan = pl.build_plan(str(root), derivatives_root=str(deriv))
    (root / "sub-8005" / "accel" / "ses-6" / "sub-8005_ses-6_accel.csv").write_text("C" * 44)
    log, ok = pl.apply_plan(str(root), plan, str(deriv), include_derivatives=True, today=TODAY)
    assert not ok
    st = {(r["ses"], r["kind"]): r["status"] for r in log}
    assert st[(6, "session")] == "skipped_fingerprint_mismatch"
    assert st[(6, "derivative")] == "skipped_session_not_moved"
    assert st[(7, "derivative")] == "moved"
    assert (deriv / "sub-8005" / "accel" / "ses-6").exists()
    assert not (deriv / "sub-8005" / "accel" / "ses-7").exists()


def test_cli_nonzero_when_session_skipped(tree, tmp_path, monkeypatch):
    root, deriv = tree
    real = pl.build_plan

    def tampering(*a, **k):
        plan = real(*a, **k)
        (root / "sub-8005" / "accel" / "ses-6" / "sub-8005_ses-6_accel.csv").write_text("C" * 44)
        return plan

    monkeypatch.setattr(pl, "build_plan", tampering)
    code = pl.main(["--root", str(root), "--plan-out", str(tmp_path / "p.csv"), "--apply",
                    "--i-have-lab-approval", "--include-derivatives", "--derivatives-root", str(deriv)])
    assert code == 2
    assert (deriv / "sub-8005" / "accel" / "ses-6").exists()


# ---- round 2: manifest formats, resume, loose files, conflicts, manifest-out ----
import json  # noqa: E402

from act.tools import audit_duplicates as ad  # noqa: E402


def test_manifest_formats_and_zero_records(tmp_path):
    recs = [{"run": 1, "labID": "x"}, {"run": 2}]
    prod = tmp_path / "prod.json"
    prod.write_text(json.dumps({"8005": recs}))
    repr_ = tmp_path / "repr.json"
    repr_.write_text(json.dumps({"8005": repr(recs), "8006": json.dumps(recs)}))
    assert ad.load_manifest(str(prod))["8005"] == recs
    m = ad.load_manifest(str(repr_))
    assert m["8005"] == recs and m["8006"] == recs
    assert sorted(ad.manifest_index(m)["8005"]) == [1, 2]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"8005": "not a list ((", "8006": []}))
    with pytest.raises(ValueError):
        ad.load_manifest(str(bad))
    root = tmp_path / "r"
    put(root, 8005, 1, "x")
    assert ad.main(["--root", str(root), "--manifest", str(bad)]) == 2
    assert pl.main(["--root", str(root), "--manifest", str(bad), "--plan-out", str(tmp_path / "p.csv")]) == 2


def test_derivative_dirs_direct(tmp_path):
    d = tmp_path / "deriv"
    (d / "sub-1" / "accel" / "ses-2").mkdir(parents=True)
    assert pl.derivative_dirs(str(d), "1", 2) == [str(d / "sub-1" / "accel" / "ses-2")]
    assert pl.derivative_dirs(str(d), "1", 3) == []
    assert pl.derivative_dirs(str(d), "9", 1) == []


def test_loose_duplicate_and_unique(tree, tmp_path):
    root, _ = tree
    accel = root / "sub-8005" / "accel"
    (accel / "sub-8005_ses-12_accel.csv").write_text(DATA)  # identical to ses-4 group
    (accel / "sub-8005_ses-13_accel.csv").write_text("D" * 44)  # same size, different content
    plan = pl.build_plan(str(root), MAN)
    dup = rows_for(plan, path=str(accel / "sub-8005_ses-12_accel.csv"))[0]
    assert dup["action"] == "quarantine" and dup["reason"] == "loose_duplicate" and dup["keep_ses"] == 4
    uniq = rows_for(plan, path=str(accel / "sub-8005_ses-13_accel.csv"))[0]
    assert uniq["action"] == "review"
    out = tmp_path / "plan.csv"
    code = pl.main(["--root", str(root), "--plan-out", str(out), "--apply", "--i-have-lab-approval"])
    assert code == 0
    q = tmp_path / "study" / "_quarantine_dupes_2026-12-09" / "act-int-ready" / "sub-8005" / "accel"
    assert (q / "sub-8005_ses-12_accel.csv").read_text() == DATA
    assert not (accel / "sub-8005_ses-12_accel.csv").exists()
    assert (accel / "sub-8005_ses-13_accel.csv").exists()


def test_loose_duplicate_reverified_and_dest_refused(tree, tmp_path):
    root, _ = tree
    accel = root / "sub-8005" / "accel"
    loose = accel / "sub-8005_ses-12_accel.csv"
    loose.write_text(DATA)
    plan = pl.build_plan(str(root))
    loose.write_text("E" * 44)
    only_loose = [p for p in plan if p["reason"] == "loose_duplicate"]
    log, ok = pl.apply_plan(str(root), only_loose, today=TODAY)
    assert not ok and loose.exists()
    assert [r["status"] for r in log] == ["skipped_fingerprint_mismatch"]
    loose.write_text(DATA)
    dest = tmp_path / "study" / "_quarantine_dupes_2026-12-09" / "act-int-ready" / "sub-8005" / "accel"
    dest.mkdir(parents=True)
    (dest / loose.name).write_text("already")
    log, ok = pl.apply_plan(str(root), only_loose, today=TODAY)
    assert not ok and loose.exists()
    assert [r["status"] for r in log] == ["refused_dest_exists"]
    assert (dest / loose.name).read_text() == "already"


def test_manifest_conflict_review_and_full_hash(tmp_path):
    root = tmp_path / "act-int-ready"
    same_edges = "H" * 16 + "m" * 20 + "T" * 16
    put(root, 8018, 1, same_edges)
    put(root, 8018, 2, "H" * 16 + "n" * 20 + "T" * 16)  # middle differs, edges (8) equal
    man = {"8018": [{"run": 1}, {"run": 2}]}
    plan = pl.build_plan(str(root), man)
    assert {p["action"] for p in plan} == {"review_manifest_conflict"}
    assert all("use --full-hash" in p["note"] for p in plan)
    plan = pl.build_plan(str(root), man, full_hash=True)
    assert all("full_content_identical=no" in p["note"] and "full_sha256=" in p["note"] for p in plan)
    log, ok = pl.apply_plan(str(root), plan, today=TODAY)
    assert log == [] and ok
    (root / "sub-8018" / "accel" / "ses-2" / "sub-8018_ses-2_accel.csv").write_text(same_edges)
    plan = pl.build_plan(str(root), man, full_hash=True)
    assert all("full_content_identical=yes" in p["note"] for p in plan)


def test_resume_skips_done_and_redoes_partial(tree, tmp_path, monkeypatch):
    root, _ = tree
    out = tmp_path / "plan.csv"
    assert pl.main(["--root", str(root), "--plan-out", str(out)]) == 0
    full = read(out)
    # simulate crash: subject 8020 only half-written (no .done entry)
    done = tmp_path / "plan.csv.done"
    done.write_text("8005\n8010\n")
    lines = out.read_text().splitlines()
    keep = [lines[0]] + [l for l in lines[1:] if not l.startswith("8020")]
    out.write_text("\n".join(keep) + "\n8020,1,part")
    seen = []
    real = pl.plan_subject
    monkeypatch.setattr(pl, "plan_subject", lambda root, sub, *a, **k: seen.append(sub) or real(root, sub, *a, **k))
    assert pl.main(["--root", str(root), "--plan-out", str(out), "--resume"]) == 0
    assert seen == ["sub-8020"]
    assert sorted(map(str, read(out)), key=str) == sorted(map(str, full), key=str)


def test_manifest_out_is_copy_and_input_untouched(tree, tmp_path, capsys):
    root, _ = tree
    man = tmp_path / "data.json"
    original = {"8005": [{"run": 4}, {"run": 5}], "8010": [{"run": 1}]}
    man.write_text(json.dumps(original))
    out = tmp_path / "fixed.json"
    base = ["--root", str(root), "--manifest", str(man), "--plan-out", str(tmp_path / "p.csv"),
            "--manifest-out", str(out)]
    # dry run: quarantined copies (6, 7) are never manifest records by construction
    assert pl.main(base) == 0 and json.loads(out.read_text()) == original
    assert "would remove 0 record(s)" in capsys.readouterr().out
    out.unlink()
    assert pl.main(base + ["--apply", "--i-have-lab-approval"]) == 0
    assert "removed 0 record(s)" in capsys.readouterr().out
    assert json.loads(out.read_text()) == original
    assert json.loads(man.read_text()) == original
    assert not (root / "sub-8005" / "accel" / "ses-6").exists()


def test_manifest_out_guards(tree, tmp_path):
    root, _ = tree
    man = tmp_path / "data.json"
    man.write_text(json.dumps({"8005": [{"run": 4}]}))
    common = ["--root", str(root), "--plan-out", str(tmp_path / "p.csv")]
    assert pl.main(common + ["--manifest", str(man), "--manifest-out", str(man)]) == 2
    assert pl.main(common + ["--manifest-out", str(tmp_path / "x.json")]) == 2
    assert json.loads(man.read_text()) == {"8005": [{"run": 4}]}


def test_corrected_manifest_matches_subject_and_run():
    m = {"8005": [{"run": "6"}, {"run": 7}, {"run": None}], "8010": [{"run": 6}]}
    out = pl.corrected_manifest(m, {("8005", 6)})
    assert out == {"8005": [{"run": 7}, {"run": None}], "8010": [{"run": 6}]}


def test_appledouble_inside_quarantined_session_is_covered(tree, tmp_path):
    root, _ = tree
    (root / "sub-8005" / "accel" / "ses-6" / "._junk").write_text("m")
    plan = pl.build_plan(str(root))
    log, ok = pl.apply_plan(str(root), plan, today=TODAY)
    assert ok
    st = {r["src"].split("/")[-1]: r["status"] for r in log if r["kind"] == "file"}
    assert st["._junk"] == "covered_by_session_move"
    q = tmp_path / "study" / "_quarantine_dupes_2026-12-09" / "act-int-ready" / "sub-8005" / "accel"
    assert (q / "ses-6" / "._junk").exists()
