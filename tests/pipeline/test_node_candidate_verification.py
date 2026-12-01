"""Docker orchestration regression tests; no candidate executes on the host."""
import importlib.util
from pathlib import Path

import pytest

from testing_agent.runner import AgentSettings

spec = importlib.util.spec_from_file_location("node_verifier", Path(__file__).resolve().parents[2] / "tools/verify_node_candidate.py")
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


class Backend:
    def __init__(self, install_ok=True, tests=4):
        self.events = []
        self.install_ok = install_ok
        self.tests = tests
    def check(self, *args): self.events.append("check")
    def start(self, *args): self.events.append("start"); return "fixture-container"
    def copy_into(self, container, source, cancel):
        assert not (source / ".env").exists()
        self.events.append("copy")
    def execute(self, container, argv, cwd, timeout, cancel):
        self.events.append(argv)
        if argv[0] == "npm" and argv[1] == "install" and not self.install_ok:
            return "failed", 1, 0.1, "setup failed"
        return "passed", 0, 0.1, f"# tests {self.tests}\n# pass {self.tests}\n"
    def disconnect_network(self, *args): self.events.append("offline")
    def remove(self, *args): self.events.append("removed"); return None


def test_dependency_checks_tests_and_startup_are_isolated_in_order(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "package.json").write_text('{}')
    backend = Backend()
    result = verifier.run(project, tmp_path / "verification", backend=backend, settings=AgentSettings())
    assert result["outcome"] == "passed" and result["test_count"] == 4
    assert result["source_unchanged"]
    assert not (project / "package-lock.json").exists()
    assert [c["name"] for c in result["commands"]] == ["install", "typecheck", "tests", "startup"]
    assert backend.events[4] == "offline"
    assert backend.events[-1] == "removed"


@pytest.mark.parametrize("install_ok,tests,outcome", [(False, 4, "setup_failed"), (True, 0, "checks_failed")])
def test_setup_failures_and_zero_tests_cannot_pass(tmp_path, install_ok, tests, outcome):
    project = tmp_path / "project"
    project.mkdir()
    backend = Backend(install_ok, tests)
    result = verifier.run(project, tmp_path / "verification", backend=backend, settings=AgentSettings())
    assert result["outcome"] == outcome
    assert backend.events[-1] == "removed"
