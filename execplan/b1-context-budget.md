# Keep managed conversations inside their model context

This ExecPlan is a living document. Keep Progress, Surprises & Discoveries,
Decision Log, and Outcomes & Retrospective current.

## Purpose / Big Picture


Prevent the observed 77,097-token request from reaching a 65,536-token model.
Manage conversation history and web evidence before every Open WebUI provider
call, including native tool continuations. Preserve stored chats, current user
instructions, system/developer messages, current tool transaction integrity and
structured reasoning. Count the actual managed llama.cpp template/tokenizer at
B1's final boundary and leave generation room, without a fixed reasoning budget.

## Progress


- [x] 2026-09-21: Inspect live saved policy and native tool-loop path; compaction
  is disabled, threshold 80000, and current compaction is initial-turn only.
- [x] 2026-09-21: Inventory dirty branch `agent/b1-ai-hub-comfyui-runtime` at
  `efacfaa0031b217280aabcf44eb5af107ec629b4`; do not replace unrelated changes.
- [x] 2026-09-21: Confirm pinned llama.cpp has non-generating `/apply-template`
  and `/tokenize` endpoints; managed workers expose neither unauthenticated.
- [x] Implement and test authenticated context measurement, B1 enforcement and
  public model context metadata without changing model settings or binaries.
- [x] Implement and test Open WebUI pre-provider compaction and aggregate web
  evidence bounds, preserving original saved histories and tool transactions.
- [x] Deploy only scoped changes with image/config rollback and idle checks.
- [x] Verify persisted settings, restart survival, actual token counts, over-limit
  rejection, compaction, streaming/reasoning/tool continuation and preservation.

## Surprises & Discoveries


The existing 12,000-character evidence index does not bound original tool result
messages. Native middleware appends those to each successive request. Its
compactor also cannot split a single ongoing user turn. A guard at initial-chat
entry is insufficient. Qwen reuses the DeepSeek Python manager but has independent
policy/image/binary. Laguna has its own manager and LocalAI fallback; any extension
must preserve fallback behavior. Host model profiles are 64K for Qwen and DeepSeek
quality and must not change. Worker status is initially idle/unloaded.

Laguna calls its lifecycle class `WorkerRouter`, whereas the other managers use
`Router`; the extension explicitly supports both. The pinned UI has two calls
to its saved-checkpoint helper; the patch now anchors to the automatic-threshold
line rather than accidentally touching the manual compactor. Its first build
correctly failed closed on this ambiguity, before replacing the running UI.
The worker `.env` explicitly overrides Laguna's image; both that single key and
the Compose digest were updated consistently. All three llama-server binary
hashes were checked identical across the original and new wrapper images.
Live testing found `ENABLE_PERSISTENT_CONFIG=false`: this appliance deliberately
uses Compose-owned defaults. Matching DB values alone do not activate compaction.
Keep that global security/configuration policy unchanged and set the four
compaction environment defaults in Compose as well. A synthetic UI test caught
the inactive guard before any claim of end-to-end success.

## Decision Log


- 2026-09-21, Codex: Follow user-approved four-part design. Use existing B1
  authentication, scheduler preparation, leases and HTTPS worker connection.
- 2026-09-21, Codex: Add only a non-generating context-count hook to the managed
  Python layer; use existing immutable llama binaries, templates and profiles.
  Do not publish a new port or grant privileges.
- 2026-09-21, Codex: Open WebUI owns semantic compaction; B1 enforces size and
  returns counts/actionable errors. No replay of tool executions on retries.
- 2026-09-21, Codex: Compact around 70-75% of actual context and aim below 60%,
  accounting for explicit output limits. Bound retrieved web evidence before
  compaction. Keep summaries as assistant history, not elevated instructions.
- 2026-09-21, Codex: Preserve full stored chats and source records. Summaries and
  excerpts are explicitly labeled. Reject an individually unfit current user
  instruction rather than silently truncating it.

## Outcomes & Retrospective


