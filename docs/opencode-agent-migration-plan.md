# OpenCode agent pipeline migration plan

Status: approved implementation in progress. Branch: `feature/opencode_agent`.
Baseline: `9893440` on `feature/v4`. Date: 2026-11-05.

This plan develops the [runtime assessment](opencode-runtime-assessment.md)
into implementation phases. Phase completion requires the stated evidence;
acceptance is recorded below and in linked experiment evidence.

## Implementation status (2026-11-06)

- Phase 0 complete: [runtime decisions and evidence](opencode-agent-phase0.md).
  Native delegation does not enforce one writer; use application-managed sessions.
- Phases 1/2: the opt-in static executor and autonomous repair milestone are
  implemented. [Milestone evidence](opencode-agent-milestone.md) records the
  deterministic repair, configured-model run and actual host ACP-client fixture.
  Both executors use the shared schema-1 delivery exporter; the legacy internal
  plan/report representation remains intact during migration.
- Phase 4 foundations include cancellation, bounded work, durable operation ids
  and stale-evidence rejection. Native resume and restart recovery remain pending.
- Phases 3–6 remain gated. Runtime checks, durable native resume, real host
  activation/Code acceptance and default cutover are not accepted yet.

## Objective and boundary

Replace the custom source-generation loop with an OpenCode coordinator that
inspects the project, delegates cohesive work, reviews changes, and directs
repairs using actual validation evidence. Routine coordinator/worker exchanges
proceed automatically within a bounded Code assignment.

`web-sdlc-proposal` continues to invoke Work4Me through ACP. It owns the SDLC
stages, approved Requirement/Design inputs, human checkpoints, Code worktree,
Code artifacts/index, and final stage acceptance. Work4Me owns its internal
agent sessions, permitted implementation work, and honest delivery evidence.

The first usable path targets the host's `existing_project` mode. It edits the
supplied Code worktree and leaves changes uncommitted. Existing standalone,
ingestion, and resume paths remain available through the explicitly selected
legacy executor while their replacements are built.

## Runtime decisions

- Keep Python and the external ACP facade. Use a managed `opencode serve`
  process and a small Python HTTP/event client internally.
- Start from installed OpenCode `1.19.0`; record the tested binary version and
  API capabilities. A different version must pass the runtime contract tests.
- Run one OpenCode runtime per active assignment, with a coordinator and
  separate worker/reviewer sessions. Start with foreground delegation and one
  active implementation writer. Nested/background delegation is deferred.
- Let OpenCode own model/tool turns, repository exploration, edits, and context
  compaction. Keep application code focused on policy, lifecycle, artifacts,
  budgets, verification, and final outcome.
- Start with static-only verification. Workers have native read/search/edit
  tools; project shell execution is disabled. Enable isolated runtime checks
  only through a separately validated execution policy and tool.
- Keep the legacy executor selectable during migration. Never silently switch
  executors after a failed or partly completed agent run.

Phase 0 selected application-managed sessions because native task concurrency
could not enforce a single writer. Typed task/report MCP tools preserve the
native agent loop without relying on human relay or per-file generation.

## Contracts to preserve

The compatibility baseline is [ACP integration](acp-integration.md) and the
provider instructions in [SKILL.md](../SKILL.md).

1. The entry point remains `venv/bin/python src/pipeline/acp_server.py`, with
   `initialize → new_session → configure → prompt → status`. One external ACP
   session represents one assignment. Host polling must never create another
   run or repeat a submitted implementation prompt.
2. Keep `agents-pipeline/session/configure`, `mode: existing_project`, and the
   exact host-provided `projectPath`. Keep `agents-pipeline/run/status`.
3. ACP schema 2 uses `outcome: passed` and `outcome_scope: implementation` only
   after required work, verification, artifacts, and cleanup finish. Preserve
   `pipeline_outcome`, `validation_status`, and `external_testing_status` as
   separate facts. A finished OpenCode turn is not the completion predicate.
4. Keep `run_dir`, `implementation_result_path`, and result schema 1. The host
   consumes provider task/AC evidence and writes its own `tasks.md`,
   `code_manifest.json`, and index. Work4Me does not write those host artifacts.
5. Keep runtime tests pending and test counts null when no checks ran. Report
   unsupported analysis, missing tools, unknown usage/pricing, and partial
   changes explicitly. Optional developer checks do not imply formal host
   Test-stage acceptance.
6. Preserve bounded progress and stable task-counter meanings. Keep raw native
   tool output in bounded run logs; send concise ACP updates within the host's
   65,536-byte stream cap. Identify tasks, child sessions, and native turns in
   separate fields so their counts do not become interchangeable.
