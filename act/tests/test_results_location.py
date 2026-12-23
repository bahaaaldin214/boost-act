"""QC and group plots must read the results GGIR writes now, not older copies."""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
import types

import pandas as pd
import pytest

from act.utils import results as results_mod

NOW = 1_700_000_000
NEW, OLD = NOW, NOW - 1000


def _write(path, frame, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False)
    os.utime(path, (mtime, mtime))


def _write_results(folder, sub, ses, sleep=480, mtime=NEW, quality=True):
    name = f"{sub}_{ses}_accel.csv"
    person = pd.DataFrame(
        {
            "filename": [name],
            "Nvaliddays": [7],
            "dur_spt_min_pla": [sleep],
            "dur_day_total_IN_min_pla": [1440 - sleep - 120],
            "dur_day_total_LIG_min_pla": [60],
            "dur_day_total_MOD_min_pla": [50],
            "dur_day_total_VIG_min_pla": [10],
        }
    )
    dates = pd.date_range("2024-01-01", periods=7).strftime("%Y-%m-%d")
    day = pd.DataFrame(
        {
            "filename": name,
            "calendar_date": dates,
            "weekday": pd.to_datetime(dates).day_name(),
            "cleaningcode": 0,
        }
    )
    _write(folder / "part5_personsummary_MM_x.csv", person, mtime)
    _write(folder / "part5_daysummary_MM_x.csv", day, mtime)
    if quality:
        report = pd.DataFrame(
            {"filename": [name], "cal.error.end": [0.01], "n.hours.considered": [168]}
        )
        _write(folder / "QC" / "data_quality_report.csv", report, mtime)
    return folder


def _session(root, sub, ses):
    return root / sub / "accel" / ses


def _current(root, sub, ses):
    return _session(root, sub, ses) / f"output_{ses}" / f"output_{ses}" / "results"


def _old(root, sub, ses):
    return _session(root, sub, ses) / f"output_{ses}" / "results"


# ---- locating ---------------------------------------------------------------


