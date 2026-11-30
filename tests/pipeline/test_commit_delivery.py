"""deliveryMode "commit": one commit per task after the whole native run passes.

Every test makes its own Git repository in pytest's tmp_path, with a local
user and no remote. OpenCode is replaced by the fakes of test_opencode_executor.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import time

import acp
import pytest

from pipeline import acp_server, runner
from pipeline.opencode.executor import NativeSupervisor

from test_opencode_executor import REQUEST, config, engine, project  # noqa: F401 - shared fixtures

BRANCH = "ai/TICKET-7"
COMPLETED = {"status": "completed", "summary": "Done.", "needs_input": []}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(project):
    (project / "legacy.ts").write_text("export const legacy = 1;\n")
    git(project, "init", "-q", "-b", BRANCH)
    for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.test"),
                       ("commit.gpgsign", "false"), ("core.hooksPath", ".git/hooks")):
        git(project, "config", key, value)
    assert git(project, "remote") == ""
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "baseline")
    return project


@pytest.fixture
def two_tasks(engine, monkeypatch):
    """Coordinator registers two tasks; the second adds currency.ts and deletes legacy.ts."""
    import pipeline.opencode.executor as executor

    class Runtime(executor.OpenCodeRuntime):
        def coordinator(self, prompt):
            if "completion claim" in prompt:
                return COMPLETED
            self.call("register_task", key="total", title="Set the quote total", description="AC-001",
                      acceptance_criteria=["Total is 2."], requirement_refs=["AC-001"], depends_on=[])
            self.call("register_task", key="currency", title="Set the quote currency", description="AC-002",
                      acceptance_criteria=["Currency is THB."], requirement_refs=["AC-002"], depends_on=["T-001"])
            self.call("delegate", task_id="T-001", brief="Set total.")
            self.call("delegate", task_id="T-002", brief="Set currency.")
            self.call("validate")
            self.call("review")
            return COMPLETED

        def worker(self):
            self.worker_count += 1
            if self.worker_count == 1:
                (self.root / "service.ts").write_text(
                    'import { Quote } from "./models";\nexport const quote: Quote = { total: 2, currency: "THB" };\n')
                for name, text in engine.extra_files.items():
                    (self.root / name).write_text(text)
            else:
                (self.root / "currency.ts").write_text('export const currency = "THB";\n')
                (self.root / "legacy.ts").unlink()
            return {"status": "completed", "summary": "Edited.", "limitations": [], "needs_input": []}

        def reviewer(self):
            return {"accepted": True, "summary": "Reviewed.", "findings": [], "limitations": []}

    engine.extra_files = {}  # more files the first worker writes
    monkeypatch.setattr(executor, "OpenCodeRuntime", Runtime)
    return engine


@pytest.fixture
def no_identity(repo, tmp_path, monkeypatch):
    """No identity in env, repo, global or system config; Git may not guess one."""
    home = tmp_path / "empty-home"
    home.mkdir()
    for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                "EMAIL", "GIT_CONFIG_GLOBAL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git(repo, "config", "--unset", "user.name")
    git(repo, "config", "--unset", "user.email")
    git(repo, "config", "user.useConfigOnly", "true")
    assert subprocess.run(["git", "-C", str(repo), "var", "GIT_COMMITTER_IDENT"], capture_output=True).returncode != 0
    return home


def run_commit(config, project, **options):
    config["pipeline"]["_delivery"] = {"deliveryMode": "commit", "branch": BRANCH, "commitPrefix": "TICKET-7",
                                       "deadline": None, **options}
    updates = []
    passed = runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project), progress=updates.append)
    run = next(path for path in Path(config["pipeline"]["runs_dir"]).iterdir() if path.is_dir())
    report = json.loads((run / "execution" / "report.json").read_text())
    delivery = [update["delivery"] for update in updates if "delivery" in update]
    return passed, report, delivery


def test_passing_run_commits_each_task_in_plan_order(config, repo, two_tasks):
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo)

    assert passed and report["passed"]
    log = git(repo, "log", "--format=%H %s", f"{baseline}..HEAD").splitlines()[::-1]
    assert [line.split(" ", 1)[1] for line in log] == ["TICKET-7 T-001: Set the quote total",
                                                       "TICKET-7 T-002: Set the quote currency"]
    first, second = (line.split(" ", 1)[0] for line in log)
    assert git(repo, "show", "--name-status", "--format=", first) == "M\tservice.ts"
    assert git(repo, "show", "--name-status", "--format=", second).splitlines() == ["A\tcurrency.ts", "D\tlegacy.ts"]
    assert delivery == [report["delivery"]] == [{
        "mode": "commit", "branch": BRANCH, "commits": [{"task": "T-001", "sha": first}, {"task": "T-002", "sha": second}],
        "head": git(repo, "rev-parse", "HEAD"), "uncommitted": False,
    }]
    assert git(repo, "branch", "--show-current") == BRANCH


def test_failing_run_commits_nothing(config, repo, engine):
    engine.scenario = "premature"
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo)

    assert not passed
    assert git(repo, "rev-parse", "HEAD") == baseline
    assert delivery[0]["commits"] == [] and delivery[0]["head"] == baseline


def test_hook_rejected_commit_fails_the_run_and_keeps_earlier_commits(config, repo, two_tasks):
    hook = repo / ".git" / "hooks" / "commit-msg"
    hook.write_text('#!/bin/sh\nif grep -q "T-002" "$1"; then echo "rejected by hook" >&2; exit 1; fi\n')
    hook.chmod(0o755)
    passed, report, delivery = run_commit(config, repo)

    assert not passed and report["terminal_reason"] == "commit_failed"
    first = git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "-1", "--format=%s") == "TICKET-7 T-001: Set the quote total"
    assert delivery[0]["commits"] == [{"task": "T-001", "sha": first}]
    assert delivery[0]["head"] == first and delivery[0]["uncommitted"] is True


def test_deadline_makes_the_run_deadline_earlier(config, project, tmp_path):
    private = copy.deepcopy(config)  # wall_timeout_s is 20
    private["pipeline"]["_existing_project_path"] = str(project)
    deadline = (datetime.now(timezone.utc) + timedelta(seconds=130)).isoformat().replace("+00:00", "Z")
    private["pipeline"]["_delivery"] = {"deliveryMode": "working_tree", "branch": None, "deadline": deadline}
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "deadline-run")
    assert 5 < supervisor.deadline - time.monotonic() <= 10.5

    private["pipeline"]["_delivery"]["deadline"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "late-deadline-run")
    assert 15 < supervisor.deadline - time.monotonic() <= 20


# ── session/configure ───────────────────────────────────────────────────────

def configure(config, monkeypatch, **params):
    monkeypatch.setattr(acp_server, "load_config", lambda: (config, "fixture-config"))
    agent = acp_server.PipelineAgent()
    session = asyncio.run(agent.new_session(cwd="/tmp"))
    result = asyncio.run(agent.ext_method("agents-pipeline/session/configure", {
        "sessionId": session.session_id, "mode": "existing_project", **params}))
    return agent, session.session_id, result


def test_commit_needs_the_opencode_agent_executor(config, repo, monkeypatch):
    config["pipeline"]["executor"] = "legacy"
    with pytest.raises(acp.RequestError) as error:
        configure(config, monkeypatch, projectPath=str(repo), deliveryMode="commit", branch=BRANCH)
    assert error.value.data == {"deliveryMode": "commit needs the opencode_agent executor"}


def test_commit_refuses_a_wrong_branch(config, repo, monkeypatch):
    with pytest.raises(acp.RequestError) as error:
        configure(config, monkeypatch, projectPath=str(repo), deliveryMode="commit", branch="ai/OTHER-1")
    assert "branch" in error.value.data


@pytest.mark.parametrize("deadline", ["tomorrow", "2030-01-01T00:00:00", "2020-01-01T00:00:00Z"])
def test_configure_refuses_a_bad_or_past_deadline(config, repo, monkeypatch, deadline):
    with pytest.raises(acp.RequestError) as error:
        configure(config, monkeypatch, projectPath=str(repo), deliveryMode="commit", branch=BRANCH, deadline=deadline)
    assert "deadline" in error.value.data


def test_configure_without_delivery_mode_keeps_working_tree(config, project, monkeypatch):
    captured = []
    monkeypatch.setattr(acp_server, "run_pipeline", lambda config, **kwargs: captured.append(config) or False)
    agent, session_id, result = configure(config, monkeypatch, projectPath=str(project))  # not a Git repo

    assert result["deliveryMode"] == "working_tree" and result["branch"] is None
    status = asyncio.run(agent.ext_method("agents-pipeline/run/status", {"sessionId": session_id}))
    assert status["delivery"] == {"mode": "working_tree", "branch": None, "commits": [],
                                  "head": None, "uncommitted": None}
    asyncio.run(agent.prompt(session_id=session_id, prompt=[acp.text_block("run")]))
    assert captured[0]["pipeline"]["_delivery"]["deliveryMode"] == "working_tree"


# ── commit identity, staged and ignored files, branch change ───────────────

@pytest.mark.parametrize("source, identity", [
    ("none", "work4me <work4me@localhost>"),
    ("env", "AI SDLC <ai-sdlc@localhost>"),
    ("config", "Repo Owner <owner@example.test>"),
])
def test_commit_identity_falls_back_to_work4me_only_when_git_has_none(config, repo, no_identity, two_tasks,
                                                                     monkeypatch, source, identity):
    if source == "env":
        for role in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{role}_NAME", "AI SDLC")
            monkeypatch.setenv(f"GIT_{role}_EMAIL", "ai-sdlc@localhost")
    if source == "config":
        git(repo, "config", "user.name", "Repo Owner")
        git(repo, "config", "user.email", "owner@example.test")
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo)

    assert passed and len(delivery[0]["commits"]) == 2
    assert git(repo, "log", "--format=%an <%ae>|%cn <%ce>", f"{baseline}..HEAD").splitlines() == [f"{identity}|{identity}"] * 2
    # Git config is never written.
    assert list(no_identity.iterdir()) == []
    if source != "config":
        assert subprocess.run(["git", "-C", str(repo), "config", "user.name"], capture_output=True).returncode == 1


def test_a_file_someone_else_staged_stays_out_of_task_commits(config, repo, two_tasks, monkeypatch):
    # The person stages it after the run's clean-worktree check.
    monkeypatch.setattr(NativeSupervisor, "_refuse_dirty_worktree", lambda self: None)
    (repo / "notes.md").write_text("Staged by a person.\n")
    git(repo, "add", "notes.md")
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo)

    assert passed and len(delivery[0]["commits"]) == 2
    committed = git(repo, "diff", "--name-only", baseline, "HEAD").splitlines()
    assert "notes.md" not in committed
    assert git(repo, "diff", "--cached", "--name-only") == "notes.md"
    assert delivery[0]["uncommitted"] is True


def test_a_new_gitignored_file_is_never_committed(config, repo, two_tasks):
    (repo / ".gitignore").write_text("*.log\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore logs")
    two_tasks.extra_files["debug.log"] = "local output\n"
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo)

    assert passed and len(delivery[0]["commits"]) == 2
    assert "debug.log" in report["tasks"][0]["files"]  # the task did change it
    assert (repo / "debug.log").exists()
    assert "debug.log" not in git(repo, "diff", "--name-only", baseline, "HEAD").splitlines()
    assert git(repo, "ls-files", "debug.log") == ""


def test_a_branch_change_after_configure_fails_delivery_without_a_commit(config, repo, two_tasks):
    baseline = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "-c", "ai/OTHER-1")  # after configure checked BRANCH
    passed, report, delivery = run_commit(config, repo)

    assert not passed and report["terminal_reason"] == "commit_failed"
    assert git(repo, "rev-parse", "HEAD") == git(repo, "rev-parse", BRANCH) == baseline
    assert delivery[0]["commits"] == [] and delivery[0]["head"] == baseline
    assert git(repo, "branch", "--show-current") == "ai/OTHER-1"


# ── a dirty worktree before the run ─────────────────────────────────────────

def test_commit_mode_refuses_a_dirty_worktree_before_opencode_starts(config, repo, two_tasks):
    git(repo, "mv", "legacy.ts", "renamed.ts")  # staged rename
    (repo / "service.ts").write_text("// left over from a failed run\n")
    for number in range(21):
        (repo / f"left-{number:02}.ts").write_text("export {};\n")
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo)

    assert not passed and not report["passed"] and report["terminal_reason"] == "dirty_worktree"
    assert two_tasks.instances == [] and report["tasks"] == []  # OpenCode never started
    assert git(repo, "rev-parse", "HEAD") == baseline
    assert delivery[0]["commits"] == [] and delivery[0]["uncommitted"] is True
    run = next(path for path in Path(config["pipeline"]["runs_dir"]).iterdir() if path.is_dir())
    journal = json.loads((run / "execution" / "journal.json").read_text())
    assert journal["failure_reason"] == "dirty_worktree"
    detail = journal["failure_detail"]
    named = detail.split(": ", 1)[1].rsplit(" and ", 1)[0].split(", ")
    assert len(named) == 20 and detail.endswith(" and 3 more")
    assert {"renamed.ts", "service.ts", "left-00.ts"} <= set(named)
    assert all(path in {"renamed.ts", "service.ts"} or path.startswith("left-") for path in named)  # paths only
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["failure_reason"] == "dirty_worktree"


def test_working_tree_mode_still_runs_on_a_dirty_worktree(config, repo, two_tasks):
    (repo / "notes.md").write_text("Left by a person.\n")
    baseline = git(repo, "rev-parse", "HEAD")
    passed, report, delivery = run_commit(config, repo, deliveryMode="working_tree", branch=None)

    assert passed and report["terminal_reason"] == "completed" and two_tasks.instances
    assert git(repo, "rev-parse", "HEAD") == baseline
    assert delivery[0]["mode"] == "working_tree" and delivery[0]["commits"] == []


def test_commit_mode_runs_on_a_clean_worktree_with_only_ignored_files(config, repo, two_tasks):
    (repo / ".gitignore").write_text("*.log\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore logs")
    (repo / "local.log").write_text("ignored output\n")
    passed, report, delivery = run_commit(config, repo)

    assert passed and report["terminal_reason"] == "completed" and two_tasks.instances
    assert len(delivery[0]["commits"]) == 2


def test_configure_accepts_the_pipeline_deadline_form(config, repo, monkeypatch):
    deadline = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    assert deadline.endswith("+00:00") and len(deadline) == len("2026-12-01T05:00:00+00:00")
    _, _, result = configure(config, monkeypatch, projectPath=str(repo), deliveryMode="commit", branch=BRANCH,
                             deadline=deadline)
    assert result["deliveryMode"] == "commit" and result["deadline"] == deadline
