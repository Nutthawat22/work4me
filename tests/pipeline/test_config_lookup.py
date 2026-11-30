"""Config lookup and ``~`` expansion when the process HOME is overridden."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline import runner, user_home
from pipeline.opencode.auth import SubscriptionAuth


def _write(path: Path, name: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name}), encoding="utf-8")
    return path


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """HOME, real home and repo root all point at tmp folders."""
    home, real, repo = tmp_path / "home", tmp_path / "real", tmp_path / "repo"
    for folder in (home, real, repo):
        folder.mkdir()
    monkeypatch.delenv("WORK4ME_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(user_home, "real_home", lambda: real)
    monkeypatch.setattr(runner, "real_home", lambda: real)
    monkeypatch.setattr(runner, "PROJECT_ROOT", str(repo))
    return home, real, repo


def _agents(root: Path) -> Path:
    return root / ".config" / "Agents" / "config.json"


def test_work4me_config_wins(homes, tmp_path, monkeypatch):
    home, real, repo = homes
    for root in homes:
        _write(_agents(root) if root != repo else repo / "config.json", root.name)
    explicit = _write(tmp_path / "explicit.json", "explicit")
    monkeypatch.setenv("WORK4ME_CONFIG", str(explicit))
    assert runner.load_config() == ({"name": "explicit"}, str(explicit))


def test_work4me_config_missing_names_it(homes, tmp_path, monkeypatch):
    _write(_agents(homes[0]), "home")
    monkeypatch.setenv("WORK4ME_CONFIG", str(tmp_path / "missing.json"))
    with pytest.raises(FileNotFoundError, match="WORK4ME_CONFIG"):
        runner.load_config()


def test_home_config_wins_over_real_home_and_repo(homes):
    home, real, repo = homes
    _write(_agents(home), "home")
    _write(_agents(real), "real")
    _write(repo / "config.json", "repo")
    assert runner.load_config() == ({"name": "home"}, str(_agents(home)))


def test_overridden_home_falls_back_to_real_home(homes):
    home, real, repo = homes
    _write(_agents(real), "real")
    _write(repo / "config.json", "repo")
    assert runner.load_config() == ({"name": "real"}, str(_agents(real)))


def test_repo_config_is_last_fallback(homes):
    repo = homes[2]
    _write(repo / "config.json", "repo")
    assert runner.load_config() == ({"name": "repo"}, str(repo / "config.json"))


def test_nothing_found_lists_every_path(homes):
    home, real, repo = homes
    with pytest.raises(FileNotFoundError) as error:
        runner.load_config()
    for path in (_agents(home), _agents(real), repo / "config.json"):
        assert str(path) in str(error.value)


def test_tilde_auth_file_expands_under_real_home(tmp_path, monkeypatch):
    real = tmp_path / "real"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(user_home.pwd, "getpwuid", lambda uid: type("Entry", (), {"pw_dir": str(real)})())
    auth = SubscriptionAuth("~/x/auth.json", tmp_path / "workspace")
    assert auth.path == real / "x" / "auth.json"