7. Respect protected paths, supplied project boundaries, and working-tree
   delivery. Preserve failed/cancelled partial edits as evidence. Changes to
   host policy or approval behavior require a separate host-side task.

Additional status fields can describe the executor, native sessions, and failure
details. Any incompatible public schema change needs an explicit migration;
the new runtime must not reinterpret an existing field silently.

## Execution design

The implementation has five parts:

| Part | Owns |
| --- | --- |
| ACP facade | Host handshake, configuration, bounded progress, terminal response |
| Run supervisor | Workspace authority, task ledger, deadlines, cleanup, evidence, final outcome |
| OpenCode adapter | Runtime startup, sessions, prompts, events, usage observations, abort |
| Coordinator and specialists | Investigation, revisable task plan, native tool use, review, repair |
| Verification services | Static findings and explicitly permitted isolated check receipts |

The coordinator receives the approved request and source location, then assigns
tasks with acceptance criteria and genuine AC references. Task boundaries are
cohesive capabilities; a complete file list is not required before a worker
can explore and implement. Worker and reviewer briefs name the task, relevant
contracts, allowed scope, and required evidence. Reviewer sessions inspect the
actual candidate after the writer has stopped.

The supervisor allocates stable `T-001` task ids. Replanning may add or revise
tasks but cannot renumber existing ids or erase their attempt history. Preserve
original requirement ids and explicit task-to-AC claims. Distinguish a model's
claim of completion from the supervisor's verified task status.

Use a small trusted tool surface for task registration/reporting, static
validation, and optional isolated checks. Tool arguments/results have schemas;
the supervisor validates references to registered tasks and evidence. Ordinary
source access and edits use OpenCode's built-in tools. Source code is read from
the workspace, without per-file response delimiters or source JSON maps.

### Internal interfaces and artifacts

Introduce an executor boundary whose request includes run identity, prompt,
project root, trusted policy, models, limits, and cancellation. Both executors
return a normalized report: task states, actual changed files, AC claims,
validation/check receipts, limitations, session provenance, and terminal reason.

The new executor writes its own versioned task ledger, for example
`execution/plan.json`. It must not masquerade as the existing version-2 WorkItem
plan, which requires fixed file ownership. Refactor `implementation_result.py`
to export the normalized report for either executor while preserving the
host-facing result schema and its stable task ids.

Record the selected executor, runtime version, effective policy/config digest,
root/child session ids, task attempts, usage completeness, and source snapshots
under the run directory. Put requirements/context, bounded events, reviewer
findings, and check receipts there. Exclude these records from product/test
inventories and the host Code worktree.

## Phases and acceptance gates

Phases 0, 1, and 2 establish the first usable path. Phase 4 can proceed with
Phase 3 deferred for a static-only deployment. Host acceptance in Phase 5
requires Phases 2 and 4, plus Phase 3 whenever runtime checks are enabled.
Phase 6 follows the applicable host and mode acceptance gates.

### Phase 0 — Prove runtime capabilities and settle policy

Deliver an isolated capability experiment, pinned API observations, and a short
decision record before wiring the new executor into production entry points.

Verify:

- Headless startup, health/version, configured gateway/model routing, a native
  edit, primary-to-worker delegation, a separate review session, and continuation.
- The actual API for asynchronous prompts, events, message/session discovery,
  structured reports, and abort. Use the pinned runtime's OpenAPI specification;
  documentation for another SDK/API generation is not sufficient evidence.
- A coordinator cannot widen worker permissions. Native task concurrency is
  bounded to one writer by a proven mechanism, rather than prompt wording alone.
- Project/global config discovery, plugins, MCP servers, formatters, LSP, and
  startup hooks cannot execute unapproved project code. Isolating HOME alone
  does not establish this once the runtime opens a real repository.
- Unavailable permission/question requests terminate predictably without waiting
  for a terminal UI. A child cannot create an unbounded delegation tree.
- Cancellation and a basic wall deadline terminate the experiment's owned work.

**Gate:** record tested capabilities and gaps. Prefer native foreground `task`
delegation. If a trusted hook is needed for the writer limit, document and test
it. If native delegation cannot meet the controls, use application-managed
OpenCode sessions for the minimum necessary scheduling. Either route retains
OpenCode's agent/tool loop; it must not rebuild source-generation mechanics.

No capability experiment should use a user's active source tree. Model-backed
experiments use disposable fixtures and explicit resource limits.

### Phase 1 — Add the executor boundary and runtime adapter

Suggested scope: `runner.py`, `config_validation.py`, `config.example.json`,
new executor/runtime modules, and the necessary test allowlist in `.gitignore`.

- Add an explicit `pipeline.executor` selector, initially defaulting to legacy.
  Validate the OpenCode version/capabilities, required limits, models, and policy
  before starting an agent. Keep existing configs valid on the legacy path.
