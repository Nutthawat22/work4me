# OpenCode static executor milestone

Verified 2026-11-06 on `feature/opencode_agent`, based on v4 `9893440`.
This records the first usable, opt-in existing-project executor. Production
cutover and the later migration gates have not been accepted.

## Delivered behavior

- `pipeline.executor: legacy | opencode_agent`, defaulting to legacy, with
  bounded native settings and explicit rejection of unsupported entry modes.
- Managed headless OpenCode 1.19.0, private generated configuration/state,
  native source tools, a coordinator and separate worker/reviewer sessions.
- Trusted typed task/report tools, one implementation writer, stable task ids,
  actual edit evidence, static validation and automatic repair/review exchanges.
- Current source and task-ledger digests bind completion evidence. Premature
  reports, missing/malformed reports, stale receipts, invented AC references,
  denied write/command calls, protected edits and exhausted budgets cannot pass.
  Denied read/search calls are recorded and may recover within existing budgets;
  external-directory exploration is allowed, with edits limited to the workspace.
- Owned-process cancellation, a parent-lifetime guard, durable prompt ids,
  discovery of accepted ambiguous operations and refusal to replay unknown ones.
- Shared ACP/result/handoff/index finalization. Host schema 2 and result schema 1
  remain compatible; runtime testing stays pending and test counts remain null.

Native `execution/plan.json` and `report.json` are distinct from legacy WorkItem
plans. Legacy internals remain intact behind the same public runner and delivery
exporter. Native resume does not import legacy state, and legacy resume refuses
native ledgers.

## Verification

Provider suite:

```text
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 venv/bin/python -m pytest -q tests
323 passed, 4 skipped
```

The four skipped tests require opt-in Docker execution. Focused native checks
also passed after the final delivery/counter changes: 25 executor tests and 20
transport/policy/lifetime tests. They cover static and review repairs, task
identity, concurrent writer requests, cancellation/deadlines, unknown prompt
acceptance, failed indexing, stale review plans, unsupported capabilities,
permissions, private credentials and stdio reports during active delegation.
The parent-death test includes a descendant that ignores SIGTERM.

Real-binary evidence:

- [Runtime capability record](evidence/opencode-phase0.json): native tool/API
  operations, permission controls, cancellation, deadlines, the native writer
  concurrency gap and a Git-worktree metadata check.
- [Deterministic host fixture](evidence/opencode-agent-host.json): native worker
  introduces a cross-file TypeScript mismatch, static checks fail, the same task
  is repaired, static checks pass and an independent reviewer accepts. The
  actual host ACP client polls one assignment; its Code-manifest model accepts
  the delivery evidence. Git metadata and the original checkout stay unchanged.
- [Configured-model host fixture](evidence/opencode-agent-host-live.json): the
  configured coordinator and specialist models complete the whole Code fixture
  through the actual host client, including independent review and delivery.
  This model-backed run predates the lifetime guard; the final deterministic
  fixture and dedicated tests verify that process-launch change.

These are disposable fixture runs. Their source fingerprints describe the
tested provider inputs, not a host activation signature. No provider activation,
actual host stage acceptance, source commit or push was performed. Host source
and approval behavior were not changed.

## Remaining gates

- Phase 3: optional, authorized isolated candidate runtime checks and repair.
- Phase 4: durable native resume/restart recovery, interruption reconciliation
  beyond an accepted live prompt, and broader lifecycle/load acceptance.
- Phase 5: activate the changed provider through the host's existing process and
  accept a real Code assignment with approved Requirement/Design inputs. Fixture
  compatibility does not substitute for this gate.
- Phase 6: standalone/handoff mode coverage, comparisons, default cutover and
  retirement of the old per-file harness.

The initial snapshot/config restrictions and the static checker's bounded
cancellation delay are documented in the [executor guide](opencode-agent.md).
The default remains legacy. Source/skill changes need a fresh `bind: git`
activation before real host use. Current feature changes remain uncommitted.
