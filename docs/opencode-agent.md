# Experimental OpenCode executor

Set `pipeline.executor` to `opencode_agent` in the existing provider config to
use the new pipeline. The default remains `legacy`. The new executor supports
fresh **existing-project ACP assignments**; standalone creation, handoff
ingestion and selective/native resume require the explicit legacy path for now.
It never falls back after an agent failure or replays an uncertain prompt.

The ACP entry point and host contract are unchanged. Configure the supplied Code
worktree with `agents-pipeline/session/configure`, submit the approved request
once, and poll `agents-pipeline/run/status`. Work4Me leaves edits uncommitted;
the host owns its stage artifacts, Git delivery and approval checkpoints.

## Workflow

The native coordinator explores the source and registers cohesive tasks. Its
trusted MCP tools delegate native workers, run static validation, and obtain an
independent read-only review. Findings return directly to the coordinator,
which continues the same worker task for repairs. No human relay is needed for
ordinary implementation, review or debugging.

OpenCode owns repository tools and model/tool turns. Python owns the smallest
necessary scheduling boundary: one writer, stable task ids, policy, lifecycle,
limits and delivery evidence. Files are discovered during implementation; there
is no response framing or model-generated source map.

The supervisor permits completion only when every registered task completed,
approved AC references have task claims, and the actual current candidate has a
passing static receipt and an accepted independent review of the current task
ledger. Source changes invalidate earlier evidence. Denied native `read`, `glob`,
`grep`, and `list` calls are recorded with bounded path diagnostics and may recover
within the same session and existing budgets. External-directory exploration is
explicitly allowed at both agent and session level, without a permission prompt.
Worker edit permissions allow only the assigned workspace. A denied worker
`edit`, `write`, or `apply_patch` call may recover in the same session only when
every target, including rename sources and destinations, is verified inside
that workspace and outside protected paths. Symlinks, hard links, unknown or
unbounded targets, and coordinator/reviewer edits remain fatal. Recovery leaves
native permission enforcement in place: the worker must use an allowed source
path and produce a new typed report under the existing budgets. Bounded target
paths are retained without patch contents, and a fatal denial keeps the
`native_policy_violation` reason rather than a generic operation error.
Denials for other tools, scope violations, incomplete operations, exhausted
limits and required artifact or cleanup failures cannot produce a successful
ACP assignment.

## Typed reports and review clarification

A completed idle native turn without a typed report now records a missing-report
error instead of the generic object-schema error. The supervisor may ask the
same session to submit its report once (`max_report_repairs`, default 1, range
0–2). A rejected malformed submission is included as validation feedback. The
reminder is report-only: coordinator operations are blocked and source changes
invalidate recovery. No implementation task or uncertain prompt is replayed.
Retries remain within the assignment deadline and session/rollover limits;
exhaustion fails with an explicit typed-report repair error. Journal
`report_recoveries` records each reminder.

A rejected review with no findings or a finding explicitly saying “no problem”
or “no AC violation” receives one clarification request by default
(`max_review_clarifications`, range 0–2). The reviewer must distinguish an actual
unmet requirement from a nonblocking observation. This check is deliberately
narrow; it cannot establish semantic correctness. The supervisor never changes
a rejected verdict into an accepted verdict. The original report is retained
in journal `review_clarifications`, and the final review must still satisfy all
source/task digest and acceptance gates.

## Assignment scope and host artifacts

For native ACP assignments, pass `approvedAcIds` in
`agents-pipeline/session/configure` along with `mode` and `projectPath`:

```json
{
  "sessionId": "the-new-session-id",
  "mode": "existing_project",
  "projectPath": "/absolute/project",
  "approvedAcIds": ["AC-1", "AC-2"]
}
```

The supplied list is authoritative for this session only. An empty list is
allowed; null, duplicates, invalid IDs and lists over 1,000 entries are rejected.
The direct Python runner accepts the equivalent `approved_ac_ids` keyword.
Without a list, the compatibility parser prefers criterion declarations at line
or sentence starts, then falls back to all AC references for older free-text
requests. This fallback is heuristic; use an explicit list when prompts contain
historical, excluded or quoted criteria. Tasks cannot claim ACs outside the
approved set. Every agent receives that set alongside the request.

`tasks.md` and `code_manifest.json` remain host-owned and protected in the source
workspace. The native task ledger is the review source of truth; reviewers must
not reject their absence from project source. `implementation-result.json`
exports verified task and AC coverage for the external host to create its own
stage artifacts. The native pipeline does not generate those external host files.
Direct imperative requests to write the protected artifacts are rejected before
runtime startup. This preflight catches common contradictory instructions; it
is not a natural-language policy parser. Native permissions remain authoritative.