- Wrap existing execution behind the normalized report interface. Keep shared
  run finalization independent of the executor.
- Add managed HTTP startup/session/event/abort/cleanup operations. Keep provider
  credentials in trusted runtime configuration and out of prompts and logs.
- Make operation identity durable. An HTTP timeout must not cause a blind
  second prompt while the first may still be running or may have written files.
- Retain the existing external serialization initially. Reject unsupported modes
  before file writes; never infer a fallback from an executor error.

**Gate:** all existing provider tests pass; selecting legacy preserves its
behavior. Fake-server tests cover startup failure, disconnects, duplicate events,
unknown API capabilities, timeout/cancellation, and cleanup. A real headless
transport fixture proves the adapter with bounded deterministic inputs.

### Phase 2 — Complete one autonomous static repair path

Suggested scope: coordinator/worker/reviewer definitions, task ledger, native
executor, static-validation tool adapter, and normalized delivery export.

- Support the host's existing-project assignment with native read/edit/search
  tools and one writer. Disable unapproved commands and interactive plan flows.
- Persist task registrations, explicit AC claims, attempts, session ids, and
  candidate file changes. Keep worker and independent reviewer contexts separate.
- Adapt the static validator to bounded workspace snapshots without requiring
  preplanned ownership of every file. Reuse trusted TypeScript/contract checks.
- Return static/review findings to the relevant worker automatically. A repair
  modifies the existing candidate and is verified again within the run limits.
- Build host evidence from the ledger, actual files, and receipts. Completion
  claims cannot fabricate files, coverage, test counts, or check outcomes.

**Gate:** a seeded cross-file interface defect is detected and repaired without
human relay. Evidence identifies the worker, reviewer, source changes, failed
check, repair, and final successful static check. A premature success report,
malformed task result, exhausted repair budget, or forbidden write cannot pass.
The real host ACP client and Code-manifest schema accept the resulting evidence.

This is the first usable milestone. Runtime testing can still be pending, in
accordance with the host's Code contract.

### Phase 3 — Add permitted isolated checks and consume their results

Suggested scope: a new candidate-check contract, `testing_agent` backend reuse,
and the trusted verification tool. This phase is optional for the initial
static-only deployment, but required before enabling automatic runtime repair.

- Negotiate or configure a trusted execution policy. Source text and model tool
  arguments cannot grant themselves shell, network, install, or Docker access.
- Reuse Docker execution/snapshot/cleanup code behind a candidate-check API.
  The existing external tester accepts only finalized passing handoffs; preserve
  that public contract and add an explicit internal candidate path.
- Execute allowlisted checks on isolated, immutable source snapshots. Record
  actual commands, runtime/tool versions, source digest, exit/timeout status,
  bounded logs, test counts when available, and cleanup evidence.
- Associate each receipt and review with the exact candidate digest. Any source
  change makes older passing evidence ineligible for final completion.
- Store candidate-check state and receipts separately from the existing public
  external-testing handoff. A candidate self-check must not silently change the
  meaning of `external_testing_status` or claim formal host test acceptance.
- Return failures to workers and rerun required checks after repair. If checks
  were required, unavailable Docker, setup/lock failure, or missing tests cannot
  be silently converted to a passed run.
- Handle npm lock preparation only under an explicit isolated preparation policy;
  preserve selected managers and report unsupported ones.

**Gate:** a failing authorized test causes repair and a verified rerun. Tests
also cover stale receipts, denied commands, setup failure, timeout, cancellation,
no tests, incomplete cleanup, and a rejected package-manager/runtime combination.
The host's formal stage/test state is never changed by a provider self-check.

### Phase 4 — Harden lifecycle, limits, and explicit resume

Suggested scope: run journal, supervisor, runtime adapter, `resume.py` dispatch,
ACP cancellation, and result finalization.

- Count deadlines across startup, coordinator/children, continuations, checks,
  and teardown. Bound task/session creation and repair rounds. Aggregate observed
  usage across sessions; record unavailable cost/pricing as null. A configured
  hard cost/usage gate cannot rely on missing receipts.
- Cancel the tracked session tree, owned runtime processes, and check jobs.
  Wait for cleanup before returning a terminal outcome. On forced termination,
  preserve partial edits and record incomplete operations without reporting pass.
- Record checkpoints with executor/runtime/config identities and current source
  digests. Reconcile native session/message state before replaying an ambiguous
  operation; retrying transport must not duplicate implementation work.
- Keep legacy selective resume on the legacy executor. Native resume requires
  compatible native provenance and verified sources, and creates an explicit
  child run. Refuse cross-executor stage imports or stale source snapshots.
