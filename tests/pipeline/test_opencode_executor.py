"""Native supervisor behavior through the real private MCP control service.

The fake runtime replaces model/tool turns, not validation, evidence or the
public runner/ACP finalization. Real-binary coverage lives in the probe tool.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
import threading
import time
import subprocess
from types import SimpleNamespace

import pytest
import requests

from pipeline import acp_server, runner
from pipeline.opencode.executor import NativeModelTimedOut, NativeSupervisor
from pipeline.opencode.policy import COORDINATOR, REVIEWER, WORKER
from pipeline.opencode.runtime import OpenCodeError
from pipeline.opencode.settings import OpenCodeSettings
from pipeline.opencode.bridge import ControlService
from pipeline.config_validation import validate_config


REQUEST = "AC-001: Quote.total is numeric 2. AC-002: Quote.currency is THB. Preserve the Quote interface."


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "models.ts").write_text("export interface Quote { total: number; currency: string }\n")
    (root / "service.ts").write_text('import { Quote } from "./models";\nexport const quote: Quote = { total: 1, currency: "USD" };\n')
    (root / ".github").mkdir()
    (root / ".github" / "policy.yml").write_text("protected: true\n")
    return root


@pytest.fixture
def config(tmp_path):
    return {"litellm_url": "https://fixture.test/v1", "litellm_key": "fixture-private-key",
            "models": {"design": {"model": "coordinator-fixture", "provider": "acp"},
                       "specialist": {"model": "worker-fixture", "provider": "acp"}},
            "pipeline": {"executor": "opencode_agent", "runs_dir": str(tmp_path / "runs"),
                         "output_dir": "product", "tests_dir": "tests", "max_retries": 1,
                         "opencode": {"wall_timeout_s": 20}},
            "languages": {"typescript": {"file_extension": [".ts"], "test_framework_name": "vitest"}}}


@pytest.fixture
def engine(monkeypatch):
    state = SimpleNamespace(scenario="repair", instances=[], trace=[], worker_started=threading.Event(), ambiguous=False, unknown_post=False,
                            prefill_rejections={}, prompts=[], report_before_rejection=False, omitted_reports={}, saved_reports={}, contradictory_reviews=0,
                            prefill_error={"name": "APIError", "data": {
                                "message": "This model does not support assistant message prefill. "
                                           "The conversation must end with a user message.",
                                "statusCode": 400, "isRetryable": False,
                            }})

    class Runtime:
        def __init__(self, workspace, config, **kwargs):
            self.root = workspace
            self.config = config
            self.closed = threading.Event()
            self.process = SimpleNamespace(poll=lambda: 0 if self.closed.is_set() else None)
            self.messages = {}
            self.busy = {}
            self.threads = []
            self.worker_count = 0
            self.prompt_posts = 0
            state.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

        def close(self):
            self.closed.set()

        def create_session(self, title):
            session_id = "ses_fixture" + str(len(self.messages) + 1)
            self.messages[session_id] = []
            return session_id

        def call(self, name, **arguments):
            env = self.config["mcp"]["work4me"]["environment"]
            with requests.Session() as http:
                http.trust_env = False
                answer = http.post(env["WORK4ME_CONTROL_URL"],
                                   headers={"Authorization": "Bearer " + env["WORK4ME_CONTROL_TOKEN"]},
                                   json={"name": name, "arguments": arguments}, timeout=10).json()
            state.trace.append((name, answer))
            return answer.get("result") if answer.get("ok") else None

        def coordinator(self, prompt):
            if state.scenario == "needs_input":
                return {"status": "blocked", "summary": "Essential input is missing.", "needs_input": ["Which currency is required?"]}
            if "FRESH SESSION CONTINUATION:" in prompt:
                return {"status": "completed", "summary": "Existing tasks and gates are complete.", "needs_input": []}
            if state.scenario == "premature" or "completion claim" in prompt:
                return {"status": "completed", "summary": "Claimed completion", "needs_input": []}
            self.call("register_task", key="quote", title="Implement quote values", description="Implement both approved ACs.",
                      acceptance_criteria=["Quote total is numeric two and currency is THB."],
                      requirement_refs=["AC-001", "AC-002"], depends_on=[])
            for attempt in range(3):
                if self.closed.is_set():
                    break
                delegated = self.call("delegate", task_id="T-001", brief=f"Implementation/repair attempt {attempt + 1}.")
                if delegated is None:
                    break
                receipt = self.call("validate")
                if not receipt or not receipt["passed"]:
                    continue
                review = self.call("review")
                if review and review["accepted"]:
                    if state.scenario == "stale":
                        target = self.root / "service.ts"
                        target.write_text(target.read_text().replace("total: 2", "total: 3"))
                    if state.scenario == "late_task":
                        self.call("register_task", key="late", title="Late task", description="New work after review.",
                                  acceptance_criteria=["Inspect source."], requirement_refs=[], depends_on=[])
                        self.call("delegate", task_id="T-002", brief="Inspect current source.")
                    break
            return {"status": "completed", "summary": "Implementation, validation and review attempted.", "needs_input": []}

        def worker(self):
            self.worker_count += 1
            state.worker_started.set()
            if state.scenario == "cancel":
                self.closed.wait(5)
                return {"status": "blocked", "summary": "Cancelled.", "limitations": [], "needs_input": []}
            if state.scenario == "forbidden":
                (self.root / ".github" / "policy.yml").write_text("protected: false\n")
            else:
                total = '"2"' if self.worker_count == 1 else "2"
                currency = "THB" if self.worker_count >= 3 else "USD"
                (self.root / "service.ts").write_text(
                    'import { Quote } from "./models";\n'
                    f'export const quote: Quote = {{ total: {total}, currency: "{currency}" }};\n'
                )
            if state.scenario == "malformed":
                return {"status": "success", "files": ["invented.ts"]}
            return {"status": "completed", "summary": "Edited the candidate.", "limitations": ["Tests not run."], "needs_input": []}

        def reviewer(self):
            if state.contradictory_reviews:
                state.contradictory_reviews -= 1
                return {"accepted": False, "summary": "Rejected without a defect.", "findings": [
                    {"file_path": "service.ts", "message": "No AC violation.", "task_ids": ["T-001"]}], "limitations": []}
            accepted = 'currency: "THB"' in (self.root / "service.ts").read_text()
            return {"accepted": accepted, "summary": "Reviewed actual quote source.",
                    "findings": [] if accepted else [{"file_path": "service.ts", "message": "AC-002 requires THB.", "task_ids": ["T-001"]}],
                    "limitations": ["Runtime tests pending."]}

        def request(self, method, path, payload=None):
            if self.closed.is_set():
                raise OpenCodeError("Fixture runtime stopped")
            if path == "/doc":
                if state.scenario == "unknown_api":
                    return {"paths": {}}
                return {"paths": {name: {} for name in (
                    "/session", "/session/status", "/session/{sessionID}/message",
                    "/session/{sessionID}/prompt_async", "/session/{sessionID}/abort")}}
            if path == "/mcp":
                return {"work4me": {"status": "connected"}}
            if path == "/session/status":
                return {key: {"type": "busy"} for key in self.busy}
            session_id = path.split("/")[2]
            if method == "GET":
                return list(self.messages[session_id])
            assert path.endswith("/prompt_async")
            self.prompt_posts += 1
            state.prompts.append({"session_id": session_id, "agent": payload["agent"],
                                  "text": payload["parts"][0]["text"],
                                  "source_before": (self.root / "service.ts").read_text()})
            if state.unknown_post:
                raise OpenCodeError("Prompt acceptance is unknown")
            self.messages[session_id].append({"info": {"id": payload["messageID"], "role": "user"}, "parts": []})
            self.busy[session_id] = True

            def finish():
                try:
                    agent = payload["agent"]
                    report_only = "REPORT SUBMISSION ONLY:" in payload["parts"][0]["text"]
                    if report_only:
                        value = state.saved_reports[agent]
                    else:
                        value = (self.coordinator(payload["parts"][0]["text"]) if agent == COORDINATOR
                                 else self.worker() if agent == WORKER else self.reviewer())
                    state.saved_reports[agent] = value
                    omit = state.omitted_reports.get(agent, 0) > 0
                    if omit:
                        state.omitted_reports[agent] -= 1
                    if self.closed.is_set():
                        return
                    prefill_rejected = state.prefill_rejections.get(agent, 0) > 0
                    if prefill_rejected:
                        state.prefill_rejections[agent] -= 1
                    if ((prefill_rejected and state.report_before_rejection) or
                            (not prefill_rejected and not omit and not
                             (state.scenario in {"missing_report", "native_error"} and agent == WORKER))):
                        self.call({COORDINATOR: "coordinator_report", WORKER: "worker_report", REVIEWER: "review_report"}[agent], **value)
                    parts = ([{"type": "tool", "tool": "bash", "state": {"status": "error", "error": "Permission denied for bash"}}]
                             if state.scenario == "denied_tool" and agent == WORKER else [])
                    if state.scenario == "denied_exploration":
                        parts = [{"type": "tool", "tool": "glob", "state": {
                            "status": "error", "input": {"path": "/outside/project", "pattern": "**/*.ts"},
                            "error": 'The user has specified a rule which prevents this call: '
                                     '[{"permission":"external_directory","pattern":"*","action":"deny"}]',
                        }}]
                    if state.scenario in {"denied_workspace_edit", "denied_protected_edit"} and agent == WORKER:
                        target = self.root / ("service.ts" if state.scenario == "denied_workspace_edit" else ".github/policy.yml")
                        parts = [{"type": "tool", "tool": "apply_patch", "state": {
                            "status": "error", "input": {"patchText": f"*** Begin Patch\n*** Update File: {target}\n@@\n-private source\n+private replacement\n*** End Patch"},
                            "error": "Permission denied for edit",
                        }}]
                    self.messages[session_id].append({"info": {
                        "id": "msg_reply" + payload["messageID"], "sessionID": session_id, "role": "assistant",
                        "agent": agent,
                        "parentID": payload["messageID"], "time": {"completed": 1}, "structured": value,
                        "error": state.prefill_error if prefill_rejected else {"name": "UnknownError", "data": {
                            "message": "Stream failed using fixture-private-key",
                            "responseBody": "private-response-body", "responseHeaders": {"authorization": "private-header"},
                        }} if state.scenario == "native_error" and agent == WORKER else None,
                        "tokens": {"input": 10, "output": 5, "reasoning": 0}, "cost": 0,
                    }, "parts": parts})
                except requests.RequestException:
                    if not self.closed.is_set():
                        raise
                finally:
                    self.busy.pop(session_id, None)

            thread = threading.Thread(target=finish, daemon=True)
            self.threads.append(thread)
            thread.start()
            if state.ambiguous:
                state.ambiguous = False
                raise OpenCodeError("Ambiguous fixture POST timeout")
            return None

    monkeypatch.setattr("pipeline.opencode.executor.OpenCodeRuntime", Runtime)
    yield state
    for instance in state.instances:
        instance.close()
        for thread in instance.threads:
            thread.join(timeout=5)
            assert not thread.is_alive()


def artifacts(config):
    run = next(path for path in Path(config["pipeline"]["runs_dir"]).iterdir() if path.is_dir())
    return run, json.loads((run / "manifest.json").read_text()), json.loads((run / "execution" / "report.json").read_text())


def test_static_and_review_findings_repair_automatically_without_renumbering(config, project, engine):
    updates = []
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project), progress=updates.append)
    run, manifest, report = artifacts(config)
    journal = json.loads((run / "execution" / "journal.json").read_text())
    assert [receipt["passed"] for receipt in journal["validations"]] == [False, True, True]
    assert [review["accepted"] for review in journal["reviews"]] == [False, True]
    assert journal["reviews"][0]["session_id"] != journal["reviews"][1]["session_id"]
    task, = report["tasks"]
    assert task["id"] == "T-001" and len(task["attempts"]) == 3
    assert len({attempt["session_id"] for attempt in task["attempts"]}) == 1
    assert report["validation"]["source_digest"] == report["review"]["source_digest"] == report["source_digest"]
    result = json.loads((run / "implementation-result.json").read_text())
    assert result["tasks"] == [{"id": "T-001", "work_item_id": "quote", "title": "Implement quote values",
                                "status": "done", "commits": [], "files": ["service.ts"]}]
    assert {claim["ac_id"] for claim in result["ac_coverage"]} == {"AC-001", "AC-002"}
    assert result["unit_tests"] is None and result["lint"] == "not_run"
    assert json.loads((run / "testing-handoff.json").read_text())["runtimes"] == ["typescript"]
    assert manifest["status"] == "validation_passed_external_testing_pending"
    assert all(report["cleanup"].values())
    assert not (run / "design" / "plan.json").exists()
    assert updates[-1]["validation_status"] == "passed"
    final_worker = [update for update in updates if update.get("task")][-1]
    assert final_worker["tasks_total"] == 1
    assert final_worker["tasks_started"] == final_worker["tasks_completed"] == 3
    assert "fixture-private-key" not in "".join(path.read_text() for path in (run / "execution").rglob("*.json"))


@pytest.mark.parametrize("scenario", ["premature", "malformed", "forbidden", "stale", "late_task", "missing_report", "denied_tool", "unknown_api"])
def test_invalid_completion_or_scope_violation_cannot_pass(config, project, engine, scenario):
    engine.scenario = scenario
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project)) is False
    run, manifest, report = artifacts(config)
    assert manifest["status"] == "failed" and report["passed"] is False
    assert all(task["status"] != "done" for task in json.loads((run / "implementation-result.json").read_text())["tasks"])
    assert all(report["cleanup"].values())


def test_denied_exploration_can_finish_repairs_validation_and_review(config, project, engine):
    engine.scenario = "denied_exploration"
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, manifest, report = artifacts(config)
    assert report["passed"] and report["terminal_reason"] == "completed"
    assert report["policy_violations"]
    assert all(item["recoverable"] for item in report["policy_violations"])
    assert all(item["input"] == {"path": "/outside/project", "pattern": "**/*.ts"}
               for item in report["policy_violations"])
    assert len(report["tasks"][0]["attempts"]) == 3
    assert report["validation"]["passed"] and report["review"]["accepted"]
    assert report["validation"]["source_digest"] == report["review"]["source_digest"] == report["source_digest"]
    assert all(report["cleanup"].values())
    assert manifest["status"] == "validation_passed_external_testing_pending"
    policy = engine.instances[0].config
    assert policy["permission"] == {"*": "deny"}
    assert all(agent["permission"]["external_directory"] == "allow" for agent in policy["agent"].values())


def test_denied_workspace_edit_can_recover_and_pass_all_gates(config, project, engine):
    engine.scenario = "denied_workspace_edit"
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, manifest, report = artifacts(config)
    assert report["validation"]["passed"] and report["review"]["accepted"]
    assert report["policy_violations"] and all(item["recoverable"] for item in report["policy_violations"])
    assert all(item["input"] == {"paths": [str(project / "service.ts")], "paths_complete": True}
               for item in report["policy_violations"])
    assert "private replacement" not in (run / "execution/native-messages.json").read_text()
    assert all(report["cleanup"].values())


def test_protected_edit_stays_fatal_and_preserves_permission_failure(config, project, engine):
    engine.scenario = "denied_protected_edit"
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert report["terminal_reason"] == "native_policy_violation"
    assert "Native permission policy blocked apply_patch" in journal["failure_detail"]
    assert str(project / ".github/policy.yml") in journal["failure_detail"]
    assert not report["policy_violations"][0]["recoverable"]
    assert (project / ".github/policy.yml").read_text() == "protected: true\n"
    assert all(report["cleanup"].values())


def test_native_error_message_survives_cleanup_with_credentials_redacted(config, project, engine):
    engine.scenario = "native_error"
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project)) is False
    run, _, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert journal["failure_detail"] == "Native UnknownError: Stream failed using <private>"
    errors = [op["error"] for op in journal["operations"] if "error" in op]
    assert errors == [{"name": "UnknownError", "message": "Stream failed using <private>"}]
    messages = json.loads((run / "execution/native-messages.json").read_text())
    assert any(m.get("error_detail") == errors[0] for m in messages)
    persisted = "".join(p.read_text() for p in (run / "execution").rglob("*.json"))
    assert all(value not in persisted for value in ("fixture-private-key", "private-response-body", "private-header"))
    assert all(report["cleanup"].values())


@pytest.mark.parametrize("tool,recoverable", [
    ("read", True), ("glob", True), ("grep", True), ("list", True),
    ("bash", False), ("edit", False), ("task", False), ("unknown", False),
])
def test_denial_classification_and_bounded_path_diagnostics(config, project, tmp_path, tool, recoverable):
    private = copy.deepcopy(config)
    private["pipeline"]["_existing_project_path"] = str(project)
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "denial-run")
    inputs = {"path": "/outside/" + "x" * 2000, "filePath": "/outside/file.ts", "pattern": "private-search-text",
              "content": "private-file-content", "command": "private-command", "apiKey": "private-key"}
    message = {"info": {"id": "msg_denied", "sessionID": "ses_test", "role": "assistant",
                        "time": {"completed": 1}},
               "parts": [{"type": "tool", "tool": tool,
                          "state": {"status": "error", "input": inputs, "error": "Permission denied"}}]}
    supervisor._observe_messages([message])
    supervisor._observe_messages([message])  # polling must not duplicate the event
    violation, = supervisor.policy_violations
    assert violation["recoverable"] is recoverable
    assert supervisor.fatal_reason == (None if recoverable else "native_policy_violation")
    recorded = supervisor.messages["msg_denied"]["tools"][0]
    if recoverable:
        assert len(recorded["input"]["path"]) == 1024
        assert recorded["input"]["filePath"] == "/outside/file.ts"
        assert ("pattern" in recorded["input"]) is (tool == "glob")
    elif tool == "edit":
        assert recorded["input"] == {"paths": ["/outside/file.ts"], "paths_complete": True}
    else:
        assert "input" not in recorded
    persisted = (tmp_path / "denial-run" / "execution" / "native-messages.json").read_text()
    assert all(secret not in persisted for secret in ("private-file-content", "private-command", "private-key"))
    supervisor._save()
    journal = json.loads((tmp_path / "denial-run" / "execution" / "journal.json").read_text())
    assert journal["policy_violations"] == [violation]


@pytest.mark.parametrize("tool,targets,agent,recoverable", [
    ("edit", ["service.ts"], WORKER, True),
    ("write", ["src/new.ts"], WORKER, True),
    ("apply_patch", ["service.ts", "src/new.ts"], WORKER, True),
    ("apply_patch", ["service.ts", ".github/workflow.yml"], WORKER, False),
    ("apply_patch", ["service.ts", "../outside.ts"], WORKER, False),
    ("apply_patch", [".env"], WORKER, False),
    ("apply_patch", [".env.example", "Dockerfile"], WORKER, True),
    ("apply_patch", ["config/.env.example"], WORKER, True),
    ("apply_patch", [".env.local"], WORKER, False),
    ("apply_patch", [".github/.env.example"], WORKER, False),
    ("apply_patch", ["tasks.md"], WORKER, False),
    ("apply_patch", ["code_manifest.json"], WORKER, False),
    ("edit", ["service.ts"], REVIEWER, False),
    ("edit", ["service.ts"], COORDINATOR, False),
])
def test_edit_recovery_checks_every_target_and_role(config, project, tmp_path, tool, targets, agent, recoverable):
    private = copy.deepcopy(config)
    private["pipeline"]["_existing_project_path"] = str(project)
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "edit-denial")
    inputs = ({"patchText": "*** Begin Patch\n" + "".join(f"*** Update File: {target}\n@@\n-private source\n+private replacement\n" for target in targets) + "*** End Patch"}
              if tool == "apply_patch" else {"filePath": targets[0], "content": "private source"})
    supervisor._observe_messages([{"info": {"id": "msg_edit", "sessionID": "ses_edit", "role": "assistant",
                                              "agent": agent, "time": {"completed": 1}},
                                   "parts": [{"type": "tool", "tool": tool,
                                              "state": {"status": "error", "input": inputs, "error": "Permission denied"}}]}])
    assert supervisor.policy_violations[0]["recoverable"] is recoverable
    assert supervisor.fatal_reason == (None if recoverable else "native_policy_violation")
    assert "private source" not in (tmp_path / "edit-denial/execution/native-messages.json").read_text()


def test_edit_targets_fail_closed_for_moves_links_and_unverified_inputs(project):
    import os
    from pipeline.opencode.permissions import edit_targets, workspace_edit_allowed
    patch = "*** Begin Patch\n*** Update File: service.ts\n*** Move to: ../outside.ts\n@@\n-old\n+new\n*** End Patch"
    assert edit_targets("apply_patch", {"patchText": patch}) == ["service.ts", "../outside.ts"]
    assert not workspace_edit_allowed(edit_targets("apply_patch", {"patchText": patch}), project)
    outside = project.parent / "outside.ts"
    outside.write_text("private source")
    (project / "linked.ts").symlink_to(outside)
    (project / "linked-dir").symlink_to(project.parent)
    os.link(outside, project / "hardlinked.ts")
    assert not workspace_edit_allowed(["linked.ts"], project)
    assert not workspace_edit_allowed(["linked-dir/outside.ts"], project)
    assert not workspace_edit_allowed(["hardlinked.ts"], project)
    assert not workspace_edit_allowed([str(outside)], project)
    assert not workspace_edit_allowed(["src/../.github/workflow.yml"], project)
    assert edit_targets("apply_patch", {"patchText": "unparsed patch with private source"}) is None
    assert edit_targets("apply_patch", {"patchText": "*** Begin Patch\n*** Unknown: path\n*** End Patch"}) is None
    assert edit_targets("edit", {"filePath": "x" * 1025}) is None
    assert edit_targets("unknown", {"filePath": "service.ts"}) is None
    assert not workspace_edit_allowed(None, project)


def test_artifact_failure_cannot_be_reported_as_a_successful_assignment(config, project, engine, monkeypatch):
    def fail_index(*args):
        raise OSError("Injected index failure")

    monkeypatch.setattr(runner, "append_index", fail_index)
    updates = []
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project), progress=updates.append) is False
    _, manifest, _ = artifacts(config)
    assert manifest["status"] == "failed"
    assert manifest["failure_reason"] == "run_index_finalization_failure"
    assert updates[-1]["outcome"] == "failed"


def test_exhausted_repair_budget_keeps_partial_edits_and_never_falls_back(config, project, engine, monkeypatch):
    config["pipeline"]["opencode"]["max_worker_attempts"] = 1
    monkeypatch.setattr(runner, "_run_pipeline_body", lambda *args: pytest.fail("implicit legacy fallback"))
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project)) is False
    run, manifest, report = artifacts(config)
    assert len(report["tasks"][0]["attempts"]) == 1
    assert 'total: "2"' in (project / "service.ts").read_text()
    assert json.loads((run / "changes.json").read_text())["partial_edits_possible"] is True
    assert manifest["validation_status"] == "failed"


def test_accepted_ambiguous_prompt_is_discovered_and_never_posted_twice(config, project, engine):
    engine.ambiguous = True
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, _ = artifacts(config)
    prompts = [op for op in json.loads((run / "execution" / "journal.json").read_text())["operations"] if op["kind"] == "prompt"]
    assert len(prompts) == engine.instances[0].prompt_posts == 6
    assert len({op["id"] for op in prompts}) == 6


def test_cancellation_stops_the_owned_runtime_and_reports_no_pass(config, project, engine):
    engine.scenario = "cancel"
    cancellation = threading.Event()
    result = []
    thread = threading.Thread(target=lambda: result.append(runner.run_pipeline(
        config, user_input=REQUEST, existing_project_path=str(project), cancellation=cancellation)))
    thread.start()
    assert engine.worker_started.wait(5)
    cancellation.set()
    thread.join(timeout=5)
    assert not thread.is_alive() and result == [False]
    _, manifest, report = artifacts(config)
    assert manifest["failure_reason"] == report["terminal_reason"] == "cancelled"
    assert engine.instances[0].closed.is_set()


def test_whole_assignment_deadline_stops_an_in_flight_worker(config, project, engine):
    config["pipeline"]["opencode"]["wall_timeout_s"] = 1
    engine.scenario = "cancel"
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project)) is False
    _, manifest, report = artifacts(config)
    assert manifest["failure_reason"] == "deadline_exhausted"
    assert all(report["cleanup"].values())


def test_unknown_prompt_acceptance_fails_without_replaying_it(config, project, engine):
    engine.unknown_post = True
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project)) is False
    run, _, report = artifacts(config)
    assert engine.instances[0].prompt_posts == 1
    assert report["tasks"] == []
    prompts = [op for op in json.loads((run / "execution" / "journal.json").read_text())["operations"] if op["kind"] == "prompt"]
    assert len(prompts) == 1 and prompts[0]["state"] == "ambiguous"


def test_missing_essential_input_is_a_failed_assignment_with_host_details(config, project, engine):
    engine.scenario = "needs_input"
    updates = []
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project), progress=updates.append) is False
    _, manifest, _ = artifacts(config)
    assert manifest["failure_reason"] == "coordinator_blocked"
    assert updates[-1]["needs_input"] == ["Which currency is required?"]


def test_writer_lease_serializes_concurrent_coordinator_requests(config, project, tmp_path, monkeypatch):
    private = copy.deepcopy(config)
    private["pipeline"]["_existing_project_path"] = str(project)
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "lease-run")
    for key in ("one", "two"):
        supervisor.dispatch("register_task", dict(key=key, title=key, description=key,
                            acceptance_criteria=[key], requirement_refs=[], depends_on=[]))
    active = 0
    peak = 0
    supervisor.runtime = SimpleNamespace(create_session=lambda title: "ses_" + title)

    def turn(*args):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        time.sleep(.05)
        active -= 1
        return {"status": "completed", "summary": "No edit required.", "limitations": [], "needs_input": []}

    monkeypatch.setattr(supervisor, "_turn", turn)
    threads = [threading.Thread(target=lambda task_id=task_id: supervisor.dispatch("delegate", {"task_id": task_id, "brief": "Inspect task"}))
               for task_id in ("T-001", "T-002")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert peak == 1


def test_task_references_and_unsupported_modes_fail_before_writes(config, project, tmp_path):
    for options in ({}, {"existing_project_path": str(project), "work_items": []}):
        kwargs = {"user_input": REQUEST} if "work_items" not in options else {"label": "invalid mode"}
        with pytest.raises(ValueError, match="fresh existing_project"):
            runner.run_pipeline(config, **kwargs, **options)
    assert not Path(config["pipeline"]["runs_dir"]).exists()
    with pytest.raises(ValueError, match="resume is not yet supported"):
        runner.resume_pipeline(config, "missing", ["T-001"], existing_project_path=str(project))
    private = copy.deepcopy(config)
    private["pipeline"]["_existing_project_path"] = str(project)
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "task-run")
    with pytest.raises(ValueError, match="approved request"):
        supervisor.dispatch("register_task", dict(key="bad", title="bad", description="bad",
                            acceptance_criteria=["bad"], requirement_refs=["AC-999"], depends_on=[]))
    assert supervisor.tasks == []


@pytest.mark.parametrize("settings", [{"max_tasks": True}, {"wall_timeout_s": 0}, {"max_cost_usd": 1}, {"max_steps": 201}])
def test_limits_are_bounded_and_unsupported_budget_claims_are_rejected(settings):
    with pytest.raises(ValueError):
        OpenCodeSettings.load(settings)


def test_assignment_deadline_defaults_and_long_run_limit():
    settings = OpenCodeSettings.load()
    assert settings.wall_timeout_s == 7200
    assert settings.startup_timeout_s == settings.request_timeout_s == 60
    assert OpenCodeSettings.load({"wall_timeout_s": 14400}).wall_timeout_s == 14400
    with pytest.raises(ValueError, match="wall_timeout_s"):
        OpenCodeSettings.load({"wall_timeout_s": 14401})


def test_executor_configuration_keeps_legacy_default_and_rejects_unknown_selectors(config):
    assert validate_config(config) == []
    config["pipeline"].pop("executor")
    assert validate_config(config) == []
    config["pipeline"]["executor"] = "unknown"
    assert any("pipeline.executor" in error for error in validate_config(config))


def test_acp_cancel_delivers_native_event(config, project, monkeypatch):
    monkeypatch.setattr(acp_server, "load_config", lambda: (config, "fixture-config"))
    agent = acp_server.PipelineAgent()
    received = []
    monkeypatch.setattr(acp_server, "run_pipeline", lambda *args, **kwargs: received.append(kwargs["cancellation"]) or False)

    async def exercise():
        response = await agent.initialize(protocol_version=1)
        metadata = response.agent_capabilities.field_meta["agents-pipeline"]
        assert "runResume" not in metadata
        assert metadata["supportedModes"] == ["existing_project"]
        with pytest.raises(acp_server.acp.RequestError):
            await agent.ext_method("agents-pipeline/run/resume", {})
        session = await agent.new_session(cwd=str(project))
        state = agent._sessions[session.session_id]
        state.project_path = str(project)
        agent._run_pipeline_safely(REQUEST, "native cancellation", lambda update: None,
                                   str(project), cancellation=state.cancellation)
        await agent.cancel(session.session_id)
        assert received == [state.cancellation] and received[0].is_set()

    asyncio.run(exercise())


def test_stdio_bridge_accepts_worker_reports_while_delegate_is_waiting():
    reported = threading.Event()

    def dispatch(name, arguments):
        if name == "delegate":
            if not reported.wait(3):
                raise ValueError("Deadlock waiting for worker report")
            return {"worker_finished": True}
        reported.set()
        return {"accepted": True}

    with ControlService(dispatch) as control:
        mcp = control.config(5)
        env = {**os.environ, **mcp["environment"]}
        frames = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "delegate", "arguments": {"task_id": "T-001", "brief": "Implement task"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "worker_report", "arguments": {"status": "completed", "summary": "Done", "limitations": [], "needs_input": []}}},
        ]
        process = subprocess.run(mcp["command"], input="".join(json.dumps(frame) + "\n" for frame in frames),
                                 env=env, capture_output=True, text=True, timeout=6, check=True)
    replies = {reply["id"]: reply["result"] for reply in map(json.loads, process.stdout.splitlines())}
    assert len(replies) == 2
    assert all(reply["isError"] is False for reply in replies.values())
    assert json.loads(replies[1]["content"][0]["text"]) == {"worker_finished": True}


@pytest.mark.parametrize("role", [WORKER, REVIEWER, COORDINATOR])
@pytest.mark.parametrize("reason", ["assistant_prefill_rejected", "native_model_timeout"])
def test_terminal_error_continues_in_fresh_session_and_keeps_completion_gates(config, project, engine, role, reason):
    engine.prefill_rejections[role] = 1
    if reason == "native_model_timeout":
        engine.prefill_error = {"name": "UnknownError", "data": {"message": "The operation timed out."}}
    updates = []
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project), progress=updates.append)
    run, manifest, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    failed, = [op for op in journal["operations"] if op.get("error")]
    replacement = next(session for session in journal["sessions"] if session.get("continued_from"))
    assert failed["state"] == "incomplete"
    assert replacement["continued_from"] == failed["session_id"]
    assert failed["recovery_session_id"] == replacement["id"]
    assert replacement["role"] == role
    assert replacement["rollover_reason"] == reason
    handoff, = [prompt for prompt in engine.prompts if "FRESH SESSION CONTINUATION:" in prompt["text"]]
    assert handoff["session_id"] == replacement["id"]
    assert REQUEST in handoff["text"]
    assert "service.ts" in handoff["text"]
    assert "CURRENT SUPERVISOR STATE:" in handoff["text"]
    if reason == "native_model_timeout":
        assert "confirmed timeout" in handoff["text"]
    # Earlier source edits survive the transition and remain visible to the new session.
    expected_source = 'total: "2"' if role == WORKER else 'total: 2'
    assert expected_source in handoff["source_before"]
    task, = report["tasks"]
    if role == WORKER:
        assert len(task["attempts"]) == 2  # rollover does not consume a repair attempt
        assert task["attempts"][0]["session_ids"] == [failed["session_id"], replacement["id"]]
        assert all(attempt["session_id"] == replacement["id"] for attempt in task["attempts"])
    elif role == REVIEWER:
        assert journal["reviews"][0]["session_id"] == replacement["id"]
    else:
        assert len(task["attempts"]) == 3
    assert report["validation"]["source_digest"] == report["review"]["source_digest"] == report["source_digest"]
    assert manifest["status"] == "validation_passed_external_testing_pending"
    assert any(update.get("phase") == "session_recovery" for update in updates)
    assert all(report["cleanup"].values())


@pytest.mark.parametrize("limit", [0, 1, 2])
@pytest.mark.parametrize("timeout", [False, True])
def test_repeated_terminal_error_is_bounded(config, project, engine, limit, timeout):
    config["pipeline"]["opencode"]["max_session_rollovers"] = limit
    engine.prefill_rejections[WORKER] = 10
    if timeout:
        engine.prefill_error = {"name": "UnknownError", "data": {"message": "The operation timed out."}}
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    workers = [s for s in journal["sessions"] if s["role"] == WORKER]
    assert len(workers) == limit + 1
    assert "rollover budget exhausted" in journal["failure_detail"]
    assert len(report["tasks"][0]["attempts"]) == 1
    assert report["tasks"][0]["status"] == "incomplete"
    assert all(report["cleanup"].values())


def test_prefill_rollover_respects_total_session_budget(config, project, engine):
    config["pipeline"]["opencode"].update(max_sessions=3, max_session_rollovers=5)
    engine.prefill_rejections[WORKER] = 10
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, _ = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert len(journal["sessions"]) == 3
    assert journal["failure_detail"] == "Native session budget exhausted"


@pytest.mark.parametrize("name,status,message", [
    ("APIError", 400, "Invalid tool arguments"),
    ("APIError", 500, "This model does not support assistant message prefill."),
    ("UnknownError", 400, "This model does not support assistant message prefill."),
    ("UnknownError", 408, "Upstream timeout with uncertain tool execution"),
])
def test_other_native_errors_do_not_start_replacement_sessions(config, project, engine, name, status, message):
    engine.prefill_rejections[WORKER] = 1
    engine.prefill_error = {"name": name, "data": {"statusCode": status, "message": message}}
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, _ = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert len([s for s in journal["sessions"] if s["role"] == WORKER]) == 1
    assert not any(s.get("continued_from") for s in journal["sessions"])
    assert journal["failure_detail"] == f"Native {name}: {message}"


@pytest.mark.parametrize("timeout", [False, True])
def test_rollover_requires_a_new_report_even_if_failed_session_reported(config, project, engine, timeout):
    engine.prefill_rejections[WORKER] = 1
    if timeout:
        engine.prefill_error = {"name": "UnknownError", "data": {"message": "The operation timed out."}}
    engine.report_before_rejection = True
    engine.scenario = "missing_report"
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert any(s.get("continued_from") for s in journal["sessions"])
    assert "ended without submitting work4me_worker_report" in journal["failure_detail"]
    assert report["tasks"][0]["status"] == "incomplete"


@pytest.mark.parametrize("state", ["running", "incomplete"])
def test_coordinator_timeout_refuses_unresolved_scheduler_operations(config, project, tmp_path, monkeypatch, state):
    config["pipeline"]["_existing_project_path"] = str(project)
    supervisor = NativeSupervisor(config, REQUEST, tmp_path / "run")
    supervisor.sessions.append({"id": "ses_old", "role": COORDINATOR, "task_id": None})
    supervisor.operations.append({"kind": "tool", "state": state, "name": "delegate"})

    def timed_out(*args):
        raise NativeModelTimedOut("Native UnknownError: The operation timed out.")

    monkeypatch.setattr(supervisor, "_turn_once", timed_out)
    with pytest.raises(OpenCodeError, match="coordinator operation is unresolved"):
        supervisor._turn("ses_old", REQUEST, COORDINATOR, {})
    assert len(supervisor.sessions) == 1


@pytest.mark.parametrize("value", [-1, 6, True, 1.5])
def test_session_rollover_setting_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="max_session_rollovers"):
        OpenCodeSettings.load({"max_session_rollovers": value})


def test_subscription_executor_routes_roles_without_gateway_and_exports_no_credentials(config, project, engine):
    from pipeline.config_validation import validate_config
    config.pop("litellm_url")
    config.pop("litellm_key")
    config["pipeline"]["opencode"].update(model_provider="chatgpt", chatgpt_auth_file="/private/subscription/auth.json")
    for role in ("design", "specialist"):
        config["models"][role]["model"] = "gpt-5.4"
    assert validate_config(config) == []
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    native = engine.instances[0].config
    assert native["enabled_providers"] == ["openai"]
    assert native["model"] == "openai/gpt-5.4"
    assert all(agent["model"] == "openai/gpt-5.4" for agent in native["agent"].values())
    run, _, _ = artifacts(config)
    policy = json.loads((run / "execution/policy.json").read_text())
    assert set(policy["provider"]) == {"openai"}
    assert "apiKey" not in json.dumps(policy)


@pytest.mark.parametrize("options", [
    {"model_provider": "other"},
    {"model_provider": "chatgpt"},
    {"model_provider": "chatgpt", "chatgpt_auth_file": "relative/auth.json"},
    {"chatgpt_auth_file": "/private/auth.json"},
])
def test_subscription_settings_reject_incomplete_or_ambiguous_options(options):
    with pytest.raises(ValueError):
        OpenCodeSettings.load(options)


def test_subscription_rejects_legacy_executor_and_non_gpt_roles(config):
    from pipeline.config_validation import validate_config
    config["pipeline"]["opencode"].update(model_provider="chatgpt", chatgpt_auth_file="/private/auth.json")
    assert any("explicit GPT" in message for message in validate_config(config))
    config["pipeline"]["executor"] = "legacy"
    assert any("requires pipeline.executor" in message for message in validate_config(config))


def test_explicit_ac_scope_reaches_native_gate_without_incidental_refs(config, project, engine):
    request = REQUEST + " Historical excluded AC-23 is not a requirement."
    assert runner.run_pipeline(config, user_input=request, existing_project_path=str(project),
                               approved_ac_ids=["AC-001", "AC-002"])
    run, _, report = artifacts(config)
    plan = json.loads((run / "execution/plan.json").read_text())
    assert plan["approved_ac_ids"] == ["AC-001", "AC-002"]
    assert report["review"]["accepted"]
    assert all("reviewers must not require them" in runtime.config["agent"][role]["prompt"]
               for runtime in engine.instances for role in (COORDINATOR, WORKER, REVIEWER))
    assert "_approved_ac_ids" not in config["pipeline"]


def test_conflicting_artifact_request_stops_before_runtime(config, project, engine):
    with pytest.raises(ValueError, match="host-owned"):
        runner.run_pipeline(config, user_input=REQUEST + " Write tasks.md and code_manifest.json.",
                            existing_project_path=str(project))
    assert not engine.instances
    assert not Path(config["pipeline"]["runs_dir"]).exists()


@pytest.mark.parametrize("role", [WORKER, REVIEWER, COORDINATOR])
def test_missing_report_is_recovered_without_repeating_work(config, project, engine, role):
    engine.omitted_reports[role] = 1
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert len(journal["report_recoveries"]) == 1
    assert journal["report_recoveries"][0]["agent"] == role
    assert report["review"]["accepted"]
    assert len(report["tasks"][0]["attempts"]) == 3
    reminder = [p for p in engine.prompts if "REPORT SUBMISSION ONLY:" in p["text"]]
    assert len(reminder) == 1
    assert len(report["sessions"]) == 4


def test_missing_report_recovery_is_bounded(config, project, engine):
    engine.scenario = "missing_report"
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, _ = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert "typed-report repair budget exhausted" in journal["failure_detail"]
    assert len(journal["report_recoveries"]) == 1


def test_contradictory_review_gets_clarification_without_automatic_acceptance(config, project, engine):
    engine.contradictory_reviews = 1
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, report = artifacts(config)
    journal = json.loads((run / "execution/journal.json").read_text())
    assert len(journal["review_clarifications"]) == 1
    assert journal["review_clarifications"][0]["original_report"]["accepted"] is False
    assert report["review"]["accepted"]


def test_contradictory_review_remains_rejected_after_clarification_limit(config, project, engine):
    engine.contradictory_reviews = 100
    assert not runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    _, _, report = artifacts(config)
    assert not report["review"]["accepted"]


def test_report_only_recovery_blocks_coordinator_side_effects(config, project, tmp_path):
    private = copy.deepcopy(config)
    private["pipeline"]["_existing_project_path"] = str(project)
    supervisor = NativeSupervisor(private, REQUEST, tmp_path / "report-only")
    supervisor.pending_reports["coordinator_report"] = {"report_only": True, "report": None}
    with pytest.raises(ValueError, match="Only typed report"):
        supervisor.dispatch("register_task", {})
    assert not supervisor.tasks


@pytest.mark.parametrize("name", ["max_report_repairs", "max_review_clarifications"])
@pytest.mark.parametrize("value", [-1, 3, True, 1.5])
def test_reporting_limits_are_finite(name, value):
    with pytest.raises(ValueError, match=name):
        OpenCodeSettings.load({name: value})
