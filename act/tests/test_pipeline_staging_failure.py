"""A staging (Save) failure must not stop GGIR for already staged sessions."""
import importlib
import sys
import types

import pytest


def _load_pipe(monkeypatch, tmp_path, save_cls, gg_cls):
    save_mod = types.ModuleType("act.utils.save")
    save_mod.Save = save_cls
    gg_mod = types.ModuleType("act.core.gg")
    gg_mod.GG = gg_cls
    monkeypatch.setitem(sys.modules, "act.utils.save", save_mod)
    monkeypatch.setitem(sys.modules, "act.core.gg", gg_mod)

    pipe_mod = importlib.reload(importlib.import_module("act.utils.pipe"))
    monkeypatch.chdir(tmp_path)
    pipe_mod.Pipe._SYSTEM_PATHS["local"] = {
        "INT_DIR": str(tmp_path / "int"),
        "OBS_DIR": str(tmp_path / "obs"),
        "RDSS_DIR": str(tmp_path / "rdss"),
    }
    return pipe_mod


def _fake_save(state, error):
    class FakeSave:
        def __init__(self, **kwargs):
            pass

        def save(self):
            raise error

        @staticmethod
        def remove_symlink_directories(study_dirs):
            state["cleanup"] += 1

    return FakeSave


def test_ggir_still_runs_when_staging_fails(tmp_path, monkeypatch):
    state = {"cleanup": 0, "gg_matched": None, "gg_ran": 0}
    error = ValueError("Invalid boost_id in duplicates for lab_id L1: T001, T002")

    class FakeGG:
        def __init__(self, **kwargs):
            state["gg_matched"] = kwargs["matched"]

        def run_gg(self):
            state["gg_ran"] += 1

    pipe_mod = _load_pipe(monkeypatch, tmp_path, _fake_save(state, error), FakeGG)
    (tmp_path / "res").mkdir()
    manifest = tmp_path / "res" / "data.json"
    manifest.write_text('{"keep": "last good"}', encoding="utf-8")

    pipe = pipe_mod.Pipe(token="token", daysago=1, system="local")
    with pytest.raises(ValueError) as excinfo:
        pipe.run_pipe()

    assert excinfo.value is error
    assert state["gg_ran"] == 1
    assert state["gg_matched"] == {}
    assert manifest.read_text(encoding="utf-8") == '{"keep": "last good"}'
    assert state["cleanup"] == 1


def test_staging_error_is_reported_when_ggir_also_fails(tmp_path, monkeypatch):
    state = {"cleanup": 0}
    error = RuntimeError("staging broke")

    class FakeGG:
        def __init__(self, **kwargs):
            pass

        def run_gg(self):
            raise FileNotFoundError("No configured GGIR input directories exist.")

    pipe_mod = _load_pipe(monkeypatch, tmp_path, _fake_save(state, error), FakeGG)
    pipe = pipe_mod.Pipe(token="token", daysago=1, system="local")
    with pytest.raises(RuntimeError) as excinfo:
        pipe.run_pipe()

    assert excinfo.value is error
    assert state["cleanup"] == 1


def test_ggir_failure_alone_still_raises(tmp_path, monkeypatch):
    state = {"cleanup": 0}

    class FakeSave:
        def __init__(self, **kwargs):
            pass

        def save(self):
            return {}

        @staticmethod
        def remove_symlink_directories(study_dirs):
            state["cleanup"] += 1

    class FakeGG:
        def __init__(self, **kwargs):
            pass

        def run_gg(self):
            raise FileNotFoundError("No configured GGIR input directories exist.")

    pipe_mod = _load_pipe(monkeypatch, tmp_path, FakeSave, FakeGG)
    pipe = pipe_mod.Pipe(token="token", daysago=1, system="local")
    with pytest.raises(FileNotFoundError):
        pipe.run_pipe()
    assert state["cleanup"] == 1


@pytest.mark.parametrize(
    "error", [SystemExit(1), RuntimeError("REDCap unreachable")], ids=["exit", "error"]
)
@pytest.mark.parametrize("stage", ["init", "save"])
def test_ggir_runs_when_staging_exits_or_cannot_start(tmp_path, monkeypatch, stage, error):
    state = {"cleanup": 0, "gg_ran": 0}

    class FakeSave:
        def __init__(self, **kwargs):
            if stage == "init":
                raise error

        def save(self):
            raise error

        @staticmethod
        def remove_symlink_directories(study_dirs):
            state["cleanup"] += 1

    class FakeGG:
        def __init__(self, **kwargs):
            assert kwargs["matched"] == {}

        def run_gg(self):
            state["gg_ran"] += 1

    pipe_mod = _load_pipe(monkeypatch, tmp_path, FakeSave, FakeGG)
    pipe = pipe_mod.Pipe(token="token", daysago=1, system="local")
    with pytest.raises(type(error)) as excinfo:
        pipe.run_pipe()

    assert excinfo.value is error
    assert state == {"cleanup": 1, "gg_ran": 1}
    assert not (tmp_path / "res" / "data.json").exists()


@pytest.mark.parametrize("mode", ["rebuild_manifest_only", "reconcile_manifest_only"])
def test_manifest_modes_never_run_ggir_after_a_failed_start(tmp_path, monkeypatch, mode):
    class FakeSave:
        def __init__(self, **kwargs):
            raise SystemExit(1)

    class FakeGG:
        def __init__(self, **kwargs):
            raise AssertionError("GGIR must not run")

    pipe_mod = _load_pipe(monkeypatch, tmp_path, FakeSave, FakeGG)
    pipe = pipe_mod.Pipe(token="token", daysago=1, system="local", **{mode: True})
    with pytest.raises(SystemExit):
        pipe.run_pipe()