Keep generated source readable and split large routes into cohesive modules
before repeated repair attempts. This guidance does not increase attempt limits.

## Configuration and boundaries

Install exactly **OpenCode 1.19.0** on the provider process's PATH. Models use
the existing `litellm_url` / `litellm_key`: `models.design.model` coordinates;
`models.specialist.model` implements and reviews in separate sessions. Existing
model entries retain `provider: "acp"` for config compatibility; native model
traffic uses the managed server's configured gateway.

Merge these fields into `pipeline` in your existing config:

```json
{
  "executor": "opencode_agent",
  "opencode": {
    "wall_timeout_s": 7200,
    "startup_timeout_s": 60,
    "request_timeout_s": 60,
    "max_steps": 40,
    "max_session_rollovers": 2,
    "max_tasks": 12,
    "max_worker_attempts": 3,
    "max_sessions": 30,
    "max_operations": 96,
    "max_coordinator_turns": 3
  }
}
```

All limits have validated finite upper bounds. Unknown options, including cost
or token budget settings that cannot yet be enforced, are rejected. Usage is
reported from native observations; unavailable pricing/cost remains null.
Assignments default to a two-hour wall deadline (`7200` seconds), configurable up
to four hours (`14400`). Runtime startup and local API requests each default to
60 seconds; API polling does not wait for model generation. Each model call has
a 10-minute total-duration timeout (`600000` milliseconds), with header and
idle-stream limits also set to 10 minutes. The assignment deadline and cancellation
can stop work earlier. ACP callers should allow the configured assignment duration
plus cleanup time; the trial launcher adds 120 seconds. For the default deadline,
the host's ACP stage profile should use `timeout_s: 7320` or higher.
Native failures retain a bounded error message, status and
retryability when supplied, with configured credentials redacted; headers and raw
request/response bodies are not saved as error fields.

If an idle native session reports HTTP 400 specifically because the model rejects
assistant message prefill, or reports the terminal `UnknownError: The operation
timed out.` with all native tools finished, the supervisor continues the current
assignment in a fresh session. Coordinator timeout recovery is refused while any
scheduler operation is running or incomplete; ambiguous local API submissions
are not retried. The handoff includes the original instructions, current task
statuses and changed-file paths; the candidate files remain in place. The fresh
session must inspect existing work and submit its own typed report. Each turn
allows two rollovers by default (`max_session_rollovers`, range 0–5; 0 disables
recovery), within the existing assignment deadline and total session budget.
Worker continuation stays in the same attempt; repair-attempt and completion
checks still apply. Journal session links and prompt recovery records identify
the transition. Other errors and uncertain submissions retain their existing
failure/reconciliation behavior. This recovery is available while the managed
runtime is alive; it does not restore sessions after application shutdown.

To exercise this recovery with the installed OpenCode binary and a local fake
gateway (no paid model calls):

```bash
venv/bin/python tools/opencode_agent_probe.py --prefill-recovery --out output/opencode-prefill-recovery/evidence.json
```

Initial policy is static-only: native read/search/edit tools, no project shell,
runtime tests/builds, installs, web tools, interactive questions or native task
delegation. Coordinator/reviewer sessions cannot edit. A private trusted MCP
bridge carries task operations and typed reports. Project/global OpenCode
configuration, plugins, external MCP, formatters and LSP are not imported.
Native agents may read and search relevant files outside the workspace; this
includes other local projects. Existing `.env` and generated/vendor read exclusions
still apply. The exact `.env.example` filename is allowed as a placeholder-only
source template inside the workspace; other `.env.*` names remain protected.
Template edits inside protected directories remain blocked, and external
environment templates cannot be read or edited. Workers may edit only within the assigned workspace, with protected
paths excluded; permitting external exploration does not grant external writes.

The [runtime experiment](opencode-agent-phase0.md) found upstream isolation
defects. Preflight rejects project/ancestor OpenCode controls, accessible
symlinks and hard-linked/non-regular source files. The static-only snapshot is
limited to 20,000 entries, 2 MiB per file and 32 MiB in total; generated/vendor
directories are excluded and denied to source tools. These are explicit initial
limitations, not silent source omissions. Native Git is disabled inside the
child to preserve host Git metadata. Capability controls are not an
operating-system sandbox.

