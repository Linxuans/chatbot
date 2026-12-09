# -*- coding: utf-8 -*-
"""项目目录解析的测试（不依赖真实微信）。"""
from __future__ import annotations

from wxagent import system


def _make_project(root):
    (root / ".venv").mkdir(parents=True, exist_ok=True)
    (root / "run.py").write_text("print(1)", encoding="utf-8")
    return root


def test_resolve_returns_none_when_nothing_found(tmp_path, monkeypatch):
    monkeypatch.delenv("WXAGENT_ROOT", raising=False)
    monkeypatch.setattr(system, "PROJECT_ROOT", tmp_path / "nope")
    monkeypatch.setattr(system, "_candidate_dirs", lambda: [tmp_path / "empty"])
    assert system.resolve_project_root() is None


def test_set_project_root_then_resolve(tmp_path, monkeypatch):
    project = _make_project(tmp_path / "proj")
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()

    monkeypatch.delenv("WXAGENT_ROOT", raising=False)
    monkeypatch.setattr(system, "PROJECT_ROOT", tmp_path / "nope")
    monkeypatch.setattr(system, "_candidate_dirs", lambda: [config_dir])

    assert system.resolve_project_root() is None
    assert system.set_project_root(project) is True
    assert system.resolve_project_root() == project.resolve()


def test_set_project_root_rejects_non_project(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    assert system.set_project_root(bad) is False


def test_env_var_overrides_saved_config(tmp_path, monkeypatch):
    project = _make_project(tmp_path / "proj")
    monkeypatch.setenv("WXAGENT_ROOT", str(project))
    monkeypatch.setattr(system, "PROJECT_ROOT", tmp_path / "nope")
    assert system.resolve_project_root() == project