Scoped worker/control-plane/UI changes are deployed and live verification is
complete. 20 pure budget/compaction/patch tests and 6 routing/lease tests pass.
The runtime hook rejects unauthenticated requests with 401 on all three workers.
Authenticated B1 `/v1/models` advertises actual registered context sizes (Qwen
and DeepSeek quality 65536; Laguna quality 32768). No model profile changed.
Live Qwen compaction passed: 6939 input tokens became 3049, and the final answer
correctly retained ORION-47 and 31415 MiB from the oldest turn, with normal
structured reasoning still present (542 characters). Wall time was 291.9 seconds.
An initial extended-thinking summary exhausted its housekeeping allowance and
failed closed; the corrected summary uses supported non-thinking template mode.
The original caller inference policy is unchanged. The final transport consumes
summaries as cancellable B1 SSE streams; no raw summary reasoning is retained.
The final SSE summary path passed again: 6939 -> 3985 tokens, both retained facts
correct, 185.1 seconds including final inference. Qwen native tool-loop counts
matched actual usage on all three turns (364, 480, 546). DeepSeek matched 20;
Laguna matched 58, with successful streams. Laguna's trivial answer emitted no
reasoning, so only Qwen/DeepSeek structured reasoning was confirmed live here.
Cancellation invoked the existing runtime hook, released the lease and restored
all three workers to initially unloaded state; final VRAM 0 MiB, power 125 W.
Focused suites total 130 passed / 2 skipped. Final image audit confirmed only
intended source changes against the saved original images. See the report for
exact digests, limited scope, test evidence and rollback. No commit/push occurred.

## Context and Orientation


Local source `/opt/b1-ai-hub-source`; LAN deployment on `ai.b1.germering`
(`<b1-ip>`), checkout `$B1_CHECKOUT`. Compose services
`control-plane` and `open-webui` serve authenticated B1 and its pinned 0.11.0 UI.
The unrelated `open-webui` container must not be touched. P40 Compose lives in
`/opt/b1-p40-worker/compose.yaml`; affected managed routers have loopback-only
llama children and existing runtime authentication. All model loads remain
scheduler-controlled. Never log credentials, prompts or complete reasoning.

## Plan of Work


Add a small worker context extension under `deploy/context-guard/`, shared B1
budget logic under `services/control-plane/app/`, and a pinned-image UI helper
and fail-closed patcher under `deploy/open-webui/`. Extend existing wrapper build,
unit tests and effective context metadata. Compare remote hashes before deploying
only these changes. Test one loaded model at a time through managed leases.

## Concrete Steps


Use standard-library unit tests for pure budget/compaction/patch functions and
the existing pinned control-plane test environment for routing integration.
Build worker wrapper layers FROM current digest-pinned images, verify identical
llama binaries and unchanged profiles/security identity, then recreate only idle
target managers. Build scoped appliance services from the existing checkout.
Check Open WebUI active tasks before replacing it. Persist compaction defaults
via its existing configuration service, not environment-only assumptions.

## Validation and Acceptance


Test exact prompt count against inference usage on pinned templates; oversized
requests must reject before inference, with context/input/output counts. Include
tools, Unicode, reasoning, caller output overrides and model-specific context.
Test large web results, repeated results, multi-round compaction, pending/parallel
tool pairs, newest user preservation, summary failure and bounded retry. Verify
archived history remains byte-equivalent, readable evidence/citations survive,
and no fixed reasoning cap is introduced. Validate a real managed streaming/tool
request and a synthetic over-limit history through the deployed UI.

## Idempotence and Recovery


Snapshot exact source/config/image references before replacing services. Patchers
must reject source drift and be idempotent. Rollback restores prior images and
only the saved affected settings; no GGUF, profile or llama binary restoration
is needed because those remain unchanged. Do not restart a service with active
work; wait or report the blocker instead. Release test leases and restore loaded
state after tests.

## Artifacts and Notes


Record new evidence in `/srv/b1-p40-worker/reports/context-budget/20260921/` and
`docs/b1-context-budget.md`; retain older qualification records unchanged.

## Interfaces and Dependencies


Reuse `RuntimeAdapter`, existing managed preparation/release paths and profile
selection; token measurement must not independently load a model. Use the pinned
llama `/apply-template`, `/tokenize`, `/props` only via container loopback. Keep
OpenAI chat/tool/reasoning field shapes, B1 runtime authentication and existing
web egress restrictions intact.

Plan created 2026-09-21 after approval of all four protections.
