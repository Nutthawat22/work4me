"""The project_commands MCP server from ACP new_session reaches the native workers only.

OpenCode is replaced by the fakes of test_opencode_executor; nothing starts a
real runtime or the MCP server process.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import acp
from acp.schema import EnvVariable, HttpMcpServer, McpServerStdio
import pytest

from pipeline import acp_server, runner
from pipeline.opencode.executor import PROJECT_COMMAND_TOOLS
from pipeline.opencode.policy import COORDINATOR, REVIEWER, WORKER

from test_opencode_executor import REQUEST, artifacts, config, engine, project  # noqa: F401 - shared fixtures

PRIVATE_URL = "postgresql://fixture-user:fixture-db-secret@db.test/ai_sdlc"
SERVER = {"command": "/usr/bin/python3", "args": ["-m", "fixture_commands", "--kind", "project_commands"],
          "env": {"AI_SDLC_DATABASE_URL": PRIVATE_URL, "AI_SDLC_COMMAND_CONTEXT": "fixture-context"}}


def stdio(name, command=SERVER["command"]):
    return McpServerStdio(name=name, command=command, args=SERVER["args"],
                          env=[EnvVariable(name=key, value=value) for key, value in SERVER["env"].items()])


def new_agent(config, monkeypatch):
    monkeypatch.setattr(acp_server, "load_config", lambda: (config, "fixture-config"))
    return acp_server.PipelineAgent()


def test_new_session_keeps_project_commands_and_passes_it_to_the_native_run(config, project, monkeypatch):
    captured = []
    monkeypatch.setattr(acp_server, "run_pipeline", lambda config, **kwargs: captured.append(config) or False)
    agent = new_agent(config, monkeypatch)
    other = HttpMcpServer(name="project_commands", url="http://127.0.0.1:1/mcp", headers=[], type="http")
    session = asyncio.run(agent.new_session(cwd="/tmp", mcp_servers=[stdio("other"), other, stdio("project_commands")]))

    assert agent._sessions[session.session_id].project_commands == SERVER
    asyncio.run(agent.ext_method("agents-pipeline/session/configure", {
        "sessionId": session.session_id, "mode": "existing_project", "projectPath": str(project)}))
    asyncio.run(agent.prompt(session_id=session.session_id, prompt=[acp.text_block("run")]))
    assert captured[0]["pipeline"]["_project_commands"] == SERVER
    assert "_project_commands" not in config["pipeline"]


@pytest.mark.parametrize("servers", [[stdio("work4me")], [stdio("project_commands", command="python3")]])
def test_new_session_refuses_work4me_and_a_relative_command(config, monkeypatch, servers):
    agent = new_agent(config, monkeypatch)
    with pytest.raises(acp.RequestError) as error:
        asyncio.run(agent.new_session(cwd="/tmp", mcp_servers=servers))
    assert "mcpServers" in error.value.data and PRIVATE_URL not in json.dumps(error.value.data)
    assert agent._sessions == {}


@pytest.fixture
def mcp_status(engine, monkeypatch):
    """The fake runtime reports project_commands with the status this fixture holds."""
    import pipeline.opencode.executor as executor

    status = {"value": "connected"}

    class Runtime(executor.OpenCodeRuntime):
        def request(self, method, path, payload=None):
            answer = super().request(method, path, payload)
            if path == "/mcp":
                answer = {**answer, "project_commands": {"status": status["value"]}}
            return answer

    monkeypatch.setattr(executor, "OpenCodeRuntime", Runtime)
    return status


def run_text(run):
    return "".join(path.read_text(errors="ignore") for path in run.rglob("*") if path.is_file())


def test_with_the_server_only_workers_may_run_commands_and_policy_hides_the_env(config, project, engine, mcp_status):
    config["pipeline"]["_project_commands"] = SERVER
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, _ = artifacts(config)

    runtime = engine.instances[0].config
    assert runtime["mcp"]["project_commands"] == {
        "type": "local", "command": [SERVER["command"], *SERVER["args"]],
        "environment": SERVER["env"], "enabled": True,
    }
    policy = json.loads((run / "execution" / "policy.json").read_text())
    assert policy["mcp"]["project_commands"]["environment"] == {"values": "private"}
    assert PRIVATE_URL not in run_text(run)
    for role, allowed in ((WORKER, True), (COORDINATOR, False), (REVIEWER, False)):
        permission = policy["agent"][role]["permission"]
        assert permission["*"] == "deny"
        assert all((permission.get(tool) == "allow") is allowed for tool in PROJECT_COMMAND_TOOLS)
    assert "Run project commands only through the project_commands tools" in policy["agent"][WORKER]["prompt"]
    assert "Do not execute project commands" in policy["agent"][REVIEWER]["prompt"]
    worker_prompts = [prompt["text"] for prompt in engine.prompts if prompt["agent"] == WORKER]
    assert worker_prompts and all("project_commands_run_project_command(command_request_id)" in text
                                  and '"pending": true' in text for text in worker_prompts)
    reviewer_prompts = [prompt["text"] for prompt in engine.prompts if prompt["agent"] == REVIEWER]
    assert reviewer_prompts and all("command results that workers report" in text for text in reviewer_prompts)
    coordinator_prompts = [prompt["text"] for prompt in engine.prompts if prompt["agent"] == COORDINATOR]
    assert coordinator_prompts and all(
        "Workers may run install, test, lint and build commands through the project_commands tools;\nyou may not."
        in text and "Runtime tests/builds" not in text for text in coordinator_prompts)


def test_without_the_server_config_and_prompts_stay_as_today(config, project, engine):
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project))
    run, _, _ = artifacts(config)

    assert set(engine.instances[0].config["mcp"]) == {"work4me"}
    assert "project_commands" not in (run / "execution" / "policy.json").read_text()
    policy = json.loads((run / "execution" / "policy.json").read_text())
    assert "Do not execute project commands, install dependencies, commit, or push." in policy["agent"][WORKER]["prompt"]
    for prompt in engine.prompts:
        assert "project_commands" not in prompt["text"]
    coordinator_prompts = [prompt["text"] for prompt in engine.prompts if prompt["agent"] == COORDINATOR]
    assert coordinator_prompts and all(
        "Runtime tests/builds, dependency installation, shell commands, commits and pushes are disabled." in text
        for text in coordinator_prompts)
    assert all(prompt["text"].endswith("Runtime tests remain pending; do not invent results.")
               for prompt in engine.prompts if prompt["agent"] == WORKER)


def test_run_fails_when_project_commands_is_not_connected(config, project, engine, mcp_status):
    mcp_status["value"] = "failed"
    config["pipeline"]["_project_commands"] = SERVER
    assert runner.run_pipeline(config, user_input=REQUEST, existing_project_path=str(project)) is False
    run, _, report = artifacts(config)

    journal = json.loads((run / "execution" / "journal.json").read_text())
    assert journal["failure_detail"] == "project_commands MCP bridge failed to connect"
    assert report["passed"] is False and report["terminal_reason"] == "native_runtime_failure"
    assert engine.prompts == [] and all(report["cleanup"].values())
    assert PRIVATE_URL not in run_text(run)
