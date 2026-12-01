"""The trusted checker works with the restricted PATH used by service jobs."""

import shutil
import subprocess

import pytest

from pipeline import typescript_checker
from pipeline.static_validator import StaticValidator


def test_explicit_node_checks_types_with_service_path_without_executing_source(tmp_path, monkeypatch):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for trusted checker integration")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    project = tmp_path / "project"
    project.mkdir()
    sentinel = tmp_path / "must-not-execute"
    (project / "danger.ts").write_text(
        f'import {{ writeFileSync }} from "node:fs";\nwriteFileSync({str(sentinel)!r}, "executed");\n'
    )
    (project / "app.ts").write_text('export const value: number = "wrong";\n')
    result = StaticValidator().run(
        {"pipeline": {"_existing_project_path": str(project), "typescript_node": node}, "languages": {}},
        [], str(tmp_path / "run"), candidate_files={"app.ts", "danger.ts"},
    )
    assert result.typescript_status == "checked"
    assert not result.passed
    assert not sentinel.exists()


def test_missing_node_diagnostic_is_distinct_from_timeout(monkeypatch):
    monkeypatch.setattr(typescript_checker.shutil, "which", lambda _: None)
    result = typescript_checker.check_typescript({"app.ts": "export {};"}, [])
    assert "pipeline.typescript_node" in result["limitations"][0]
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 30)
    monkeypatch.setattr(typescript_checker.subprocess, "run", timeout)
    result = typescript_checker.check_typescript({"app.ts": "export {};"}, [], node_executable="/trusted/node")
    assert "30-second limit" in result["limitations"][0]


def test_explicit_node_must_be_absolute():
    result = typescript_checker.check_typescript({"app.ts": "export {};"}, [], node_executable="node")
    assert result["status"] == "unsupported"
    assert "absolute" in result["limitations"][0]
