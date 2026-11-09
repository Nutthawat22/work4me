# OpenCode runtime decision record

Tested 2026-11-06 against installed OpenCode **1.19.0** using its own OpenAPI
document (162 paths), a local scripted model gateway, disposable sources and a
disposable Git worktree. The optional configured-gateway fixture also passed:
a native worker edit, a separate structured review, and the coordinator model.
No active project was used as experimental source.

Evidence: [deterministic probe](evidence/opencode-phase0.json) and
[configured-model probe](evidence/opencode-phase0-live.json). The latter predates
the Git-cache mitigation experiment; the deterministic record covers that change.
Reproduce with `venv/bin/python tools/opencode_runtime_probe.py --out /tmp/probe.json`;
add `--live` to make bounded calls to the configured models.

## Decisions

- Use application-managed sessions. Native `task` calls produced **two concurrent
  writers**. The supervisor must serialize worker, validation and reviewer access;
  native task delegation stays disabled in the executor. OpenCode still owns each
  agent's native exploration, editing and model/tool loop.
- Pin the binary. Native edits, continuation, child discovery, structured output,
  asynchronous prompts, message discovery, SSE, abort and process deadlines worked.
  Denied questions/shell/nested delegation terminated without interactive input.
  StructuredOutput needs an explicit permission under deny-default policy.
- Refuse auto-loaded project configuration before startup. In this release the
  v2 config/plugin loader ignores the legacy pure/disable-project-config flags;
  an experimental sentinel plugin executed on the first model turn despite an
  empty legacy `/config` plugin list. Validate source and ancestor controls, use
  private HOME/XDG state and trusted config, and reject accessible source symlinks.
  Do not rename, overwrite or execute a project's OpenCode config.
- Disable Git only inside the child runtime with a private PATH shim. Merely
  opening a Git worktree otherwise writes common `.git/opencode` metadata.
  The real worktree fixture confirms native source edits still work and Git
  metadata stays unchanged. The host's Git environment is unaffected.
- Keep initial checks static-only. Native shell/web/interactive tools, project
  plugins, LSP, formatters, external MCP and nested delegation remain disabled.
  Tool permissions are capability controls, not an operating-system sandbox.

Relevant pinned source: `packages/core/src/config.ts`,
`packages/core/src/config/plugin/external.ts`, `packages/core/src/project.ts`,
and `packages/opencode/src/tool/task.ts` in the upstream `v1.19.0` tag.

Phase 0 is complete with the documented scheduling fallback. These results do
not establish full pipeline or host Code-stage acceptance.

The integrated asynchronous fixture also found a 1.19.0 schema bug: a
`format: json_schema` prompt succeeds synchronously, but subsequent message-list
discovery rejects its persisted `User.format` value (`Expected
OutputFormatJsonSchema`). Changing/omitting `retryCount` did not resolve it.
The executor therefore uses typed MCP report tools bound to the active native
session. It can discover ordinary messages, reconcile ambiguous prompt ids and
validate report schemas without a free-text JSON parser or blind prompt retry.
