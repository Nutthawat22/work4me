#!/usr/bin/env python3
"""Exercise the opt-in executor through real OpenCode and a scripted gateway.

No model credentials/calls are needed. A disposable cross-file TypeScript
defect is introduced by a native worker, detected, repaired, reviewed and
exported through the public pipeline entry point.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opencode_runtime_probe import ScriptedGateway, ScriptedGatewayHTTPError, _text
from pipeline.runner import load_config, run_pipeline


class RepairGateway(ScriptedGateway):
    def answer(self, payload):
        messages = payload["messages"]
        latest = next((i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"), 0)
        prompt = _text(messages[latest])
        role_text = " ".join(_text(message) for message in messages if message["role"] == "system")
        match = re.search(r"WORK4ME_ROLE=(\w+)", role_text)
        role = match.group(1) if match else "metadata"
        stage = sum(bool(message.get("tool_calls")) for message in messages[latest + 1:])
        with self.lock:
            self.calls.append({"role": role, "stage": stage, "model": payload["model"],
                               "tools": [tool["function"]["name"] for tool in payload.get("tools", [])]})

        def tool(name, **arguments):
            return {"id": f"call_{len(self.calls)}_{stage}_{name}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}

        service = str(self.workspace / "service.ts")
        model = str(self.workspace / "models.ts")
        if role == "coordinator":
            plan = [
                tool("work4me_register_task", key="quote-total", title="Implement quote total", description="Return the requested numeric total.",
                     acceptance_criteria=["The quote total is numeric and equals two."], requirement_refs=["AC-001"], depends_on=[]),
                tool("work4me_delegate", task_id="T-001", brief="INITIAL_IMPLEMENTATION"),
                tool("work4me_validate"),
                tool("work4me_delegate", task_id="T-001", brief="REPAIR_STATIC_FINDINGS: use the numeric Quote.total interface."),
                tool("work4me_validate"), tool("work4me_review"), tool("work4me_status"),
                tool("work4me_coordinator_report", status="completed", summary="Candidate repaired, checked and reviewed.", needs_input=[]),
            ]
        elif role == "worker":
            repair = "REPAIR_STATIC_FINDINGS" in prompt
            plan = [tool("read", filePath=model), tool("read", filePath=service),
                    tool("edit", filePath=service, oldString='total: "2"' if repair else "total: 1",
                         newString="total: 2" if repair else 'total: "2"'),
                    tool("work4me_worker_report", status="completed", summary="Updated service.ts.", limitations=["Runtime tests not run."], needs_input=[])]
        elif role == "reviewer":
            valid = "total: 2" in (self.workspace / "service.ts").read_text()
            plan = [tool("read", filePath=model), tool("read", filePath=service),
                    tool("work4me_review_report", accepted=valid, summary="Inspected numeric Quote and service implementation.", findings=[], limitations=["Static review only."])]
        else:
            plan = []
        if stage < len(plan):
            return {"role": "assistant", "content": None, "tool_calls": [plan[stage]]}
        return {"role": "assistant", "content": "Probe turn finished."}



class PrefillRecoveryGateway(RepairGateway):
    """Reach the native step limit after an edit, then inspect its continuation."""

    def __init__(self, workspace):
        super().__init__(workspace)
        self.prefill_rejections = 0
        self.continuation_observed = False
        self.edits_preserved = False

    def answer(self, payload):
        messages = payload["messages"]
        if messages[-1]["role"] == "assistant":
            self.prefill_rejections += 1
            raise ScriptedGatewayHTTPError(
                400, "This model does not support assistant message prefill. "
                     "The conversation must end with a user message.",
            )
        latest = next((i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"), 0)
        prompt = _text(messages[latest])
        role_text = " ".join(_text(message) for message in messages if message["role"] == "system")
        if "WORK4ME_ROLE=worker" not in role_text or "REPAIR_STATIC_FINDINGS" in prompt:
            return super().answer(payload)
        stage = sum(bool(message.get("tool_calls")) for message in messages[latest + 1:])
        self.calls.append({"role": "worker", "stage": stage, "model": payload["model"],
                           "tools": [tool["function"]["name"] for tool in payload.get("tools", [])]})
        service = str(self.workspace / "service.ts")
        if "FRESH SESSION CONTINUATION:" in prompt:
            self.continuation_observed = True
            self.edits_preserved = 'total: "2"' in (self.workspace / "service.ts").read_text()
            plan = [("read", {"filePath": service}),
                    ("work4me_worker_report", {"status": "completed", "summary": "Continued existing edits.",
                                              "limitations": ["Runtime tests not run."], "needs_input": []})]
        else:
            # With max_steps=12, OpenCode rejects the request immediately after
            # step 11's source edit. A fresh session gets a new step counter.
            plan = [("read", {"filePath": service})] * 10 + [
                ("edit", {"filePath": service, "oldString": "total: 1", "newString": 'total: "2"'})]
        if stage >= len(plan):
            return {"role": "assistant", "content": "Probe turn finished."}
        name, arguments = plan[stage]
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": f"prefill_{len(self.calls)}_{stage}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }]}

def host_exchange(host_root, config, project, base, request):
    """Use the host's actual ACP transport; do not change/activate its providers."""
    sys.path.insert(0, str(host_root / "src"))
    from ai_sdlc.infrastructure.agents.runners.acp.client import AcpCommand, AcpStdioClient
    from ai_sdlc.domain.artifacts import CodeManifestArtifact

    fixture_home = base / "client-home"
    config_path = fixture_home / ".config" / "Agents" / "config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps(config))
    config_path.chmod(0o600)
    repository = Path(__file__).resolve().parents[1]
    statuses = []
    result = asyncio.run(AcpStdioClient().run(
        AcpCommand("/usr/bin/env", [f"HOME={fixture_home}", sys.executable,
                                   str(repository / "src/pipeline/acp_server.py")], project),
        request, timeout_s=config["pipeline"]["opencode"]["wall_timeout_s"] + 30,
        max_prompt_bytes=200000, max_stream_bytes=65536,
        configure=("agents-pipeline/session/configure", {"mode": "existing_project", "projectPath": str(project)}),
        status_method="agents-pipeline/run/status", status_interval_s=0.2, on_status=statuses.append,
    ))
    status = result.provider_status
    assert status is not None and status["schema_version"] == 2
    assert status["outcome_scope"] == "implementation"
    assert status["external_testing_status"] == "pending"
    assert status["pipeline_outcome"] == "validation_passed_external_testing_pending", status
    delivered = json.loads(Path(status["implementation_result_path"]).read_text())
    CodeManifestArtifact.model_validate({
        "branch": "fixture-code", "delivery_mode": delivered["delivery_mode"], "commit_sha": "", "pr_url": "",
        "tasks": delivered["tasks"], "ac_coverage": delivered["ac_coverage"],
        "lint": delivered["lint"], "unit_tests": delivered["unit_tests"], "confidence": 0.5,
        "risk_flags": ["external_implementer"],
    })
    assert len({item["run_id"] for item in statuses if item.get("run_id")}) == 1
    assert not (project / "tasks.md").exists() and not (project / "code_manifest.json").exists()
    fingerprint_files = [repository / "SKILL.md", *sorted((repository / "src" / "pipeline").rglob("*.py"))]
    fingerprint = hashlib.sha256()
    for path in fingerprint_files:
        fingerprint.update(path.relative_to(repository).as_posix().encode())
        fingerprint.update(path.read_bytes())
    return status["outcome"] == "passed", {
        "actual_host_acp_client": True, "host_code_manifest_schema": True,
        "status_polls": len(statuses), "one_provider_assignment": True,
        "captured_bytes": result.captured_bytes, "stream_truncated": result.stream_truncated,
        "provider_source_fingerprint": fingerprint.hexdigest(),
        "provider_activation": "not_activated_fixture_only",
        "host_client_sha256": hashlib.sha256((host_root / "src/ai_sdlc/infrastructure/agents/runners/acp/client.py").read_bytes()).hexdigest(),
    }