Cancellation stops the owned runtime process group and waits for teardown;
partial edits are preserved. A separate trusted lifetime guard also stops native
and MCP children if the outer ACP process is forcibly killed. Trusted static analysis has its own bounded
30-second subprocess limit and can delay cancellation teardown. Durable native
resume and recovery after loss of the outer ACP process remain deferred.

## Artifacts and host result

Each run stores `execution/plan.json` (native schema 1), `journal.json`, source
digests, sanitized policy/settings, native message observations, review receipts
and `report.json`. Native plans are distinct from legacy `design/plan.json`.
Static receipts remain under `validation/results/`. Shared finalization writes
`changes.json`, the testing handoff, `implementation-result.json` and run index.
Every task keeps its `T-001` id and original logical work-item key through repairs.
Reported task file paths come from observed edits and the final source snapshot.

ACP schema 2 reports `outcome: passed` for the completed implementation and
`pipeline_outcome: validation_passed_external_testing_pending` separately.
Result schema 1 keeps declared AC coverage, `lint: not_run` and `unit_tests: null`.
Status keeps `tasks_total` as registered logical tasks and started/completed
counts as worker attempts; repairs can make completed attempts exceed the total.
Native sessions and model turns have separate `native_sessions` / `native_turns`
fields. Concise ACP text stays separate from bounded native run observations.
Static/review success does not imply runtime test success. Missing essential
requirements can fail with `needs_input` details; the current host does not
negotiate an interactive provider continuation.

## TypeScript checker in service jobs

The trusted checker needs Node on the provider process's PATH. Service managers
may not inherit an interactive shell's NVM PATH. Set the optional trusted host
configuration `pipeline.typescript_node` to an absolute Node executable path in
that case, for example `/opt/node/bin/node`. This setting is outside
`pipeline.opencode` and applies to both executors. It must point to the installed
Node binary; update it when that installation moves. The checker still uses only
the pinned `tools/typescript-checker` script and TypeScript compiler, never project
configuration or executable code. Missing Node and checker timeouts have distinct
diagnostics. Unresolved dependencies can still limit semantic checking; these
limitations remain recorded in the validation receipt.

## Optional host verification of a Node candidate

After the implementation process exits, a host can run:

```sh
venv/bin/python tools/verify_node_candidate.py \
  --project /absolute/candidate \
  --output /absolute/new-verification-directory \
  --image node:22.16.0-bookworm
```

This separate verification copies a bounded source snapshot into the existing
Docker backend with no host mounts or credentials. The full pinned Node image
provides Python and compiler tools for native dependencies such as better-sqlite3;
the slim default image may require downloadable prebuilt binaries. The disposable
workspace tmpfs permits execution so npm-installed helper scripts can run, while
retaining nosuid/nodev, a read-only container root, dropped capabilities and no
host mounts. Dependency installation may
use the network. The container is disconnected before dependency-aware
`tsc --noEmit`, `npm test`, and an `npm start` HTTP smoke check. A positive parsed
test count is required. Generated lockfiles and dependencies remain in the
disposable container. Results/logs are written to the new output directory and
the original candidate digest is rechecked. Verification does not change the
pipeline implementation outcome or its static receipts. Startup smoke covers
only the root page and product API; it does not prove all product requirements.

## Verification and rollout

Run the regression suite with:

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 venv/bin/python -m pytest -q tests
```

Real-binary fixtures use disposable sources, never an active project:

```sh
venv/bin/python tools/opencode_agent_probe.py --out /tmp/opencode-agent.json
venv/bin/python tools/opencode_agent_probe.py \
  --host-root /home/nutthawat/web-sdlc-proposal --out /tmp/opencode-host.json
```

Add `--live` to use the configured models with a 180-second assignment budget.
The deterministic fixture introduces a cross-file TypeScript defect, verifies
its failed static receipt, repairs the same task, and obtains a fresh review.
The host fixture uses its actual ACP client and Code-manifest schema against a
disposable Git worktree. It does not activate a provider or accept a real host
SDLC stage. [Recorded evidence](opencode-agent-milestone.md) distinguishes these
checks from the later production gates in the [migration plan](opencode-agent-migration-plan.md).

Before using this checkout through the host, refresh its existing `bind: git`
provider activation after source/skill changes. Host activation, isolated runtime
checks, durable native resume, other entry modes and default cutover remain
separate gated work. The legacy executor remains available for those modes.

## ChatGPT subscription model provider

The native executor also accepts `pipeline.opencode.model_provider: "chatgpt"`.
The default remains `"litellm"`. This option uses OpenCode 1.19.0's built-in
OpenAI/Codex OAuth integration. A ChatGPT subscription is not a LiteLLM key or an
OpenAI API billing balance. Account eligibility, available models, and subscription
usage limits still apply. This does not raise or bypass the gateway budget.

### One-time login

Create a dedicated OpenCode login store from a trusted directory:

```bash
umask 077
XDG_DATA_HOME="$HOME/.local/share/Agents/opencode-subscription" \
  "$HOME/.opencode/bin/opencode" auth login --pure --provider openai \
  --method "ChatGPT Pro/Plus (browser)"