def test_current_location_is_found_without_warning(tmp_path, caplog):
    folder = _write_results(_current(tmp_path, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    found = results_mod.find_session_results(str(_session(tmp_path, "sub-T001", "ses-1")))
    assert found.results_dir == str(folder)
    assert found.session == "ses-1"
    assert found.day and found.quality and not found.old_location
    assert not caplog.records


@pytest.mark.parametrize("old_mtime, warns", [(OLD, False), (NEW + 1000, True)])
def test_current_location_wins_over_old(tmp_path, caplog, old_mtime, warns):
    folder = _write_results(_current(tmp_path, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    _write_results(_old(tmp_path, "sub-T001", "ses-1"), "sub-T001", "ses-1", mtime=old_mtime)
    found = results_mod.find_session_results(str(_session(tmp_path, "sub-T001", "ses-1")))
    assert found.results_dir == str(folder)
    assert ("holds a newer file" in caplog.text) is warns


def test_old_location_is_used_with_a_warning_when_nothing_newer(tmp_path, caplog):
    folder = _write_results(_old(tmp_path, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    found = results_mod.find_session_results(str(_session(tmp_path, "sub-T001", "ses-1")))
    assert found.results_dir == str(folder) and found.old_location
    assert "using OLD results" in caplog.text


def test_old_results_do_not_hide_an_unfinished_new_run(tmp_path, caplog):
    _write_results(_old(tmp_path, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    _current(tmp_path, "sub-T001", "ses-1").mkdir(parents=True)
    session = str(_session(tmp_path, "sub-T001", "ses-1"))
    assert results_mod.find_session_results(session) is None
    assert "ignoring older results" in caplog.text


def test_newest_of_several_summaries_is_used(tmp_path):
    folder = _write_results(_current(tmp_path, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    newest = folder / "part5_personsummary_MM_a.csv"
    _write(newest, pd.DataFrame({"filename": ["x"]}), NEW + 5)
    found = results_mod.find_session_results(str(_session(tmp_path, "sub-T001", "ses-1")))
    assert found.person == str(newest)


# ---- QC ---------------------------------------------------------------------


@pytest.fixture
def make_qc(tmp_path, monkeypatch):
    plotted = []

    class FakePlots:
        def __init__(self, sub, ses, person, day):
            plotted.append((sub, ses, person))
            if sub == "sub-T666":
                raise ValueError("cannot plot")

        def summary_plot(self):
            pass

        def day_plots(self):
            pass

    plots = types.ModuleType("act.utils.plots")
    plots.ACT_PLOTS = FakePlots
    plots.create_json = lambda folder: None
    monkeypatch.setitem(sys.modules, "act.utils.plots", plots)
    monkeypatch.delitem(sys.modules, "act.utils.qc", raising=False)
    qc_mod = importlib.import_module("act.utils.qc")
    root_dir = tmp_path / "derivatives"
    root_dir.mkdir()

    qc = qc_mod.QC("int", system="vosslnxft")
    qc.base_dir = str(root_dir)
    qc.csv_path = str(tmp_path / "qc.csv")
    yield qc, root_dir, plotted
    sys.modules.pop("act.utils.qc", None)


def test_qc_checks_current_results(make_qc, caplog):
    caplog.set_level(logging.INFO)
    qc, root, plotted = make_qc
    folder = _write_results(_current(root, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    _write_results(_current(root, "sub-T001", "ses-2"), "sub-T001", "ses-2")
    _session(root, "sub-T002", "ses-1").mkdir(parents=True)  # GGIR failed here
    # A leftover all-sessions folder must not replace newer session results.
    combined = root / "sub-T001" / "accel" / "output_accel" / "results"
    _write_results(combined, "sub-T001", "ses-1", mtime=OLD)

    assert qc.qc() == 2
    table = pd.read_csv(qc.csv_path)
    assert list(table["Session"]) == ["ses-1", "ses-2"]
    assert set(table["Calibration_Error"]) == {"Pass"}
    assert plotted == [("sub-T001", "ses-1", str(folder / "part5_personsummary_MM_x.csv"))]
    assert "checked=2 no_results=1 unreadable=0 from_old_location=0" in caplog.text
    assert "QC READ NOTHING" not in caplog.text


@pytest.mark.parametrize(
    "bad_date, expected", [(None, "2024-01-03"), ("not a date", "unknown date")]
)
def test_invalid_cleaning_code_is_reported_as_invalid(make_qc, bad_date, expected):
    qc, root, _ = make_qc
    folder = _write_results(_current(root, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    path = folder / "part5_daysummary_MM_x.csv"
    day = pd.read_csv(path)
    day.loc[2, "cleaningcode"] = 5
    if bad_date:
        day.loc[2, "calendar_date"] = bad_date
    day.to_csv(path, index=False)

    assert qc.qc() == 1
    message = pd.read_csv(qc.csv_path)["Cleaning_Code"].iloc[0]
    assert message.startswith("ERROR: Invalid cleaning code found")
    assert message.endswith(f"Invalid codes: 5 on date(s): {expected}")


def test_qc_says_when_it_read_nothing(make_qc, caplog):
    qc, root, plotted = make_qc
    _session(root, "sub-T001", "ses-1").mkdir(parents=True)
    assert qc.qc() == 0
    assert "QC READ NOTHING" in caplog.text
    assert plotted == []


def test_one_bad_session_or_plot_does_not_stop_qc(make_qc, caplog):
    caplog.set_level(logging.INFO)
    qc, root, plotted = make_qc
    bad = _write_results(_current(root, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    (bad / "QC" / "data_quality_report.csv").write_text("unexpected\n1\n", encoding="utf-8")
    _write_results(_current(root, "sub-T666", "ses-1"), "sub-T666", "ses-1")
    _write_results(_current(root, "sub-T777", "ses-1"), "sub-T777", "ses-1")
    assert qc.qc() == 2
    assert [row[0] for row in plotted] == ["sub-T666", "sub-T777"]
    assert "unreadable=1" in caplog.text


def test_qc_old_combined_results_are_labelled(make_qc, caplog):
    qc, root, plotted = make_qc
    combined = root / "sub-T001" / "accel" / "output_accel" / "results"
    _write_results(combined, "sub-T001", "ses-1", mtime=OLD)
    assert qc.qc() == 0
    assert plotted[0][:2] == ("sub-T001", "ses-agg")
    assert "plotting OLD combined results" in caplog.text


@pytest.mark.parametrize(
    "checked, expected", [(3, "QC checked 3 session(s)"), (0, "QC found no results to check")]
)
def test_run_table_reports_what_qc_read(tmp_path, monkeypatch, capsys, checked, expected):
    class FakeProcess:
        returncode = 0

        def __init__(self, *args, **kwargs):
            self.stdout = open(os.devnull, encoding="utf-8")

        def wait(self):
            return 0

    qc_mod = types.ModuleType("act.utils.qc")
    qc_mod.QC = lambda project, system: types.SimpleNamespace(qc=lambda: checked)
    monkeypatch.setitem(sys.modules, "act.utils.qc", qc_mod)
    monkeypatch.delenv("GGIR_STUDY", raising=False)
    gg_mod = importlib.import_module("act.core.gg")
    monkeypatch.setattr(gg_mod.subprocess, "Popen", FakeProcess)
    gg_mod.GG({}, str(tmp_path), "", "local").run_gg()

    row = [line for line in capsys.readouterr().out.splitlines() if line.startswith("int")][0]
    assert expected in row
    assert ("NO QC" in row) is (checked == 0)


# ---- group plots ------------------------------------------------------------


@pytest.fixture
def make_group(tmp_path, monkeypatch):
    try:
        import plotly.graph_objects  # noqa: F401
    except ModuleNotFoundError:
        plotly = types.ModuleType("plotly")
        plotly.graph_objects = types.ModuleType("plotly.graph_objects")
        monkeypatch.setitem(sys.modules, "plotly", plotly)
        monkeypatch.setitem(sys.modules, "plotly.graph_objects", plotly.graph_objects)
    monkeypatch.delitem(sys.modules, "act.utils.group", raising=False)
    group_mod = importlib.import_module("act.utils.group")
    group = group_mod.Group("vosslnxft")
    root = tmp_path / "derivatives"
    root.mkdir()
    group.paths = [str(tmp_path / "missing-root"), str(root)]
    group.path = str(tmp_path / "plots")
    drawn = {}

    def record(df, title, filename, y_key="Subject"):
        drawn[filename] = df

    yield group, root, drawn, lambda: monkeypatch.setattr(group, "_plot_stacked_bar", record)
    sys.modules.pop("act.utils.group", None)


def test_group_plots_use_current_results(make_group, caplog):
    group, root, drawn, record = make_group
    record()
    _write_results(_current(root, "sub-T001", "ses-1"), "sub-T001", "ses-1", sleep=400)
    _write_results(_current(root, "sub-T001", "ses-2"), "sub-T001", "ses-2", sleep=500)
    _write_results(_old(root, "sub-T001", "ses-1"), "sub-T001", "ses-1", sleep=100, mtime=OLD)
    combined = root / "sub-T001" / "accel" / "output_accel" / "results"
    _write_results(combined, "sub-T001", "ses-1", sleep=100, mtime=OLD)

    group.plot_session()
    group.plot_person()

    assert sorted(drawn) == ["avg_plot_all.html", "avg_plot_ses-1.html", "avg_plot_ses-2.html"]
    assert drawn["avg_plot_ses-1.html"]["Sleep"].tolist() == [400]
    assert drawn["avg_plot_ses-2.html"]["Sleep"].tolist() == [500]
    assert drawn["avg_plot_all.html"]["Sleep"].tolist() == [450]
    assert "results folder not found" in caplog.text


def test_group_plots_with_no_results_say_so_and_do_not_crash(make_group, caplog):
    group, root, drawn, _ = make_group
    _session(root, "sub-T001", "ses-1").mkdir(parents=True)
    group.plot_person()
    group.plot_session()
    assert "GROUP PLOTS FOUND NO SESSION RESULTS" in caplog.text


@pytest.mark.skipif(not importlib.util.find_spec("plotly"), reason="plotly not installed")
def test_group_plots_write_html_with_real_plotly(make_group, tmp_path):
    group, root, _, _ = make_group
    _write_results(_current(root, "sub-T001", "ses-1"), "sub-T001", "ses-1")
    group.plot_person()
    group.plot_session()
    written = sorted(p.name for p in (tmp_path / "plots").iterdir())
    assert written == ["avg_plot_all.html", "avg_plot_ses-1.html"]