def run_probe(out, host_root=None, live=False, prefill_recovery=False):
    if live and prefill_recovery:
        raise ValueError("The prefill recovery probe uses only a local scripted gateway")
    with tempfile.TemporaryDirectory(prefix="work4me-agent-probe-") as temporary:
        base = Path(temporary)
        project = base / "project"
        project.mkdir()
        (project / "models.ts").write_text("export interface Quote { total: number }\n")
        (project / "service.ts").write_text('import { Quote } from "./models";\nexport const quote: Quote = { total: 1 };\n')
        git_before = None
        if host_root is not None:
            repository = base / "fixture-origin"
            project.rename(repository)

            def git(*args):
                return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Work4Me Fixture",
                                       "-c", "user.email=fixture@example.invalid", *args], cwd=repository,
                                      capture_output=True, text=True, check=True, timeout=10)

            git("init", "--quiet")
            git("add", "models.ts", "service.ts")
            git("commit", "--quiet", "-m", "test: seed disposable Code fixture")
            git("worktree", "add", "--quiet", "-b", "fixture-code", str(project), "HEAD")

            def git_metadata():
                return {path.relative_to(repository).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in (repository / ".git").rglob("*") if path.is_file()}

            git_before = git_metadata()
        updates = []
        gateway_type = PrefillRecoveryGateway if prefill_recovery else RepairGateway
        with (nullcontext(None) if live else gateway_type(project)) as gateway:
            config = {"litellm_url": gateway.url if gateway else "http://unused.invalid/v1", "litellm_key": "probe-only",
                      "models": {"design": {"model": "coordinator-probe", "provider": "acp"},
                                 "specialist": {"model": "worker-probe", "provider": "acp"}},
                      "pipeline": {"executor": "opencode_agent", "max_retries": 1,
                                   "opencode": {"wall_timeout_s": 120, "max_steps": 12 if prefill_recovery else 40},
                                   "runs_dir": str(base / "runs"), "output_dir": "product", "tests_dir": "tests"},
                      "languages": {"typescript": {"file_extension": [".ts"], "test_framework_name": "vitest"}}}
            if live:
                loaded, _ = load_config()
                config = copy.deepcopy(loaded)
                config["pipeline"].update({"executor": "opencode_agent", "runs_dir": str(base / "runs"),
                    "opencode": {"wall_timeout_s": 180, "max_steps": 24, "max_tasks": 3,
                                 "max_sessions": 6, "max_worker_attempts": 2, "max_operations": 24,
                                 "max_coordinator_turns": 2}})
            request = "AC-001: Set quote.total to numeric 2. Preserve the Quote.total number interface in models.ts."
            host_evidence = None
            if host_root is None:
                passed = run_pipeline(config, user_input=request, existing_project_path=str(project), progress=updates.append)
            else:
                passed, host_evidence = host_exchange(host_root, config, project, base, request)
        run = next(path for path in (base / "runs").iterdir() if path.is_dir())
        report = json.loads((run / "execution" / "report.json").read_text())
        journal = json.loads((run / "execution" / "journal.json").read_text())
        checks = journal["validations"]
        messages_path = run / "execution" / "native-messages.json"
        messages = json.loads(messages_path.read_text()) if messages_path.exists() else []
        result = {"schema_version": 1, "mode": "configured_models" if live else "deterministic_real_opencode", "passed": passed,
                  "terminal_reason": report["terminal_reason"], "checks": {
                      "passing_static_receipt": bool(checks) and checks[-1]["passed"] is True,
                      "independent_review": bool(report["review"]) and report["review"]["accepted"] is True,
                      "native_source_edit": "total: 2" in (project / "service.ts").read_text(),
                      "implementation_result": (run / "implementation-result.json").is_file(),
                      "cleanup": all(report["cleanup"].values()),
                  }, "native_sessions": len(report["sessions"]), "native_turns": len(messages)}
        if not live:
            result["checks"].update({
                "failed_static_receipt": bool(checks) and checks[0]["passed"] is False,
                "repaired_static_receipt": len(checks) >= 2 and checks[-1]["passed"] is True,
                "same_task_repair": len(report["tasks"]) == 1 and len(report["tasks"][0]["attempts"]) == 2,
                "worker_cannot_delegate": all("work4me_delegate" not in call["tools"] for call in gateway.calls if call["role"] == "worker"),
                "reviewer_cannot_edit": all("edit" not in call["tools"] and "write" not in call["tools"] for call in gateway.calls if call["role"] == "reviewer"),
            })
        else:
            result["checks"]["configured_model_routing"] = all(
                message["model_id"] == config["models"]["design" if message["agent"] == "work4me-coordinator" else "specialist"]["model"]
                for message in messages)
        if prefill_recovery:
            rollovers = [session for session in journal["sessions"] if session.get("continued_from")]
            result["checks"].update({
                "prefill_rejected_at_native_limit": gateway.prefill_rejections == 1,
                "fresh_session_continuation": gateway.continuation_observed and len(rollovers) == 1,
                "partial_edits_preserved": gateway.edits_preserved,
                "same_worker_attempt": len(report["tasks"][0]["attempts"][0].get("session_ids", [])) == 2,
                "original_error_retained": any(op.get("error", {}).get("status_code") == 400
                                               and op.get("recovery_session_id") for op in journal["operations"]),
            })
        if host_evidence is not None:
            result["host"] = host_evidence
            result["checks"]["git_metadata_unchanged"] = git_metadata() == git_before
            result["checks"]["original_checkout_unchanged"] = "total: 1" in (repository / "service.ts").read_text()
        if not passed or not all(result["checks"].values()):
            result["debug"] = {"journal": journal, "last_calls": gateway.calls[-12:] if gateway else None}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({key: value for key, value in result.items() if key != "debug"}, indent=2))
        return passed and all(result["checks"].values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--host-root", type=Path, help="Verify using the sibling host's actual ACP client and Code schema")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Use configured gateway/models with a 180-second assignment budget")
    mode.add_argument("--prefill-recovery", action="store_true", help="Exercise step-limit rollover with a rejecting local gateway")
    args = parser.parse_args()
    raise SystemExit(0 if run_probe(args.out, args.host_root, args.live, args.prefill_recovery) else 1)