```

Complete the browser sign-in with the account whose subscription you want to use.
For a headless machine, use the device-code method offered by `opencode auth login
--pure --provider openai` instead. Do not select an API-key method. The new store
must contain only `openai` OAuth credentials and remain owned by the current user
with mode `0600`. Never put it in the assigned project or commit it. Do not reuse
this agent's Codex auth cache or your general multi-provider OpenCode auth file.
Do not log in or log out against this dedicated store while an assignment runs.

### Configuration

Merge this fragment into your existing Agents configuration, keeping the other
pipeline/language settings:

```json
{
  "models": {
    "design": {"model": "gpt-6.1-sol", "provider": "acp"},
    "specialist": {"model": "gpt-6-luna", "provider": "acp"}
  },
  "pipeline": {
    "executor": "opencode_agent",
    "opencode": {
      "model_provider": "chatgpt",
      "chatgpt_auth_file": "~/.local/share/Agents/opencode-subscription/opencode/auth.json"
    }
  }
}
```

`gpt-6.1-sol` was verified with this machine's subscription on November 9, 2026;
availability can differ between accounts. Set both roles to GPT model IDs available to
your account. The existing role `provider: "acp"` field remains the legacy routing
schema; `pipeline.opencode.model_provider` selects native inference routing.
ChatGPT routing generates `openai/<role model>`. LiteLLM routing generates
`litellm/<role model>`. There is no model substitution or paid API fallback.
The subscription configuration may omit `litellm_url` and `litellm_key`.
Missing/invalid OAuth, concurrent use of the store, unavailable models, and exhausted
subscription limits fail the assignment instead of changing providers.

### Runtime behavior and verification

The supervisor still owns worker scheduling, reports, validation, review, ACP
responses, and Git delivery. Only native inference routing/authentication changes.
The runtime enables trusted built-in plugins for OAuth; external plugins remain
disabled through `--pure`, empty plugin configuration, isolated config directories,
and project control checks. The sole enabled model provider is `openai`.

The runtime links its private `data/opencode/auth.json` to the dedicated store.
OpenCode writes refreshed tokens through that link immediately, so normal cleanup
and process termination preserve the refreshed login. A nonblocking file lease
prevents two Work4Me assignments from refreshing the same store concurrently;
external login programs do not participate in that lease. Native session/config
state is still temporary and removed on cleanup. No durable conversation resume
is added. Read policy denies the runtime directory and auth file; these capability
restrictions are not an OS sandbox. OAuth values are excluded from policy/settings
artifacts and redacted from native error evidence.

Verification includes fixture tests for provider selection, validation, lease
exclusion, credential rejection, refresh persistence, cleanup, and executor output.
A check against the installed OpenCode 1.19.0 binary used dummy OAuth credentials:
`GET /provider` reported only OpenAI connected and listed the configured example
model; `PUT /auth/openai` persisted a simulated token rotation to the dedicated
store. No inference request was made. A subsequent live connectivity check reused this machine's existing OpenCode OAuth
store. The account rejected `gpt-5.4`; its model catalog listed `gpt-6.1-sol`, which
returned exactly `PONG` through the managed runtime in 6.11 seconds. Runtime cleanup
passed. The active role configuration was subsequently split: `models.design.model`
uses `gpt-6.1-sol` for the coordinator, including planning and delegation;
`models.specialist.model` uses `gpt-6-luna` for workers and reviewers. A live worker
ping with `gpt-6-luna` returned `PONG` in 8.41 seconds, with cleanup passing. These
checks verify inference authentication and routing; they are not a full
coding-pipeline acceptance test.

References checked November 9, 2026:

- OpenAI authentication: <https://developers.openai.com/codex/auth>
- ChatGPT plan usage: <https://developers.openai.com/siwc/token-sharing-open-source>
- Pinned native integration: <https://github.com/anomalyco/opencode/blob/v1.19.0/packages/opencode/src/plugin/openai/codex.ts>
- Native plugin loading: <https://github.com/anomalyco/opencode/blob/v1.19.0/packages/opencode/src/plugin/index.ts>