- Distinguish an internal OpenCode restart from loss of the outer ACP server.
  An outer-server/client loss remains `error`/`lost` to the host; it must not
  silently start another provider task under the old assignment.
- Preserve current terminal wire states. Missing essential requirements can
  produce a failed assignment with structured `needs_input` details/questions
  for host escalation. Host question/approval continuation needs a separately
  agreed contract; the current bridge treats non-passed outcomes as failures.

**Gate:** inject interruption during generation, review, checking, and finalization.
No live child/check job is left behind. Recoverable native failures resume once;
stale/ambiguous/incompatible state is refused explicitly. Artifact, index, or
cleanup failure cannot yield `outcome: passed`.

### Phase 5 — Accept the complete host Code integration

- Add a repeatable ACP contract fixture using the host's actual client, configure
  extension, polling/final status, and Code-manifest validation.
- Run a disposable host Code assignment using approved Requirement/Design
  inputs, the Code worktree, and its external-implementer route. Confirm task
  ids, declared AC coverage, changed files, delivery mode, and separate check state.
- Verify bounded stream behavior on a long run and that repeated host polling or
  fresh host-driver sessions continue observing the same provider assignment.
- Test host-visible failure/cancellation and scope violations. Verify no source
  commits, pushes, host artifact overwrites, or skipped approval checkpoints.
- Record the provider package fingerprint/activation used for the experiment.
  Source/skill changes require a new activation under the host's existing rules.

**Gate:** evidence separates deterministic/offline contract checks from a real
model-backed host Code acceptance. A standalone generation demo cannot substitute
for this gate. Any necessary host changes are a separately scoped task subject
to that repository's instructions and verification policy.

### Phase 6 — Complete mode coverage and retire duplicated execution code

- Add and verify standalone new-project and handoff/manifest entry paths. Record
  any intentionally unsupported mode before changing the default executor.
- Compare both executors on the same frozen requirements and source baselines.
  Record accepted outcomes, intervention count, failures, duration, complete
  usage where available, and maintenance/code removed. Do not use legacy run
  `0018` as an equivalent current-toolchain baseline.
- Switch the default only after applicable host, lifecycle, mode, and regression
  gates pass. Retain explicit executor/version provenance for historical runs.
- Remove obsolete per-file framing, regeneration, pooled text-completion, and
  staging logic once their callers have migrated. Retain useful source/context,
  static checking, Docker, provenance, and delivery components.
- Update README, SKILL, config examples, integration docs, and resume migration
  notes. Re-run the full provider suite and relevant host contract checks.

**Gate:** the default is explicit, supported entry points work, historical
artifacts remain readable, and removed code has no callers. Parallel writers,
background agents, and alternative runtimes are later work with their own gates.

## Rollout and recovery

Implement and review each phase as a coherent change on this branch. Keep
`feature/v4` at the accepted baseline while the new executor is experimental.
Record the actual verification evidence and remaining limitations per phase.

During opt-in rollout, selecting legacy applies to a new assignment only. If
an OpenCode assignment fails after edits, preserve its run and worktree evidence;
any legacy repair is a new explicit assignment. Automatic rollback over user or
host worktree changes is outside this migration.

## Decisions to close before host rollout

1. Resolved: application-managed sessions, one writer, isolated generated config
   and strict source-control preflight; see the Phase-0 decision record.
2. Initial policy is static-only. Isolated runtime checks still need explicit
   command/install/network authority and receipt semantics.
3. Bounded defaults and configured model routing passed the fixtures. Production
   assignments still need broader workload measurement. Require complete usage
   before enforcing usage-based budgets.
4. Agree any host contract extension needed for runtime policy or resumable
   clarification. No extension is needed for the static-only ACP completion path.

The first usable static-repair milestone is implemented. Later gates establish
production lifecycle behavior, activated host Code-stage acceptance, optional
runtime checks, other entry modes and default cutover.

## References

- [Runtime assessment](opencode-runtime-assessment.md) and [ACP contract](acp-integration.md).
- [OpenCode server API](https://opencode.ai/docs/server/),
  [SDK](https://opencode.ai/docs/sdk/), [agents](https://opencode.ai/docs/agents/),
  and [permissions](https://opencode.ai/docs/permissions/).
- [Pinned task implementation](https://github.com/anomalyco/opencode/blob/v1.19.0/packages/opencode/src/tool/task.ts).
- Host source anchors: `application/agent_bridge.py`,
  `interfaces/acp_run.py`, `infrastructure/agents/runners/acp/client.py`, and
  `infrastructure/agents/prompts/kit/interfaces/external_script_implementer.md` under
  `/home/nutthawat/web-sdlc-proposal/src/ai_sdlc/`.
