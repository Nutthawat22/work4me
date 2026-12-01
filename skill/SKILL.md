---
name: agents-pipeline
description: This skill guides agents integrating with or driving this repository's ACP code-generation pipeline.
---

# Agents Pipeline ACP Client

The configured `pipeline.executor` selects `legacy` (default) or the experimental
`opencode_agent` path. Native OpenCode supports fresh existing-project assignments
and handles worker/reviewer repair exchanges autonomously. Its edits happen in
place; cancellation stops its owned runtime and preserves partial edits. Legacy
publication/cancellation rules below apply to `legacy`. See [native executor
setup and limits](../docs/opencode-agent.md). The ACP handshake, outcome scope and
host-owned artifacts remain the same for both executors.

- From the repository root, start the server with its virtualenv Python and `src/pipeline/acp_server.py`. Keep stdin/stdout reserved for ACP JSON-RPC; the process communicates over stdio.
- Follow the ACP handshake: `initialize`, then create a fresh `new_session` for each run, then send exactly one `prompt` containing free text. Non-text prompt blocks are ignored; inline any file contents as text.
- For existing-project edits, call `conn.ext_method("agents-pipeline/session/configure", {"sessionId": session_id, "mode": "existing_project", "projectPath": "/absolute/server/path/to/project"})` after `new_session` and before `prompt`. The path must exist on the server. Each complete, validated feature is published as a group using per-file replacements and best-effort rollback; feature-wide publication is not atomic, later task/run failures do not undo earlier successful features, and rollback failures may leave partial edits. Inspect `changes.json`.
- Check the advertised `agents-pipeline/run/status` extension during and after the prompt; in the Python SDK, call `conn.ext_method("agents-pipeline/run/status", {"sessionId": session_id})` (omit the leading underscore; raw JSON-RPC uses the advertised method). Schema 2 reports `outcome: "passed"` only when the implementation assignment completed, with `outcome_scope: "implementation"`. This is compatible with AI-SDLC's external Code bridge. `pipeline_outcome: "validation_passed_external_testing_pending"` and `external_testing_status: "pending"` separately record static success and unexecuted runtime tests. `end_turn` alone is not a successful assignment. Handle cancellation separately because cancellation does not stop active work or undo writes.
- Read generated output from the server filesystem, not the ACP response. Status exposes the absolute `run_dir` and finalized `implementation_result_path`; run artifacts otherwise default to the server repository's `runs/<run-id>/`, subject to `pipeline.runs_dir`. In existing-project mode, edits are in the configured project directory.
- Configure the server with `~/.config/Agents/config.json` (takes precedence) or the repository-root `config.json` when the home config is absent. Set the LiteLLM proxy URL/key and model names; every model role must use `provider: "acp"`. Install `opencode` with ACP support on `PATH`: internal calls use a temporary HOME/config, not normal OpenCode settings or credentials.
- Static validation does not import or execute generated code, install application dependencies, or run generated-project tests/builds. TypeScript/JavaScript/JSX syntax/type and unused-symbol coverage is limited and reported in the handoff. Pending file sources are kept under the run's `staging/` directory and are excluded from generated-project and external-testing inventory. In existing-project mode, published feature edits happen in place and may remain after later failure. Review `changes.json` and do not test directly in the original project directory.
- Review and validate generated changes yourself. This pipeline writes files locally; it does not create or submit pull requests automatically.

## AI-SDLC external implementer

<!-- ai-sdlc:work4me-managed-acp -->

Register only this `skill/` directory with the host's external-implementer
route using `bind: folder`. The server checkout and its runtime directories
stay outside the skill package and its file-count limit.

AI-SDLC recognizes the managed ACP marker above. Its worker owns the provider
process, checks the server and runtime configuration, and retains the ACP
state between Code attempts. The worker reads the implementation result and
converts it into the Code artifacts. The launch details below also apply to
standalone ACP clients.

Resolve `AGENTS_ROOT` as the parent of the absolute registered skill directory
supplied by the host (the directory containing this `SKILL.md`). Do not resolve
it against the terminal's current working directory or the target project's
Code worktree. Launch the server with:

```text
Working directory: AGENTS_ROOT
Executable: AGENTS_ROOT/venv/bin/python
Argument: AGENTS_ROOT/src/pipeline/acp_server.py
```

These are paths resolved by the caller, not literal strings to pass to the
server. Confirm that the executable and script exist before launching; if
either is missing, report the resolved path instead of guessing another root.
Resolve documentation links relative to this skill directory as well.

Edits inside the registered skill directory require the host's provider
activation to be refreshed. Server source outside it is not fingerprinted;
source edits alone do not invalidate that activation.

Configure method: `agents-pipeline/session/configure`.
Status method: `agents-pipeline/run/status`.
The host ACP client adds the leading underscore on the wire. Configure
`mode: "existing_project"` and `projectPath` equal to the host's Code worktree,
then submit the approved request once. Work4Me edits that worktree in place,
keeps run artifacts outside it, and does not commit or push.

After the host client reports `done`, use `provider_status.outcome == "passed"`
for Code-assignment completion. Read `implementation_result_path` for the
provider's task/coverage record. Its `tasks` have stable `T-001` ids in plan order,
the original `work_item_id`, explicit `done`/`in_progress`/`todo` status, and
published file paths. Copy only its declared `ac_coverage`; it includes exact
`AC-<number>` references attached to completed tasks. Do not infer new AC claims.
`lint` is `not_run` and `unit_tests` is null because this implementation pipeline
does not execute generated code.

The AI-SDLC worker writes `tasks.md`, `code_manifest.json`, and the index in its
Code output folder. Use `delivery_mode: "working_tree"`
and empty commit/PR values. For runtime evidence, require the separate isolated
testing result. The retired greenfield Work4Me importer assumes older paths,
console pass markers, and internal blocking tests; it is not the current bridge.

For the complete protocol, configuration, status schema, cancellation behavior, and artifact layout, see [the ACP integration guide](../docs/acp-integration.md). For task categories, file ownership, retries, and run-plan details, see [task planning and execution](../docs/task-workflow.md).
